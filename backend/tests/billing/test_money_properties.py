from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from src.models.billing import BillingPlan, Subscription
from src.models.usage_cycle import SubscriptionUsageCycle
from src.services.billing import _calculate_plan_cost
from src.services.payment_plan_change import elapsed_share_of_bundle_delta
from src.services.subscription_period import renewal_window_opens_at
from src.services.usage_cycle import rebase_cycle_bundle
from src.utils.billing_dates import prorate_amount

PERIOD_START = datetime(2027, 3, 1, tzinfo=UTC)
CYCLE_SECONDS = int((datetime(2027, 4, 1, tzinfo=UTC) - PERIOD_START).total_seconds())
AMOUNTS = st.integers(min_value=0, max_value=100_000_000)
PERCENTS = st.integers(min_value=0, max_value=100)
SECONDS = st.integers(min_value=0, max_value=60 * 60 * 24)
OFFSETS = st.integers(min_value=-86_400, max_value=40 * 86_400)
MINUTES = st.integers(min_value=0, max_value=100_000)


@given(full=AMOUNTS, offset=OFFSETS)
def test_proration_never_returns_more_than_the_whole_or_less_than_nothing(full, offset):
    charged = prorate_amount(
        full,
        PERIOD_START,
        PERIOD_START + timedelta(days=30),
        PERIOD_START + timedelta(seconds=offset),
    )

    assert 0 <= charged <= full


@given(full=AMOUNTS, a=OFFSETS, b=OFFSETS)
def test_proration_never_grows_as_the_period_burns_down(full, a, b):
    earlier, later = min(a, b), max(a, b)
    end = PERIOD_START + timedelta(days=30)

    assert prorate_amount(full, PERIOD_START, end, PERIOD_START + timedelta(seconds=earlier)) >= prorate_amount(
        full,
        PERIOD_START,
        end,
        PERIOD_START + timedelta(seconds=later),
    )


@given(seconds=SECONDS, rate=st.integers(min_value=0, max_value=100_000))
def test_call_cost_is_never_negative_and_never_shrinks_with_duration(seconds, rate):
    assert _calculate_plan_cost(seconds, rate) >= 0
    assert _calculate_plan_cost(seconds, rate) <= _calculate_plan_cost(seconds + 60, rate)


def _sub(used: int) -> Subscription:
    return Subscription(
        billing_anchor_day=1,
        current_period_start=PERIOD_START,
        current_period_end=PERIOD_START + timedelta(days=30),
        usage_cycle_start=PERIOD_START,
        cycle_bundle_seconds_used=used,
    )


def _plan(minutes: int) -> BillingPlan:
    return BillingPlan(included_minutes=minutes, monthly_price=0, price_per_extra_minute=0)


@given(used=SECONDS, old=MINUTES, new=MINUTES, offset=st.integers(min_value=0, max_value=CYCLE_SECONDS - 1))
def test_a_plan_change_never_stores_usage_below_zero(used, old, new, offset):
    subscription = _sub(used)
    cycle = SubscriptionUsageCycle(starts_at=PERIOD_START, bundle_seconds_used=used, bundle_adjustment_seconds=0)
    rebased = elapsed_share_of_bundle_delta(
        subscription,
        _plan(old),
        _plan(new),
        PERIOD_START + timedelta(seconds=offset),
    )

    rebase_cycle_bundle(subscription, cycle, rebased)

    assert subscription.cycle_bundle_seconds_used >= 0
    assert subscription.cycle_bundle_seconds_used - cycle.bundle_adjustment_seconds == used


@given(used=SECONDS, old=MINUTES, new=MINUTES)
def test_an_upgrade_at_the_very_start_grants_the_whole_bundle_delta(used, old, new):
    rebased = elapsed_share_of_bundle_delta(_sub(used), _plan(old), _plan(new), PERIOD_START)

    assert rebased == used


@given(
    used=SECONDS,
    old=MINUTES,
    new=MINUTES,
    a=st.integers(min_value=0, max_value=CYCLE_SECONDS - 1),
    b=st.integers(min_value=0, max_value=CYCLE_SECONDS - 1),
)
def test_the_later_in_the_cycle_the_less_of_the_bundle_delta_is_granted(used, old, new, a, b):
    earlier = elapsed_share_of_bundle_delta(
        _sub(used),
        _plan(old),
        _plan(new),
        PERIOD_START + timedelta(seconds=min(a, b)),
    )
    later = elapsed_share_of_bundle_delta(
        _sub(used),
        _plan(old),
        _plan(new),
        PERIOD_START + timedelta(seconds=max(a, b)),
    )

    assert later >= earlier if new >= old else later <= earlier


@given(days=st.integers(min_value=1, max_value=400))
def test_the_renewal_window_always_opens_before_the_period_ends(days):
    subscription = _sub(0)
    subscription.current_period_end = PERIOD_START + timedelta(days=days)

    assert renewal_window_opens_at(subscription) < subscription.current_period_end
