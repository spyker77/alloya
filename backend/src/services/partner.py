import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Depends
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.billing import PaymentStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.notification import NotificationEventEnum
from src.enums.partner import PartnerStatementStatusEnum, PartnerTierEnum
from src.infrastructure.db import get_db, lock_and_refresh
from src.models.billing import Payment, PaymentRefund
from src.models.financial_archive import FinancialArchive
from src.models.partner import PartnerCommissionAllocation, PartnerStatement, carry_out_minor, payable_minor
from src.models.workspace import Workspace
from src.schemas.partner import PartnerAccrued, PartnerCustomer, PartnerStatementOut, PartnerStatsResponse
from src.services.billing_notifications import notify_billing_event
from src.services.financial_retention import refresh_archive_obligations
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
from src.services.payment_metadata import PARTNER_ATTRIBUTION_CAPTURED_KEY
from src.services.payment_receipts import received_amount_expression
from src.services.workspace import get_workspace_owner
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


PARTNER_TIERS = COMMISSION_SCHEDULES[-1].tiers
STARTER_BONUS_PCT = COMMISSION_SCHEDULES[-1].starter_bonus_pct
STATEMENTS_LIMIT = 36
MAX_CATCHUP_MONTHS = 36

CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


@dataclass(frozen=True)
class PartnerPeriod:
    accrued: list[PartnerAccrued]
    standing: TierStanding
    allocations: list[PartnerCommissionAllocation]
    unresolved_payment_ids: list[UUID]


class PartnerReconciliationRequired(Exception):
    pass


def attributed_to_partner(partner_workspace_id: UUID):
    return or_(
        Payment.partner_workspace_id == partner_workspace_id,
        and_(
            Payment.partner_workspace_id.is_(None),
            Payment.provider_data[PARTNER_ATTRIBUTION_CAPTURED_KEY].as_boolean().is_not(True),
            Workspace.partner_id == partner_workspace_id,
            Payment.currency == Workspace.billing_currency,
        ),
    )


def refunded_commission(allocation: PartnerCommissionAllocation, refunded_minor: int) -> int:
    if allocation.basis_minor == 0:
        return 0
    refunded = min(allocation.basis_minor, max(0, refunded_minor - allocation.refunded_before_close_minor))
    return (allocation.commission_minor * refunded * 2 + allocation.basis_minor) // (allocation.basis_minor * 2)


