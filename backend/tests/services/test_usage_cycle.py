from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from src.enums.billing import EntitlementHoldReasonEnum
from src.models.billing import BillingPlan, Subscription
from src.models.usage_cycle import SubscriptionUsageCycle
from src.services.usage_cycle import (
    bundle_credit_seconds,
    bundle_seconds_used,
    consume_bundle_seconds,
    cycle_allowance_seconds,
    cycle_end_for,
    cycle_start_for,
    debit_minor,
    rebase_cycle_bundle,
    roll_usage_cycle,
    settled_bundle_seconds,
    start_usage_cycle,
)
from src.utils.billing_dates import add_months

ANCHOR = 15
START = datetime(2027, 3, 15, tzinfo=UTC)


def _sub(used=0, debited=0, credit=0):
    return Subscription(
        billing_anchor_day=ANCHOR,
        current_period_start=START,
        current_period_end=START + timedelta(days=31),
        usage_cycle_start=START,
        cycle_bundle_seconds_used=used,
        cycle_bundle_credit_seconds=credit,
        cycle_debit_minor=debited,
    )


@pytest.mark.parametrize("month", range(1, 12))
def test_the_cycle_is_always_one_calendar_month(month):
    subscription = _sub()
    now = START + timedelta(days=31 * month)

    span = (cycle_end_for(subscription, now) - cycle_start_for(subscription, now)).days

    assert 28 <= span <= 31


def test_a_monthly_period_holds_exactly_one_cycle_so_nothing_rolls_mid_period():
    subscription = _sub(used=60_000, debited=5_000)

    rolled = [roll_usage_cycle(subscription, START + timedelta(days=d)) for d in (1, 15, 30, 32)]

    assert rolled == [False, False, False, False]
    assert subscription.cycle_bundle_seconds_used == 60_000


def test_the_same_month_leaves_the_odometers_alone():
    subscription = _sub(used=60_000, debited=5_000, credit=15_000)

    rolled = roll_usage_cycle(subscription, START + timedelta(days=5))

    assert rolled is False
    assert (subscription.cycle_bundle_seconds_used, subscription.cycle_debit_minor) == (60_000, 5_000)
    assert subscription.cycle_bundle_credit_seconds == 15_000


@pytest.mark.parametrize("reader", [bundle_seconds_used, debit_minor, bundle_credit_seconds])
def test_a_stale_odometer_reads_as_spent_nothing_without_being_written(reader):
    subscription = _sub(used=60_000, debited=5_000, credit=15_000)
    subscription.entitlement_hold_until = START + timedelta(days=60)
    subscription.entitlement_hold_reason = EntitlementHoldReasonEnum.CARD_RETRY

    assert reader(subscription, START + timedelta(days=5)) > 0
    assert reader(subscription, START + timedelta(days=40)) == 0
    assert subscription.usage_cycle_start == START


@pytest.mark.parametrize("years", [1, 3, 10])
def test_a_long_dormant_subscription_stops_at_the_last_cycle_it_paid_for(years):
    subscription = _sub()
    now = START + timedelta(days=365 * years)

    start = cycle_start_for(subscription, now)

    assert subscription.usage_cycle_start <= start < subscription.current_period_end


@pytest.mark.parametrize("anchor", [28, 29, 30, 31])
def test_the_anchor_day_never_drifts_backwards_through_february(anchor):
    subscription = _sub()
    subscription.billing_anchor_day = anchor
    subscription.usage_cycle_start = datetime(2028, 1, min(anchor, 31), tzinfo=UTC)

    days = {
        cycle_start_for(subscription, subscription.usage_cycle_start + timedelta(days=31 * m)).day for m in range(12)
    }

    assert max(days) == anchor


@given(
    anchor_day=st.integers(min_value=1, max_value=31),
    cycle_day=st.integers(min_value=1, max_value=31),
    offset_days=st.integers(min_value=0, max_value=400),
)
def test_the_cycle_never_starts_before_its_own_anchor(anchor_day, cycle_day, offset_days):
    cycle_anchor = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=cycle_day - 1)
    subscription = _sub()
    subscription.billing_anchor_day = anchor_day
    subscription.usage_cycle_start = cycle_anchor
    now = cycle_anchor + timedelta(days=offset_days)

    start = cycle_start_for(subscription, now)

    assert cycle_anchor <= start <= now


