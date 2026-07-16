import logging
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import Depends
from sqlalchemy import and_, case, false, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.billing import PaymentStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.partner import PartnerStatementStatusEnum
from src.infrastructure.db import get_db
from src.models.billing import Payment
from src.models.partner import PartnerStatement
from src.models.workspace import Workspace
from src.schemas.partner import PartnerAccrued, PartnerCustomer, PartnerStatementOut, PartnerStatsResponse
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

# Mirrors Partner Agreement + frontend partner-tiers.ts
PARTNER_TIERS: list[tuple[str, int, int]] = [
    ("consultant", 20, 0),
    ("integrator", 30, 100_000_00),  # 100 000 ₽
    ("strategist", 50, 1_000_000_00),  # 1 000 000 ₽
]
STARTER_BONUS_PCT = 10
STARTER_BONUS_DAYS = 90
STARTER_BONUS_TIERS = frozenset({"consultant", "integrator"})
ACTIVE_MRR_WINDOW_DAYS = 90  # §4.1.1
STATEMENTS_LIMIT = 36
MAX_CATCHUP_MONTHS = 36  # close-loop backstop; longer gaps are an ops escalation, not a runaway

# Human-readable shareable code (alloya.ru/referral?code=…), unlike token_urlsafe used for invite codes.
# No confusable glyphs (0/O, 1/I/L) — partners dictate these over the phone.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


def _commission(spend_minor: int, pct: int) -> int:
    return (spend_minor * pct + 50) // 100


def _qualified_tier(active_mrr_minor: int) -> tuple[str, int, int | None]:
    tier_key, pct, next_threshold = PARTNER_TIERS[0][0], PARTNER_TIERS[0][1], None
    for i, (key, p, threshold) in enumerate(PARTNER_TIERS):
        if active_mrr_minor >= threshold:
            tier_key, pct = key, p
            next_threshold = PARTNER_TIERS[i + 1][2] if i + 1 < len(PARTNER_TIERS) else None
    return tier_key, pct, next_threshold


def _month_floor(dt: datetime, tz: str) -> datetime:
    local = dt.astimezone(ZoneInfo(tz))
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def _next_month_start(month_start: datetime, tz: str) -> datetime:
    local = month_start.astimezone(ZoneInfo(tz))
    local = local.replace(year=local.year + 1, month=1) if local.month == 12 else local.replace(month=local.month + 1)
    return local.astimezone(UTC)


