import logging
import secrets
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import Depends
from sqlalchemy import and_, case, false, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.billing import PaymentStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.notification import NotificationEventEnum
from src.enums.partner import PartnerStatementStatusEnum, PartnerTierEnum
from src.infrastructure.db import get_db, lock_and_refresh
from src.models.billing import Payment, PaymentRefund
from src.models.partner import PartnerStatement, carry_out_minor, payable_minor
from src.models.workspace import Workspace
from src.schemas.partner import PartnerAccrued, PartnerCustomer, PartnerStatementOut, PartnerStatsResponse
from src.services.billing_notifications import notify_billing_event
from src.services.partner_tier import (
    ACTIVE_MRR_WINDOW_DAYS,
    COMMISSION_SCHEDULES,
    STARTER_BONUS_DAYS,
    STARTER_BONUS_TIERS,
    TIER_TITLES,
    TierStanding,
    add_months,
    commission_on,
    hold_tier,
    month_start,
    schedule_in_force,
    tier_rank,
    tier_standing,
    tier_terms,
)
from src.services.workspace import get_workspace_owner
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


PARTNER_TIERS = COMMISSION_SCHEDULES[-1].tiers
STARTER_BONUS_PCT = COMMISSION_SCHEDULES[-1].starter_bonus_pct
STATEMENTS_LIMIT = 36
MAX_CATCHUP_MONTHS = 36  # close-loop backstop; longer gaps are an ops escalation, not a runaway

# Human-readable shareable code (alloya.ru/referral?code=…), unlike token_urlsafe used for invite codes.
# No confusable glyphs (0/O, 1/I/L) — partners dictate these over the phone.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