@pytest.mark.parametrize("new_anchor", [1, 15, 28])
def test_reanchoring_payment_does_not_change_the_existing_usage_anniversary(new_anchor):
    subscription = _sub()
    subscription.usage_cycle_start = datetime(2026, 1, 31, tzinfo=UTC)
    subscription.billing_anchor_day = 31
    subscription.cycle_debit_minor = 42_000
    now = datetime(2026, 2, 1, tzinfo=UTC)

    roll_usage_cycle(subscription, now)
    subscription.billing_anchor_day = new_anchor

    assert cycle_start_for(subscription, now) == subscription.usage_cycle_start
    assert cycle_end_for(subscription, now) == datetime(2026, 2, 28, tzinfo=UTC)
    assert subscription.cycle_debit_minor == 42_000


def test_a_new_service_grant_explicitly_starts_a_new_usage_anniversary():
    subscription = _sub(used=10_000, debited=42_000, credit=15_000)
    at = datetime(2027, 4, 7, tzinfo=UTC)

    start_usage_cycle(subscription, at, at.day)

    assert subscription.usage_anchor_day == 7
    assert subscription.usage_cycle_start == at
    assert cycle_end_for(subscription, at) == add_months(7, at, 1)
    assert subscription.cycle_bundle_seconds_used == 0
    assert subscription.cycle_bundle_credit_seconds == 0
    assert subscription.cycle_debit_minor == 0


def test_a_trial_bundle_is_one_shot_and_never_refills():
    trial = _sub(used=3600)
    trial.current_period_end = None

    used = [bundle_seconds_used(trial, START + timedelta(days=d)) for d in (1, 31, 62, 400)]

    assert used == [3600, 3600, 3600, 3600]


def test_a_period_nobody_renewed_never_refills_the_bundle():
    lapsed = _sub(used=30_000)
    lapsed.current_period_end = START + timedelta(days=31)

    used = [bundle_seconds_used(lapsed, START + timedelta(days=d)) for d in (5, 32, 65, 400)]

    assert used == [30_000] * 4


def test_a_promised_dunning_window_can_open_the_next_monthly_usage_cycle():
    subscription = _sub(used=30_000, debited=5_000, credit=15_000)
    subscription.current_period_end = datetime(2027, 4, 15, tzinfo=UTC)
    subscription.entitlement_hold_until = datetime(2027, 4, 30, tzinfo=UTC)
    subscription.entitlement_hold_reason = EntitlementHoldReasonEnum.CARD_RETRY

    rolled = roll_usage_cycle(subscription, datetime(2027, 4, 16, tzinfo=UTC))

    assert rolled is True
    assert subscription.usage_cycle_start == datetime(2027, 4, 15, tzinfo=UTC)
    assert (subscription.cycle_bundle_seconds_used, subscription.cycle_debit_minor) == (0, 0)
    assert subscription.cycle_bundle_credit_seconds == 0


def test_rebasing_credit_never_counts_it_as_consumption_or_carries_it_into_next_month():
    sub = _sub(used=6_000)
    plan = BillingPlan(included_minutes=500)
    cycle = SubscriptionUsageCycle(starts_at=START, bundle_seconds_used=6_000, bundle_adjustment_seconds=0)
    at = START + timedelta(days=15)

    rebase_cycle_bundle(sub, cycle, -9_000)
    assert (sub.cycle_bundle_seconds_used, sub.cycle_bundle_credit_seconds) == (0, 9_000)
    assert cycle.bundle_seconds_used == 6_000
    assert cycle.bundle_adjustment_seconds == -6_000
    assert cycle_allowance_seconds(sub, plan, at) - bundle_seconds_used(sub, at) == 39_000

    consume_bundle_seconds(sub, cycle, 120)
    rebase_cycle_bundle(sub, cycle, settled_bundle_seconds(sub, at))
    assert (sub.cycle_bundle_seconds_used, sub.cycle_bundle_credit_seconds) == (0, 8_880)
    assert cycle.bundle_seconds_used == 6_120
    assert sub.cycle_bundle_seconds_used - cycle.bundle_adjustment_seconds == cycle.bundle_seconds_used
    sub.entitlement_hold_until = datetime(2027, 4, 30, tzinfo=UTC)
    next_month = datetime(2027, 4, 15, tzinfo=UTC)
    assert cycle_allowance_seconds(sub, plan, next_month) == 30_000
    assert sub.cycle_bundle_credit_seconds == 8_880
    assert roll_usage_cycle(sub, next_month) is True
    assert sub.cycle_bundle_credit_seconds == 0


@given(offset_days=st.integers(min_value=0, max_value=800))
def test_a_cycle_never_starts_at_or_after_the_paid_period_ends(offset_days):
    subscription = _sub(used=1_000)

    start = cycle_start_for(subscription, START + timedelta(days=offset_days))

    assert start < subscription.current_period_end


