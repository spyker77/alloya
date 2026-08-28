from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from unittest.mock import patch

import pytest
from hypothesis import given
from hypothesis import strategies as st
from tests.billing._spec import partner_tier_write_sites, report

from src.enums.partner import PartnerTierEnum
from src.services.partner_tier import (
    COMMISSION_SCHEDULES,
    TIER_PROTECTION_MONTHS,
    CommissionSchedule,
    Tier,
    add_months,
    commission_on,
    month_start,
    months_between,
    qualified_tier,
    tier_rank,
    tier_standing,
    tier_terms,
)
from src.utils.time_utils import utcnow

TIER_CHOKEPOINT = "src/services/partner_tier.py"
TZ = "Europe/Moscow"
MARCH = datetime(2027, 3, 1, tzinfo=UTC)
INTEGRATOR_MRR = 100_000_00
STRATEGIST_MRR = 1_000_000_00
AMOUNTS = st.integers(min_value=0, max_value=100_000_000)
PERCENTS = st.integers(min_value=0, max_value=100)
TIERS = st.sampled_from(list(PartnerTierEnum))


def months_ago(count):
    return add_months(MARCH, -count, TZ)


@pytest.mark.parametrize(
    "spend,pct,expected",
    [
        (50_000, 30, 15_000),
        (0, 30, 0),
        (1, 50, 1),  # 0.5 -> round HALF UP -> 1 (banker's rounding would give 0)
        (33_333, 30, 10_000),  # 9999.9 -> 10000
    ],
)
def test_commission_round_half_up(spend, pct, expected):
    assert commission_on(spend, pct) == expected
    assert isinstance(commission_on(spend, pct), int)