class PartnerService:
    def __init__(self, db: AsyncSession):
        self.db = db

    @staticmethod
    def _generate_code() -> str:
        return "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))

    async def _compute_period(
        self,
        partner_id: UUID,
        period_start: datetime,
        period_end: datetime,
        as_of: datetime,
        bonus_window: tuple[datetime, datetime] | None,
    ) -> list[PartnerAccrued]:
        since_90d = as_of - timedelta(days=ACTIVE_MRR_WINDOW_DAYS)
        since_30d = as_of - timedelta(days=30)

        # Guard against cross-currency rows: a payment only counts toward its workspace's billing currency.
        ok = and_(Payment.status == PaymentStatusEnum.SUCCEEDED, Payment.currency == Workspace.billing_currency)
        in_period = and_(ok, Payment.paid_at >= period_start, Payment.paid_at < period_end)
        in_bonus = (
            and_(in_period, Payment.paid_at >= bonus_window[0], Payment.paid_at < bonus_window[1])
            if bonus_window
            else false()
        )
        # Commission is on cash actually retained: subtract ops-recorded refunds (full or partial).
        net = Payment.amount - Payment.refunded_amount
        rows = (
            await self.db.execute(
                select(
                    Workspace.id,
                    Workspace.created_at,
                    Workspace.billing_currency,
                    func.coalesce(func.sum(case((in_period, net), else_=0)), 0).label("spend"),
                    func.coalesce(func.sum(case((in_bonus, net), else_=0)), 0).label("bonus_spend"),
                    func.coalesce(
                        func.sum(
                            case(
                                (and_(ok, Payment.paid_at >= since_90d, Payment.paid_at < as_of), net),
                                else_=0,
                            )
                        ),
                        0,
                    ).label("rev90"),
                    func.max(case((and_(ok, Payment.paid_at < as_of), Payment.paid_at), else_=None)).label("last_paid"),
                )
                .select_from(Workspace)
                .outerjoin(Payment, Payment.workspace_id == Workspace.id)
                .where(Workspace.partner_id == partner_id)
                .group_by(Workspace.id, Workspace.created_at, Workspace.billing_currency)
            )
        ).all()

        by_currency: dict[CurrencyEnum, list] = {}
        for r in rows:
            by_currency.setdefault(r.billing_currency, []).append(r)

        result: list[PartnerAccrued] = []
        for currency, crows in by_currency.items():
            active_mrr = sum(r.rev90 for r in crows if r.last_paid is not None and r.last_paid >= since_30d) // 3
            tier_key, pct, next_threshold = _qualified_tier(active_mrr)
            bonus_eligible = tier_key in STARTER_BONUS_TIERS and bonus_window is not None
            customers: list[PartnerCustomer] = []
            gross = 0
            for r in crows:
                bonus_spend = r.bonus_spend if bonus_eligible else 0
                commission = _commission(bonus_spend, pct + STARTER_BONUS_PCT) + _commission(r.spend - bonus_spend, pct)
                gross += commission
                if r.spend > 0:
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
            bonus_open = bonus_eligible and bonus_window[0] <= as_of < bonus_window[1]
            result.append(
                PartnerAccrued(
                    currency=currency.value,
                    tier=tier_key,
                    base_share=pct / 100,
                    active_mrr=active_mrr,
                    next_threshold=next_threshold,
                    gross_commission=gross,
                    bonus_expires_at=bonus_window[1] if bonus_open else None,
                    customers=customers,
                )
            )
        result.sort(key=lambda a: a.gross_commission, reverse=True)
        return result

    @staticmethod
    def _bonus_window(workspace: Workspace) -> tuple[datetime, datetime] | None:
        if workspace.partner_enrolled_at is None:
            return None
        return (workspace.partner_enrolled_at, workspace.partner_enrolled_at + timedelta(days=STARTER_BONUS_DAYS))

    async def close_prior_month(self, partner_workspace_id: UUID, now: datetime | None = None) -> int:
        now = now or utcnow()
        workspace = await self.db.get(Workspace, partner_workspace_id)
        if workspace is None:
            return 0
        tz = CONFIG.TIMEZONE
        target = _month_floor(now, tz)  # close everything strictly before the current LOCAL month
        latest_end = (
            await self.db.execute(
                select(func.max(PartnerStatement.period_end)).where(
                    PartnerStatement.partner_workspace_id == partner_workspace_id
                )
            )
        ).scalar_one_or_none()
        if latest_end is not None:
            cursor = _month_floor(latest_end, tz)
        else:
            earliest_paid = (
                await self.db.execute(
                    select(func.min(Payment.paid_at))
                    .select_from(Payment)
                    .join(Workspace, Payment.workspace_id == Workspace.id)
                    .where(Workspace.partner_id == partner_workspace_id, Payment.paid_at.is_not(None))
                )
            ).scalar_one_or_none()
            if earliest_paid is None:
                return 0  # no referred-customer payments ever — nothing to close
            cursor = _month_floor(earliest_paid, tz)

        created = 0
        for _ in range(MAX_CATCHUP_MONTHS):  # backstop; a partner unclosed longer is an ops escalation
            if cursor >= target:
                break
            created += await self._close_one_month(workspace, cursor, _next_month_start(cursor, tz), now)
            cursor = _next_month_start(cursor, tz)
        return created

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

        period = await self._compute_period(
            workspace.id, period_start, period_end, as_of=period_end, bonus_window=self._bonus_window(workspace)
        )
        new = [a for a in period if a.gross_commission > 0]
        if not new:
            return 0

        for acc in new:
            self.db.add(
                PartnerStatement(
                    partner_workspace_id=workspace.id,
                    period_start=period_start,
                    period_end=period_end,
                    currency=CurrencyEnum(acc.currency),
                    tier=acc.tier,
                    gross_commission=acc.gross_commission,
                    line_items=[c.model_dump(mode="json") for c in acc.customers],
                    status=PartnerStatementStatusEnum.CONFIRMED,
                    confirmed_at=now,
                )
            )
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
            .values(referral_code=self._generate_code(), partner_enrolled_at=utcnow())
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
        current_start = _month_floor(now, tz)
        bonus_window = self._bonus_window(workspace)
        accrued = await self._compute_period(
            partner_workspace_id,
            current_start,
            _next_month_start(current_start, tz),
            now,
            bonus_window,
        )
        if not accrued:
            # No referrals yet — still show the tier and the ticking §4.5 bonus window, not a blank page.
            tier_key, pct, next_threshold = _qualified_tier(0)
            bonus_open = (
                tier_key in STARTER_BONUS_TIERS
                and bonus_window is not None
                and bonus_window[0] <= now < bonus_window[1]
            )
            accrued = [
                PartnerAccrued(
                    currency=workspace.billing_currency.value,
                    tier=tier_key,
                    base_share=pct / 100,
                    active_mrr=0,
                    next_threshold=next_threshold,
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
        statement = await self.db.get(PartnerStatement, statement_id, with_for_update=True)
        if statement is None:
            return None

        if statement.status == PartnerStatementStatusEnum.PAID:
            raise ValueError("statement_already_paid")  # never overwrite a recorded payout
        if not 0 <= paid_amount <= statement.gross_commission:
            raise ValueError("paid_amount_out_of_range")
        statement.status = PartnerStatementStatusEnum.PAID
        statement.paid_at = utcnow()
        statement.paid_amount = paid_amount
        statement.payout_reference = payout_reference
        await self.db.commit()
        return statement


async def get_partner_service(db: AsyncSession = Depends(get_db)) -> PartnerService:
    return PartnerService(db)