class PartnerService:
    def __init__(self, db: AsyncSession):
        self.db = db

    @staticmethod
    def _generate_code() -> str:
        return "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))

    async def _compute_period(
        self,
        partner_workspace_id: UUID,
        partner: Workspace | FinancialArchive,
        period_start: datetime,
        period_end: datetime,
        as_of: datetime,
        qualified_at: datetime,
    ) -> PartnerPeriod:
        bonus_window = self._bonus_window(partner)
        since_90d = qualified_at - timedelta(days=ACTIVE_MRR_WINDOW_DAYS)
        since_30d = qualified_at - timedelta(days=30)
        live_since_90d = as_of - timedelta(days=ACTIVE_MRR_WINDOW_DAYS)
        live_since_30d = as_of - timedelta(days=30)

        ok = Payment.status == PaymentStatusEnum.SUCCEEDED

        def refunded_before(cutoff: datetime):
            return func.coalesce(
                func.sum(case((PaymentRefund.created_at < cutoff, PaymentRefund.amount_minor), else_=0)), 0
            )

        refunds = (
            select(
                PaymentRefund.payment_id.label("payment_id"),
                refunded_before(qualified_at).label("through_qualified_at"),
                refunded_before(as_of).label("through_as_of"),
            )
            .group_by(PaymentRefund.payment_id)
            .subquery()
        )
        received = received_amount_expression()
        net_qualified = func.greatest(0, received - func.coalesce(refunds.c.through_qualified_at, 0))
        net_live = func.greatest(0, received - func.coalesce(refunds.c.through_as_of, 0))
        rows = (
            await self.db.execute(
                select(
                    Payment.workspace_id.label("id"),
                    Payment.currency.label("billing_currency"),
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
                .select_from(Payment)
                .outerjoin(Workspace, Payment.workspace_id == Workspace.id)
                .outerjoin(refunds, refunds.c.payment_id == Payment.id)
                .where(attributed_to_partner(partner_workspace_id))
                .group_by(Payment.workspace_id, Payment.currency)
                .execution_options(cross_workspace=True)
            )
        ).all()

        by_currency: dict[CurrencyEnum, set[UUID]] = {}
        for r in rows:
            by_currency.setdefault(r.billing_currency, set()).add(r.id)

        qualifying_mrr = sum(r.rev90 for r in rows if r.last_paid is not None and r.last_paid >= since_30d) // 3
        active_mrr = (
            sum(r.live_rev90 for r in rows if r.live_last_paid is not None and r.live_last_paid >= live_since_30d) // 3
        )
        standing = tier_standing(
            partner.partner_tier,
            partner.partner_tier_below_since,
            qualifying_mrr,
            period_start,
            CONFIG.TIMEZONE,
        )
        pct = standing.pct
        bonus_eligible = standing.tier in STARTER_BONUS_TIERS and bonus_window is not None
        bonus_pct = schedule_in_force(period_start).starter_bonus_pct
        bonus_open = bonus_eligible and bonus_window[0] <= as_of < bonus_window[1]

        allocations = await self._payment_allocations(
            partner_workspace_id,
            period_start,
            period_end,
            as_of,
            pct,
            bonus_pct,
            bonus_window if bonus_eligible else None,
        )
        reversals, unresolved = await self._refund_reversals(partner_workspace_id, period_start, period_end, as_of)
        allocations_by_customer: dict[tuple[UUID, CurrencyEnum], list[PartnerCommissionAllocation]] = {}
        for allocation in allocations:
            allocations_by_customer.setdefault((allocation.customer_workspace_id, allocation.currency), []).append(
                allocation
            )
        for customer_id, currency in (*reversals, *unresolved.values()):
            by_currency.setdefault(currency, set()).add(customer_id)

        result: list[PartnerAccrued] = []
        for currency, crows in by_currency.items():
            customers: list[PartnerCustomer] = []
            gross = 0
            for customer_id in sorted(crows):
                key = (customer_id, currency)
                earned = allocations_by_customer.get(key, [])
                spend = sum(a.basis_minor for a in earned)
                commission = sum(a.commission_minor for a in earned) - reversals.get(key, 0)
                gross += commission
                if earned or key in reversals:
                    customers.append(
                        PartnerCustomer(
                            label=f"Клиент {customer_id.hex[:6].upper()}",
                            month_spend=spend,
                            share=(commission / spend) if spend > 0 else pct / 100,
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
                    unresolved_refunds=sum(currency == payment_currency for _, payment_currency in unresolved.values()),
                )
            )
        result.sort(key=lambda a: a.gross_commission, reverse=True)
        return PartnerPeriod(result, standing, allocations, list(unresolved))

    async def _payment_allocations(
        self,
        partner_workspace_id: UUID,
        period_start: datetime,
        period_end: datetime,
        as_of: datetime,
        pct: int,
        bonus_pct: int,
        bonus_window: tuple[datetime, datetime] | None,
    ) -> list[PartnerCommissionAllocation]:
        refunded = (
            select(PaymentRefund.payment_id, func.sum(PaymentRefund.amount_minor).label("amount"))
            .where(PaymentRefund.created_at < period_end, PaymentRefund.created_at <= as_of)
            .group_by(PaymentRefund.payment_id)
            .subquery()
        )
        payments = (
            await self.db.execute(
                select(
                    Payment.id,
                    Payment.workspace_id,
                    Payment.paid_at,
                    Payment.currency,
                    received_amount_expression().label("received"),
                    func.coalesce(refunded.c.amount, 0).label("refunded"),
                )
                .outerjoin(Workspace, Workspace.id == Payment.workspace_id)
                .outerjoin(refunded, refunded.c.payment_id == Payment.id)
                .where(
                    attributed_to_partner(partner_workspace_id),
                    Payment.status == PaymentStatusEnum.SUCCEEDED,
                    Payment.paid_at >= period_start,
                    Payment.paid_at < period_end,
                    Payment.paid_at <= as_of,
                )
                .order_by(Payment.paid_at, Payment.id)
                .execution_options(cross_workspace=True)
            )
        ).all()
        bases: dict[tuple[UUID, CurrencyEnum, int], int] = {}
        allocations = []
        for payment in payments:
            rate = pct + (bonus_pct if bonus_window and bonus_window[0] <= payment.paid_at < bonus_window[1] else 0)
            basis = max(0, payment.received - payment.refunded)
            key = (payment.workspace_id, payment.currency, rate)
            preceding = bases.get(key, 0)
            allocations.append(
                PartnerCommissionAllocation(
                    payment_id=payment.id,
                    customer_workspace_id=payment.workspace_id,
                    currency=payment.currency,
                    basis_minor=basis,
                    refunded_before_close_minor=payment.refunded,
                    rate_percent=rate,
                    commission_minor=commission_on(preceding + basis, rate) - commission_on(preceding, rate),
                )
            )
            bases[key] = preceding + basis
        return allocations

    async def _refund_reversals(
        self, partner_workspace_id: UUID, period_start: datetime, period_end: datetime, as_of: datetime
    ) -> tuple[dict[tuple[UUID, CurrencyEnum], int], dict[UUID, tuple[UUID, CurrencyEnum]]]:
        closed_through = (
            select(func.max(PartnerStatement.period_end))
            .where(PartnerStatement.partner_workspace_id == partner_workspace_id)
            .scalar_subquery()
        )
        refunds = (
            select(
                PaymentRefund.payment_id,
                func.sum(PaymentRefund.amount_minor).label("through_end"),
                func.sum(case((PaymentRefund.created_at < period_start, PaymentRefund.amount_minor), else_=0)).label(
                    "before_start"
                ),
            )
            .where(PaymentRefund.created_at < period_end, PaymentRefund.created_at <= as_of)
            .group_by(PaymentRefund.payment_id)
            .having(
                func.max(PaymentRefund.created_at)
                >= func.least(period_start, func.coalesce(closed_through, period_start))
            )
            .subquery()
        )
        rows = (
            await self.db.execute(
                select(
                    Payment.id,
                    Payment.workspace_id,
                    Payment.currency,
                    PartnerCommissionAllocation,
                    refunds.c.through_end,
                    refunds.c.before_start,
                )
                .select_from(Payment)
                .join(refunds, refunds.c.payment_id == Payment.id)
                .outerjoin(Workspace, Workspace.id == Payment.workspace_id)
                .outerjoin(PartnerCommissionAllocation, PartnerCommissionAllocation.payment_id == Payment.id)
                .outerjoin(PartnerStatement, PartnerStatement.id == PartnerCommissionAllocation.statement_id)
                .where(
                    Payment.status == PaymentStatusEnum.SUCCEEDED,
                    Payment.paid_at < period_start,
                    or_(
                        PartnerStatement.partner_workspace_id == partner_workspace_id,
                        and_(
                            PartnerCommissionAllocation.id.is_(None),
                            attributed_to_partner(partner_workspace_id),
                        ),
                    ),
                )
                .execution_options(cross_workspace=True)
            )
        ).all()
        reversals: dict[tuple[UUID, CurrencyEnum], int] = {}
        unresolved = {}
        for payment_id, customer_id, currency, allocation, through_end, before_start in rows:
            if allocation is None:
                unresolved[payment_id] = (customer_id, currency)
                continue
            if through_end == before_start:
                continue
            customer_id = allocation.customer_workspace_id
            reversal = refunded_commission(allocation, through_end) - refunded_commission(allocation, before_start)
            key = (customer_id, allocation.currency)
            reversals[key] = reversals.get(key, 0) + reversal
        return reversals, unresolved

    @staticmethod
    def _bonus_window(partner: Workspace | FinancialArchive) -> tuple[datetime, datetime] | None:
        if partner.partner_enrolled_at is None:
            return None
        return (partner.partner_enrolled_at, partner.partner_enrolled_at + timedelta(days=STARTER_BONUS_DAYS))

    async def _lock_partner(self, partner_workspace_id: UUID) -> Workspace | FinancialArchive | None:
        await self.db.flush()
        workspace = (
            await lock_and_refresh(self.db, select(Workspace).where(Workspace.id == partner_workspace_id))
        ).scalar_one_or_none()
        if workspace is not None:
            return workspace
        return (
            await lock_and_refresh(
                self.db, select(FinancialArchive).where(FinancialArchive.workspace_id == partner_workspace_id)
            )
        ).scalar_one_or_none()

    async def close_prior_month(self, partner_workspace_id: UUID) -> int:
        now = utcnow()
        partner = await self._lock_partner(partner_workspace_id)
        if partner is None:
            return 0
        tz = CONFIG.TIMEZONE
        target = month_start(now, tz)
        latest_end = (
            await self.db.execute(
                select(func.max(PartnerStatement.period_end)).where(
                    PartnerStatement.partner_workspace_id == partner_workspace_id
                )
            )
        ).scalar_one_or_none()
        closed_boundaries = [value for value in (partner.partner_closed_through, latest_end) if value is not None]
        if closed_boundaries:
            cursor = max(closed_boundaries)
        else:
            earliest_paid = (
                await self.db.execute(
                    select(func.min(Payment.paid_at))
                    .select_from(Payment)
                    .outerjoin(Workspace, Payment.workspace_id == Workspace.id)
                    .where(attributed_to_partner(partner_workspace_id), Payment.paid_at.is_not(None))
                    .execution_options(cross_workspace=True)
                )
            ).scalar_one_or_none()
            if earliest_paid is None:
                return 0
            cursor = month_start(earliest_paid, tz)

        tier_before = partner.partner_tier
        created = 0
        for _ in range(MAX_CATCHUP_MONTHS):
            if cursor >= target:
                break
            created += await self._close_one_month(partner_workspace_id, cursor, add_months(cursor, 1, tz), now)
            cursor = add_months(cursor, 1, tz)
        workspace = (
            await self.db.execute(select(Workspace).where(Workspace.id == partner_workspace_id))
        ).scalar_one_or_none()
        if workspace is not None:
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
        partner_workspace_id: UUID,
        period_start: datetime,
        period_end: datetime,
        now: datetime,
    ) -> int:
        partner = await self._lock_partner(partner_workspace_id)
        if partner is None:
            return 0
        if partner.partner_closed_through is not None and period_end <= partner.partner_closed_through:
            return 0
        already_frozen = (
            await self.db.execute(
                select(func.count())
                .select_from(PartnerStatement)
                .where(
                    PartnerStatement.partner_workspace_id == partner_workspace_id,
                    PartnerStatement.period_start == period_start,
                )
            )
        ).scalar_one()
        if already_frozen:
            return 0

        period = await self._compute_period(
            partner_workspace_id,
            partner,
            period_start,
            period_end,
            as_of=period_end,
            qualified_at=period_start,
        )
        if period.unresolved_payment_ids:
            raise PartnerReconciliationRequired(tuple(period.unresolved_payment_ids))
        hold_tier(partner, period.standing)
        partner.partner_closed_through = period_end
        new = [a for a in period.accrued if a.customers]
        for acc in new:
            currency = CurrencyEnum(acc.currency)
            carry_in = await self._outstanding_carry(partner_workspace_id, currency, period_start)
            statement = PartnerStatement(
                partner_workspace_id=partner_workspace_id,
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
            await self.db.flush()
            for allocation in period.allocations:
                if allocation.currency == currency:
                    allocation.statement_id = statement.id
                    self.db.add(allocation)
        if new and isinstance(partner, FinancialArchive):
            await refresh_archive_obligations(self.db, partner_workspace_id, now)
        await self.db.commit()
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
        period = await self._compute_period(
            partner_workspace_id,
            workspace,
            current_start,
            add_months(current_start, 1, tz),
            as_of=now,
            qualified_at=current_start,
        )
        accrued, standing = period.accrued, period.standing
        if not accrued:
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
                    period_key=s.period_start.astimezone(ZoneInfo(CONFIG.TIMEZONE)).strftime("%Y-%m"),
                    currency=s.currency.value,
                    tier=s.tier,
                    gross_commission=s.gross_commission,
                    carry_in_minor=s.carry_in_minor,
                    payable_minor=payable_minor(s),
                    status=s.status,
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
        result = await lock_and_refresh(self.db, select(PartnerStatement).where(PartnerStatement.id == statement_id))
        statement = result.scalar_one_or_none()
        if statement is None:
            return None

        if statement.status == PartnerStatementStatusEnum.PAID:
            raise ValueError("statement_already_paid")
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