def test_commission_money_invariants():
    for spend in range(0, 100_001, 311):
        for pct in (10, 20, 30, 50):
            c = commission_on(spend, pct)
            ref = int((Decimal(spend * pct) / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            assert c == ref
            assert isinstance(c, int)
            assert 0 <= c <= spend
    assert commission_on(1000, 30) <= commission_on(1001, 30)  # monotonic in spend


@pytest.mark.parametrize(
    "active_mrr,expected_tier,expected_pct,expected_next",
    [
        (0, PartnerTierEnum.CONSULTANT, 10, 100_000_00),
        (99_999_99, PartnerTierEnum.CONSULTANT, 10, 100_000_00),  # just below 100 000 ₽
        (100_000_00, PartnerTierEnum.INTEGRATOR, 20, 1_000_000_00),  # exactly 100 000 ₽
        (999_999_99, PartnerTierEnum.INTEGRATOR, 20, 1_000_000_00),  # just below 1 000 000 ₽
        (1_000_000_00, PartnerTierEnum.STRATEGIST, 30, None),  # exactly 1 000 000 ₽
        (5_000_000_00, PartnerTierEnum.STRATEGIST, 30, None),
    ],
)
def test_qualified_tier(active_mrr, expected_tier, expected_pct, expected_next):
    tier = qualified_tier(active_mrr, utcnow())
    pct, next_threshold = tier_terms(tier, utcnow())

    assert (tier, pct, next_threshold) == (expected_tier, expected_pct, expected_next)


def test_month_floor_uses_local_month_boundary():
    dt = datetime(2026, 7, 31, 22, 0, tzinfo=UTC)
    assert month_start(dt, "Europe/Moscow") == datetime(2026, 7, 31, 21, 0, tzinfo=UTC)  # 2026-08-01 00:00 MSK
    assert month_start(dt, "UTC") == datetime(2026, 7, 1, 0, 0, tzinfo=UTC)  # the old UTC-month behavior


def test_next_month_start_increments_local_month_not_utc():
    mar_start = month_start(datetime(2026, 3, 15, 12, 0, tzinfo=UTC), "Europe/Moscow")
    assert mar_start == datetime(2026, 2, 28, 21, 0, tzinfo=UTC)  # 2026-03-01 00:00 MSK, UTC .month is February
    assert add_months(mar_start, 1, "Europe/Moscow") == datetime(2026, 3, 31, 21, 0, tzinfo=UTC)  # 2026-04-01 MSK


def test_a_rate_change_never_reprices_a_month_already_earned():
    earned_under = datetime(2026, 6, 15, tzinfo=UTC)
    raised = CommissionSchedule(
        effective_from=datetime(2027, 1, 1, tzinfo=UTC),
        tiers=(Tier(PartnerTierEnum.CONSULTANT, 25, 0),),
        starter_bonus_pct=10,
    )

    with patch("src.services.partner_tier.COMMISSION_SCHEDULES", (*COMMISSION_SCHEDULES, raised)):
        pct_then, _ = tier_terms(qualified_tier(0, earned_under), earned_under)
        pct_now, _ = tier_terms(qualified_tier(0, datetime(2027, 3, 1, tzinfo=UTC)), datetime(2027, 3, 1, tzinfo=UTC))

    assert pct_then == 10
    assert pct_now == 25


@given(spend=AMOUNTS, pct=PERCENTS)
def test_commission_never_exceeds_the_money_it_is_taken_from(spend, pct):
    earned = commission_on(spend, pct)

    assert 0 <= earned <= spend


@given(a=AMOUNTS, b=AMOUNTS, pct=PERCENTS)
def test_commission_never_shrinks_as_spend_grows(a, b, pct):
    assert commission_on(min(a, b), pct) <= commission_on(max(a, b), pct)


@pytest.mark.parametrize(
    "held,months_below,active_mrr,expected_tier,expected_protected",
    [
        (None, None, 0, PartnerTierEnum.CONSULTANT, False),
        (None, None, INTEGRATOR_MRR, PartnerTierEnum.INTEGRATOR, False),
        (PartnerTierEnum.CONSULTANT, None, INTEGRATOR_MRR, PartnerTierEnum.INTEGRATOR, False),
        (PartnerTierEnum.CONSULTANT, None, STRATEGIST_MRR, PartnerTierEnum.STRATEGIST, False),
        (PartnerTierEnum.INTEGRATOR, None, INTEGRATOR_MRR, PartnerTierEnum.INTEGRATOR, False),
        (PartnerTierEnum.INTEGRATOR, None, 0, PartnerTierEnum.INTEGRATOR, True),
        (PartnerTierEnum.INTEGRATOR, 1, 0, PartnerTierEnum.INTEGRATOR, True),
        (PartnerTierEnum.INTEGRATOR, 2, 0, PartnerTierEnum.INTEGRATOR, True),
        (PartnerTierEnum.INTEGRATOR, 3, 0, PartnerTierEnum.CONSULTANT, False),
        (PartnerTierEnum.INTEGRATOR, 9, 0, PartnerTierEnum.CONSULTANT, False),
        (PartnerTierEnum.STRATEGIST, 3, INTEGRATOR_MRR, PartnerTierEnum.INTEGRATOR, False),
        (PartnerTierEnum.STRATEGIST, 2, 0, PartnerTierEnum.STRATEGIST, True),
    ],
)
def test_a_level_survives_three_calendar_months_below_its_threshold(
    held,
    months_below,
    active_mrr,
    expected_tier,
    expected_protected,
):
    standing = tier_standing(
        held, months_ago(months_below) if months_below is not None else None, active_mrr, MARCH, TZ
    )

    assert standing.tier == expected_tier
    assert (standing.protected_until is not None) == expected_protected


def test_the_protection_clock_starts_at_the_first_month_below_and_names_the_drop_date():
    first = tier_standing(PartnerTierEnum.INTEGRATOR, None, 0, MARCH, TZ)

    assert first.below_since == MARCH
    assert first.protected_until == add_months(MARCH, TIER_PROTECTION_MONTHS, TZ)
    assert first.retain_threshold == INTEGRATOR_MRR
    assert first.pct == 20


def test_regaining_the_threshold_clears_the_clock_rather_than_pausing_it():
    resumed = tier_standing(PartnerTierEnum.INTEGRATOR, months_ago(2), INTEGRATOR_MRR, MARCH, TZ)

    assert resumed.below_since is None
    assert resumed.protected_until is None
    assert resumed.retain_threshold is None


def test_a_promotion_during_protection_wins_over_the_held_level():
    promoted = tier_standing(PartnerTierEnum.INTEGRATOR, months_ago(2), STRATEGIST_MRR, MARCH, TZ)

    assert promoted.tier == PartnerTierEnum.STRATEGIST
    assert promoted.below_since is None


@given(
    held=st.one_of(st.none(), TIERS),
    below=st.integers(min_value=0, max_value=12),
    mrr=st.integers(min_value=0, max_value=5_000_000_00),
)
def test_protection_never_pays_a_partner_less_than_they_currently_qualify_for(held, below, mrr):
    standing = tier_standing(held, months_ago(below), mrr, MARCH, TZ)

    assert tier_rank(standing.tier, MARCH) >= tier_rank(qualified_tier(mrr, MARCH), MARCH)


@given(
    held=st.one_of(st.none(), TIERS),
    below=st.integers(min_value=TIER_PROTECTION_MONTHS, max_value=60),
    mrr=st.integers(min_value=0, max_value=5_000_000_00),
)
def test_protection_always_expires_once_three_months_have_passed(held, below, mrr):
    standing = tier_standing(held, months_ago(below), mrr, MARCH, TZ)

    assert standing.tier == qualified_tier(mrr, MARCH)
    assert standing.protected_until is None


@given(
    held=st.one_of(st.none(), TIERS),
    below=st.one_of(st.none(), st.integers(min_value=0, max_value=12)),
    mrr=st.integers(min_value=0, max_value=5_000_000_00),
)
def test_a_standing_is_protected_exactly_when_it_outranks_what_was_earned(held, below, mrr):
    standing = tier_standing(held, months_ago(below) if below is not None else None, mrr, MARCH, TZ)
    outranks = tier_rank(standing.tier, MARCH) > tier_rank(qualified_tier(mrr, MARCH), MARCH)

    assert (standing.protected_until is not None) == outranks
    assert (standing.below_since is not None) == outranks
    assert (standing.retain_threshold is not None) == outranks


@pytest.mark.parametrize("months", [0, 1, 3, 11, 12, 13, 25])
def test_months_between_counts_calendar_boundaries_not_elapsed_days(months):
    assert months_between(months_ago(months), MARCH, TZ) == months


def test_only_the_tier_chokepoint_writes_the_stored_level():
    outside = [s for s in partner_tier_write_sites() if s.module != TIER_CHOKEPOINT]

    assert report(outside) == ""


def test_a_second_commission_schedule_requires_clause_14_2_1_grandfathering():
    assert len(COMMISSION_SCHEDULES) == 1