class PartnerService:
    def __init__(self, db: AsyncSession):
        self.db = db

    @staticmethod
    def _generate_code() -> str:
        return "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))

    async def _compute_period(
        self,
        workspace: Workspace,
        period_start: datetime,
        period_end: datetime,
        as_of: datetime,
        qualified_at: datetime,
    ) -> tuple[list[PartnerAccrued], TierStanding]:
        bonus_window = self._bonus_window(workspace)
        since_90d = qualified_at - timedelta(days=ACTIVE_MRR_WINDOW_DAYS)
        since_30d = qualified_at - timedelta(days=30)
        live_since_90d = as_of - timedelta(days=ACTIVE_MRR_WINDOW_DAYS)
        live_since_30d = as_of - timedelta(days=30)

        # Guard against cross-currency rows: a payment only counts toward its workspace's billing currency.
        ok = and_(Payment.status == PaymentStatusEnum.SUCCEEDED, Payment.currency == Workspace.billing_currency)
        in_period = and_(ok, Payment.paid_at >= period_start, Payment.paid_at < period_end)
        in_bonus = (
            and_(in_period, Payment.paid_at >= bonus_window[0], Payment.paid_at < bonus_window[1])
            if bonus_window
            else false()
        )

        def refunded_before(cutoff: datetime):
            return func.coalesce(
                func.sum(case((PaymentRefund.created_at < cutoff, PaymentRefund.amount_minor), else_=0)), 0
            )

        refunds = (
            select(
                PaymentRefund.payment_id.label("payment_id"),
                refunded_before(period_end).label("through_period_end"),
                refunded_before(qualified_at).label("through_qualified_at"),
                refunded_before(as_of).label("through_as_of"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                and_(
                                    PaymentRefund.created_at >= period_start,
                                    PaymentRefund.created_at < period_end,
                                ),
                                PaymentRefund.amount_minor,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("inside_period"),
            )
            .group_by(PaymentRefund.payment_id)
            .subquery()
        )
        clawed_back = and_(
            Payment.status == PaymentStatusEnum.SUCCEEDED,
            Payment.currency == Workspace.billing_currency,
            Payment.paid_at < period_start,
        )
        # Commission is on cash actually retained: subtract refunds that had landed by each window's own cutoff.
        net = Payment.amount - func.coalesce(refunds.c.through_period_end, 0)
        net_qualified = Payment.amount - func.coalesce(refunds.c.through_qualified_at, 0)
        net_live = Payment.amount - func.coalesce(refunds.c.through_as_of, 0)
        reversed_in_period = func.coalesce(refunds.c.inside_period, 0)
        rows = (
            await self.db.execute(
                select(
                    Workspace.id,
                    Workspace.created_at,
                    Workspace.billing_currency,
                    func.coalesce(func.sum(case((in_period, net), else_=0)), 0).label("spend"),
                    func.coalesce(func.sum(case((in_bonus, net), else_=0)), 0).label("bonus_spend"),
                    func.coalesce(func.sum(case((clawed_back, reversed_in_period), else_=0)), 0).label(
                        "reversed_spend"
                    ),
                    func.coalesce(
                        func.sum(
                            case(
                                (and_(ok, Payment.paid_at >= since_90d, Payment.paid_at < qualified_at), net_qualified),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("rev90"),
                    func.max(case((and_(ok, Payment.paid_at < qualified_at), Payment.paid_at), else_=None)).label(
                        "last_paid"
                    ),
                    func.coalesce(
                        func.sum(
                            case(
                                (and_(ok, Payment.paid_at >= live_since_90d, Payment.paid_at < as_of), net_live),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("live_rev90"),
                    func.max(case((and_(ok, Payment.paid_at < as_of), Payment.paid_at), else_=None)).label(
                        "live_last_paid"
                    ),
                )
                .select_from(Workspace)
                .outerjoin(Payment, Payment.workspace_id == Workspace.id)
                .outerjoin(refunds, refunds.c.payment_id == Payment.id)
                .where(Workspace.partner_id == workspace.id)
                .group_by(Workspace.id, Workspace.created_at, Workspace.billing_currency)
                .execution_options(cross_workspace=True)
            )
        ).all()

        by_currency: dict[CurrencyEnum, list] = {}
        for r in rows:
            by_currency.setdefault(r.billing_currency, []).append(r)

        qualifying_mrr = sum(r.rev90 for r in rows if r.last_paid is not None and r.last_paid >= since_30d) // 3
        active_mrr = (
            sum(r.live_rev90 for r in rows if r.live_last_paid is not None and r.live_last_paid >= live_since_30d) // 3
        )
        standing = tier_standing(
            workspace.partner_tier,
            workspace.partner_tier_below_since,
            qualifying_mrr,
            period_start,
            CONFIG.TIMEZONE,
        )
        pct = standing.pct
        bonus_eligible = standing.tier in STARTER_BONUS_TIERS and bonus_window is not None
        bonus_pct = schedule_in_force(period_start).starter_bonus_pct
        bonus_open = bonus_eligible and bonus_window[0] <= as_of < bonus_window[1]

        result: list[PartnerAccrued] = []
        for currency, crows in by_currency.items():
            customers: list[PartnerCustomer] = []
            gross = 0
            for r in crows:
                bonus_spend = r.bonus_spend if bonus_eligible else 0
                commission = commission_on(bonus_spend, pct + bonus_pct) + commission_on(r.spend - bonus_spend, pct)
                commission -= commission_on(r.reversed_spend, pct)
                gross += commission
                if r.spend > 0 or r.reversed_spend > 0:
                    customers.append(
                        PartnerCustomer(
                            # 152-ФЗ data minimization: a stable pseudonym, never the customer's workspace name.
                            label=f"Клиент {r.id.hex[:6].upper()}",
                            month_spend=r.spend,
                            share=pct / 100,
                            commission=commission,
                        )
                    )
            customers.sort(key=lambda c: c.commission, reverse=True)
            result.append(
                PartnerAccrued(
                    currency=currency.value,
                    tier=standing.tier,
                    base_share=pct / 100,
                    active_mrr=active_mrr,
                    next_threshold=standing.next_threshold,
                    retain_threshold=standing.retain_threshold,
                    protected_until=standing.protected_until,
                    gross_commission=gross,
                    bonus_expires_at=bonus_window[1] if bonus_open else None,
                    customers=customers,
                )
            )
        result.sort(key=lambda a: a.gross_commission, reverse=True)
        return result, standing

    @staticmethod
    def _bonus_window(workspace: Workspace) -> tuple[datetime, datetime] | None:
        if workspace.partner_enrolled_at is None:
            return None
        return (workspace.partner_enrolled_at, workspace.partner_enrolled_at + timedelta(days=STARTER_BONUS_DAYS))

    async def close_prior_month(self, partner_workspace_id: UUID) -> int:
        now = utcnow()
        workspace = await self.db.get(Workspace, partner_workspace_id)
        if workspace is None:
            return 0
        tz = CONFIG.TIMEZONE
        target = month_start(now, tz)  # close everything strictly before the current LOCAL month
        latest_end = (
            await self.db.execute(
                select(func.max(PartnerStatement.period_end)).where(
                    PartnerStatement.partner_workspace_id == partner_workspace_id
                )
            )
        ).scalar_one_or_none()
        if latest_end is not None:
            cursor = month_start(latest_end, tz)
        else:
            earliest_paid = (
                await self.db.execute(
                    select(func.min(Payment.paid_at))
                    .select_from(Payment)
                    .join(Workspace, Payment.workspace_id == Workspace.id)
                    .where(Workspace.partner_id == partner_workspace_id, Payment.paid_at.is_not(None))
                    .execution_options(cross_workspace=True)
                )
            ).scalar_one_or_none()
            if earliest_paid is None:
                return 0  # no referred-customer payments ever — nothing to close
            cursor = month_start(earliest_paid, tz)

        tier_before = workspace.partner_tier
        created = 0
        for _ in range(MAX_CATCHUP_MONTHS):  # backstop; a partner unclosed longer is an ops escalation
            if cursor >= target:
                break
            created += await self._close_one_month(workspace, cursor, add_months(cursor, 1, tz), now)
            cursor = add_months(cursor, 1, tz)
        await self._notify_if_promoted(workspace, tier_before, now)
        return created

    async def _notify_if_promoted(
        self,
        workspace: Workspace,
        tier_before: PartnerTierEnum | None,
        now: datetime,
    ) -> None:
        tier_after = workspace.partner_tier
        if tier_after is None:
            return
        before_rank = tier_rank(tier_before, now) if tier_before is not None else 0
        if tier_rank(tier_after, now) <= before_rank:
            return
        pct, _ = tier_terms(tier_after, now)
        owner = await get_workspace_owner(self.db, workspace.id)
        await notify_billing_event(
            owner.id if owner else None,
            NotificationEventEnum.PARTNER_TIER_PROMOTED,
            "Ваш уровень в партнёрской программе повышен",
            f"Поздравляем! Ваш уровень — «{TIER_TITLES[tier_after]}», вознаграждение теперь {pct}% "
            "от оплат приведённых клиентов. Ставка применяется начиная с текущего расчётного периода.",
            link=CONFIG.PARTNER_URL,
        )

    async def _outstanding_carry(self, partner_workspace_id: UUID, currency: CurrencyEnum, before: datetime) -> int:
        previous = (
            await self.db.execute(
                select(PartnerStatement)
                .where(
                    PartnerStatement.partner_workspace_id == partner_workspace_id,
                    PartnerStatement.currency == currency,
                    PartnerStatement.period_start < before,
                )
                .order_by(PartnerStatement.period_start.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return carry_out_minor(previous) if previous is not None else 0

    async def _close_one_month(
        self,
        workspace: Workspace,
        period_start: datetime,
        period_end: datetime,
        now: datetime,
    ) -> int:
        already_frozen = (
            await self.db.execute(
                select(func.count())
                .select_from(PartnerStatement)
                .where(
                    PartnerStatement.partner_workspace_id == workspace.id,
                    PartnerStatement.period_start == period_start,
                )
            )
        ).scalar_one()
        if already_frozen:
            return 0

        period, standing = await self._compute_period(
            workspace,
            period_start,
            period_end,
            as_of=period_end,
            qualified_at=period_start,
        )
        hold_tier(workspace, standing)
        new = [a for a in period if a.gross_commission != 0]
        if not new:
            await self.db.commit()
            return 0

        for acc in new:
            currency = CurrencyEnum(acc.currency)
            carry_in = await self._outstanding_carry(workspace.id, currency, period_start)
            statement = PartnerStatement(
                partner_workspace_id=workspace.id,
                period_start=period_start,
                period_end=period_end,
                currency=currency,
                tier=acc.tier,
                gross_commission=acc.gross_commission,
                carry_in_minor=carry_in,
                line_items=[c.model_dump(mode="json") for c in acc.customers],
                status=PartnerStatementStatusEnum.CONFIRMED,
                confirmed_at=now,
            )
            if payable_minor(statement) == 0:
                statement.status = PartnerStatementStatusEnum.PAID
                statement.paid_at = now
                statement.paid_amount = 0
            self.db.add(statement)
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()  # a concurrent close won the race; the statements already exist
            logger.info(
                f"Skipping duplicate close for partner {workspace.id} period {period_start:%Y-%m} — concurrent win"
            )
            return 0
        return len(new)

    async def _ensure_enrolled(self, workspace: Workspace) -> None:
        if workspace.referral_code:
            return

        await self.db.execute(
            update(Workspace)
            .where(Workspace.id == workspace.id, Workspace.referral_code.is_(None))
            .values(referral_code=self._generate_code())
        )
        await self.db.commit()
        await self.db.refresh(workspace)

    async def get_stats(self, partner_workspace_id: UUID) -> PartnerStatsResponse | None:
        workspace = await self.db.get(Workspace, partner_workspace_id)
        if workspace is None:
            return None

        await self._ensure_enrolled(workspace)

        now = utcnow()
        tz = CONFIG.TIMEZONE
        current_start = month_start(now, tz)
        bonus_window = self._bonus_window(workspace)
        accrued, standing = await self._compute_period(
            workspace,
            current_start,
            add_months(current_start, 1, tz),
            as_of=now,
            qualified_at=current_start,
        )
        if not accrued:
            # No referrals yet — still show the tier and the ticking §4.5 bonus window, not a blank page.
            bonus_open = (
                standing.tier in STARTER_BONUS_TIERS
                and bonus_window is not None
                and bonus_window[0] <= now < bonus_window[1]
            )
            accrued = [
                PartnerAccrued(
                    currency=workspace.billing_currency.value,
                    tier=standing.tier,
                    base_share=standing.pct / 100,
                    active_mrr=0,
                    next_threshold=standing.next_threshold,
                    retain_threshold=standing.retain_threshold,
                    protected_until=standing.protected_until,
                    gross_commission=0,
                    bonus_expires_at=bonus_window[1] if bonus_open else None,
                    customers=[],
                )
            ]

        statements = (
            (
                await self.db.execute(
                    select(PartnerStatement)
                    .where(PartnerStatement.partner_workspace_id == partner_workspace_id)
                    .order_by(PartnerStatement.period_start.desc())
                    .limit(STATEMENTS_LIMIT)
                )
            )
            .scalars()
            .all()
        )

        return PartnerStatsResponse(
            referral_code=workspace.referral_code,
            accrued=accrued,
            statements=[
                PartnerStatementOut(
                    period_start=s.period_start,
                    currency=s.currency.value,
                    tier=s.tier,
                    gross_commission=s.gross_commission,
                    carry_in_minor=s.carry_in_minor,
                    payable_minor=payable_minor(s),
                    status=s.status.value,
                    paid_at=s.paid_at,
                    paid_amount=s.paid_amount,
                    customers=[PartnerCustomer(**item) for item in s.line_items],
                )
                for s in statements
            ],
        )

    async def mark_statement_paid(
        self,
        statement_id: UUID,
        paid_amount: int,
        payout_reference: str | None = None,
    ) -> PartnerStatement | None:
        # Row lock so concurrent pay calls serialize — the second sees PAID and gets the 409.
        result = await lock_and_refresh(self.db, select(PartnerStatement).where(PartnerStatement.id == statement_id))
        statement = result.scalar_one_or_none()
        if statement is None:
            return None

        if statement.status == PartnerStatementStatusEnum.PAID:
            raise ValueError("statement_already_paid")  # never overwrite a recorded payout
        if not 0 <= paid_amount <= payable_minor(statement):
            raise ValueError("paid_amount_out_of_range")
        statement.status = PartnerStatementStatusEnum.PAID
        statement.paid_at = utcnow()
        statement.paid_amount = paid_amount
        statement.payout_reference = payout_reference
        await self.db.commit()
        return statement


async def get_partner_service(db: AsyncSession = Depends(get_db)) -> PartnerService:
    return PartnerService(db)


async def start_starter_bonus_window(db: AsyncSession, partner_workspace_id: UUID) -> None:
    await db.execute(
        update(Workspace)
        .where(Workspace.id == partner_workspace_id, Workspace.partner_enrolled_at.is_(None))
        .values(partner_enrolled_at=utcnow())
    )
