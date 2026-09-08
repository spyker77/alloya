from calendar import monthrange
from datetime import UTC, datetime

import time_machine
from hypothesis import given
from hypothesis import strategies as st

from src.models.billing import RENEWAL_DUE_LEAD, Subscription
from src.services.subscription_period import grant_period, renew_period

NOW = datetime(2027, 6, 15, 9, 30, tzinfo=UTC)
ANCHORS = st.integers(min_value=1, max_value=31)
STARTS = st.integers(
    min_value=int(datetime(2024, 1, 1, tzinfo=UTC).timestamp()),
    max_value=int(datetime(2032, 12, 31, tzinfo=UTC).timestamp()),
).map(lambda ts: datetime.fromtimestamp(ts, UTC))


def _subscription(anchor: int) -> Subscription:
    return Subscription(billing_anchor_day=anchor)


@given(anchor=ANCHORS, starts_at=STARTS)
def test_a_granted_period_always_ends_after_it_begins(anchor, starts_at):
    with time_machine.travel(NOW, tick=False):
        start, end = grant_period(_subscription(anchor), starts_at)

    assert end > start


@given(anchor=ANCHORS, starts_at=STARTS)
def test_a_granted_period_always_ends_in_the_future(anchor, starts_at):
    with time_machine.travel(NOW, tick=False):
        _, end = grant_period(_subscription(anchor), starts_at)

    assert end > NOW


@given(starts_at=STARTS)
def test_the_payment_that_opened_a_period_is_never_inside_the_next_renewal_window(starts_at):
    with time_machine.travel(NOW, tick=False):
        start, end = grant_period(_subscription(starts_at.day), starts_at)

    assert start < end - RENEWAL_DUE_LEAD


@given(anchor=ANCHORS, starts_at=STARTS, cycles=st.integers(min_value=2, max_value=8))
def test_consecutive_renewals_leave_no_gap_and_no_overlap(anchor, starts_at, cycles):
    subscription = _subscription(anchor)
    chain = []
    with time_machine.travel(NOW, tick=False) as clock:
        chain.append(grant_period(subscription, starts_at))
        for _ in range(cycles - 1):
            clock.move_to(subscription.current_period_end)
            chain.append(renew_period(subscription))

    assert [end for _, end in chain[:-1]] == [start for start, _ in chain[1:]]


@given(anchor=ANCHORS, starts_at=STARTS)
def test_the_anchor_day_is_clamped_to_a_day_the_month_actually_has(anchor, starts_at):
    with time_machine.travel(NOW, tick=False):
        _, end = grant_period(_subscription(anchor), starts_at)

    assert end.day == min(anchor, monthrange(end.year, end.month)[1])
