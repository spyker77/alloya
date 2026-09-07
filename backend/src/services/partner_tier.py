from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from src.enums.partner import PartnerTierEnum
from src.models.financial_archive import FinancialArchive
from src.models.workspace import Workspace


@dataclass(frozen=True)
class Tier:
    key: PartnerTierEnum
    pct: int
    threshold_minor: int


@dataclass(frozen=True)
class CommissionSchedule:
    effective_from: datetime
    tiers: tuple[Tier, ...]
    starter_bonus_pct: int


COMMISSION_SCHEDULES: tuple[CommissionSchedule, ...] = (
    CommissionSchedule(
        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
        tiers=(
            Tier(PartnerTierEnum.CONSULTANT, 10, 0),
            Tier(PartnerTierEnum.INTEGRATOR, 20, 100_000_00),
            Tier(PartnerTierEnum.STRATEGIST, 30, 1_000_000_00),
        ),
        starter_bonus_pct=10,
    ),
)

TIER_TITLES = {
    PartnerTierEnum.CONSULTANT: "Консультант",
    PartnerTierEnum.INTEGRATOR: "Интегратор",
    PartnerTierEnum.STRATEGIST: "Стратег",
}

STARTER_BONUS_DAYS = 90
STARTER_BONUS_TIERS = frozenset({PartnerTierEnum.CONSULTANT, PartnerTierEnum.INTEGRATOR})
ACTIVE_MRR_WINDOW_DAYS = 90
TIER_PROTECTION_MONTHS = 3


def schedule_in_force(as_of: datetime) -> CommissionSchedule:
    eligible = [s for s in COMMISSION_SCHEDULES if s.effective_from <= as_of]
    return max(eligible or COMMISSION_SCHEDULES, key=lambda s: s.effective_from)


def commission_on(spend_minor: int, pct: int) -> int:
    return (spend_minor * pct + 50) // 100


def qualified_tier(active_mrr_minor: int, as_of: datetime) -> PartnerTierEnum:
    tiers = schedule_in_force(as_of).tiers
    reached = [t for t in tiers if active_mrr_minor >= t.threshold_minor]
    return reached[-1].key if reached else tiers[0].key


def tier_rank(tier_key: PartnerTierEnum, as_of: datetime) -> int:
    keys = [t.key for t in schedule_in_force(as_of).tiers]
    return keys.index(tier_key) if tier_key in keys else 0


def tier_terms(tier_key: PartnerTierEnum, as_of: datetime) -> tuple[int, int | None]:
    tiers = schedule_in_force(as_of).tiers
    rank = tier_rank(tier_key, as_of)
    next_threshold = tiers[rank + 1].threshold_minor if rank + 1 < len(tiers) else None
    return tiers[rank].pct, next_threshold


def month_start(moment: datetime, tz: str) -> datetime:
    local = moment.astimezone(ZoneInfo(tz))
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def add_months(from_month_start: datetime, months: int, tz: str) -> datetime:
    local = from_month_start.astimezone(ZoneInfo(tz))
    total = local.year * 12 + local.month - 1 + months
    return local.replace(year=total // 12, month=total % 12 + 1).astimezone(UTC)


def months_between(earlier: datetime, later: datetime, tz: str) -> int:
    start = earlier.astimezone(ZoneInfo(tz))
    end = later.astimezone(ZoneInfo(tz))
    return (end.year - start.year) * 12 + end.month - start.month


@dataclass(frozen=True)
class TierStanding:
    tier: PartnerTierEnum
    pct: int
    next_threshold: int | None
    retain_threshold: int | None
    protected_until: datetime | None
    below_since: datetime | None


def tier_standing(
    held_tier: PartnerTierEnum | None,
    below_since: datetime | None,
    active_mrr_minor: int,
    period_start: datetime,
    tz: str,
) -> TierStanding:
    earned = qualified_tier(active_mrr_minor, period_start)
    if held_tier is None or tier_rank(earned, period_start) >= tier_rank(held_tier, period_start):
        pct, next_threshold = tier_terms(earned, period_start)
        return TierStanding(earned, pct, next_threshold, None, None, None)

    since = below_since or period_start
    if months_between(since, period_start, tz) >= TIER_PROTECTION_MONTHS:
        pct, next_threshold = tier_terms(earned, period_start)
        return TierStanding(earned, pct, next_threshold, None, None, None)

    pct, next_threshold = tier_terms(held_tier, period_start)
    retain = schedule_in_force(period_start).tiers[tier_rank(held_tier, period_start)].threshold_minor
    return TierStanding(
        held_tier,
        pct,
        next_threshold,
        retain,
        add_months(since, TIER_PROTECTION_MONTHS, tz),
        since,
    )


def hold_tier(partner: Workspace | FinancialArchive, standing: TierStanding) -> None:
    partner.partner_tier = standing.tier
    partner.partner_tier_below_since = standing.below_since