def _month_end_sub(anchor_day=31):
    start = datetime(2027, 1, anchor_day, tzinfo=UTC)
    return Subscription(
        billing_anchor_day=anchor_day,
        current_period_start=start,
        current_period_end=datetime(2029, 1, 1, tzinfo=UTC),
        usage_cycle_start=start,
        cycle_bundle_seconds_used=0,
        cycle_debit_minor=0,
    )


def test_a_month_end_anchor_survives_february_instead_of_drifting_earlier_forever():
    sub = _month_end_sub()

    for month, day in [(2, 28), (3, 31), (4, 30), (5, 31), (6, 30), (7, 31)]:
        roll_usage_cycle(sub, datetime(2027, month, day, 12, tzinfo=UTC))

    assert sub.usage_cycle_start.day == 31


def test_the_usage_cycle_never_resets_before_the_payment_it_is_paid_by():
    sub = _month_end_sub()
    roll_usage_cycle(sub, datetime(2027, 2, 28, 12, tzinfo=UTC))

    march = cycle_start_for(sub, datetime(2027, 3, 31, 12, tzinfo=UTC))

    assert march.day == 31


def test_rolling_a_february_cycle_keeps_the_month_end_anchor():
    subscription = _sub()
    start_usage_cycle(subscription, datetime(2027, 1, 31, 12, tzinfo=UTC), 31)

    assert roll_usage_cycle(subscription, datetime(2027, 2, 28, 13, tzinfo=UTC)) is True
    assert subscription.usage_anchor_day == 31

    assert roll_usage_cycle(subscription, datetime(2027, 3, 31, 13, tzinfo=UTC)) is True
    assert subscription.usage_anchor_day == 31
    assert subscription.usage_cycle_start.day == 31


@pytest.mark.parametrize("used,remaining", [(0, 204_000), (120_000, 84_000), (174_000, 30_000), (240_000, 0)])
def test_a_prepaid_tariff_boundary_blends_both_allowances_until_the_cycle_rolls(used, remaining):
    boundary = datetime(2026, 9, 9, tzinfo=UTC)
    old = BillingPlan(id=uuid4(), included_minutes=10_000)
    new = BillingPlan(id=uuid4(), included_minutes=1_000)
    sub = Subscription(
        plan=new,
        plan_id=new.id,
        previous_plan=old,
        previous_plan_id=old.id,
        billing_anchor_day=9,
        usage_anchor_day=1,
        current_period_start=boundary,
        current_period_end=datetime(2026, 10, 9, tzinfo=UTC),
        usage_cycle_start=datetime(2026, 9, 1, tzinfo=UTC),
        cycle_bundle_seconds_used=used,
        cycle_debit_minor=250,
    )

    def left(plan, at):
        return max(0, cycle_allowance_seconds(sub, plan, at) - bundle_seconds_used(sub, at))

    assert left(old, boundary - timedelta(microseconds=1)) == 600_000 - used
    assert left(new, boundary) == remaining
    assert left(new, boundary + timedelta(days=10)) == remaining
    assert left(new, datetime(2026, 10, 1, tzinfo=UTC)) == 60_000
    assert sub.cycle_bundle_seconds_used == used
    assert sub.cycle_debit_minor == debit_minor(sub, boundary) == 250
    assert sub.previous_plan_id == old.id


def test_a_pending_tariff_adjustment_projects_over_an_unpersisted_monthly_roll():
    boundary = datetime(2026, 9, 9, tzinfo=UTC)
    old = BillingPlan(id=uuid4(), included_minutes=1_000)
    new = BillingPlan(id=uuid4(), included_minutes=10_000)
    sub = Subscription(
        plan=new,
        plan_id=new.id,
        previous_plan=old,
        previous_plan_id=old.id,
        billing_anchor_day=9,
        usage_anchor_day=1,
        current_period_start=boundary,
        current_period_end=datetime(2026, 10, 9, tzinfo=UTC),
        usage_cycle_start=datetime(2026, 8, 1, tzinfo=UTC),
        cycle_bundle_seconds_used=60_000,
        cycle_debit_minor=250,
    )

    assert cycle_allowance_seconds(sub, old, boundary - timedelta(microseconds=1)) == 60_000
    assert cycle_allowance_seconds(sub, new, boundary) == 456_000
    assert cycle_allowance_seconds(sub, new, boundary + timedelta(days=10)) == 456_000
    assert bundle_seconds_used(sub, boundary) == 0
    assert debit_minor(sub, boundary) == 0
    assert roll_usage_cycle(sub, boundary) is True
    assert cycle_allowance_seconds(sub, new, boundary) == 456_000
    assert sub.cycle_bundle_seconds_used == 0
    assert cycle_allowance_seconds(sub, new, datetime(2026, 10, 1, tzinfo=UTC)) == 600_000
