from datetime import UTC, datetime

import pytest

from src.utils.billing_dates import prorate_amount


def _dt(year: int, month: int, day: int, hour: int = 0) -> datetime:
    return datetime(year, month, day, hour, tzinfo=UTC)


@pytest.mark.parametrize(
    "as_of,expected",
    [
        (_dt(2026, 1, 1), 3100),  # as_of == period_start → full amount
        (_dt(2026, 2, 1), 0),  # as_of == period_end → 0
        (_dt(2026, 3, 1), 0),  # as_of after period_end → 0
        (_dt(2025, 12, 1), 3100),  # as_of before period_start → full amount
    ],
)
def test_prorate_amount_boundary_conditions(as_of: datetime, expected: int):
    start = _dt(2026, 1, 1)
    end = _dt(2026, 2, 1)
    assert prorate_amount(3100, start, end, as_of) == expected


@pytest.mark.parametrize(
    "full_amount,start,end,as_of,expected",
    [
        # Halfway through a 30-day period.
        (3000, _dt(2026, 1, 1), _dt(2026, 1, 31), _dt(2026, 1, 16), 1500),
        # Halfway through a 31-day period (15.5 days in).
        (
            3100,
            _dt(2026, 1, 1),
            _dt(2026, 2, 1),
            datetime(2026, 1, 16, 12, 0, 0, tzinfo=UTC),
            1550,
        ),
    ],
)
def test_prorate_amount_halfway(
    full_amount: int,
    start: datetime,
    end: datetime,
    as_of: datetime,
    expected: int,
):
    assert prorate_amount(full_amount, start, end, as_of) == expected


@pytest.mark.parametrize(
    "as_of,expected",
    [
        (_dt(2026, 1, 16), 1000),  # 15 days in, 5 remaining = 25%
        (_dt(2026, 1, 6), 3000),  # 5 days in, 15 remaining = 75%
    ],
)
def test_prorate_amount_quarters(as_of: datetime, expected: int):
    start = _dt(2026, 1, 1)
    end = _dt(2026, 1, 21)
    assert prorate_amount(4000, start, end, as_of) == expected


def test_prorate_amount_rounds_down():
    start = _dt(2026, 1, 1)
    end = _dt(2026, 1, 4)  # 3 days
    # 1 day remaining out of 3 → 1000/3 = 333.33... → 333
    at = _dt(2026, 1, 3)
    assert prorate_amount(1000, start, end, at) == 333


def test_prorate_amount_zero_amount():
    start = _dt(2026, 1, 1)
    end = _dt(2026, 2, 1)
    mid = _dt(2026, 1, 15)
    assert prorate_amount(0, start, end, mid) == 0


def test_prorate_amount_one_kopeck_floors_to_zero():
    start = _dt(2026, 1, 1)
    end = _dt(2026, 1, 3)
    mid = datetime(2026, 1, 2, 12, 0, 0, tzinfo=UTC)
    # 0.5 days remaining out of 2 days total → 1 * 0.25 = 0.25 → 0
    assert prorate_amount(1, start, end, mid) == 0


def test_prorate_amount_zero_length_period():
    same = _dt(2026, 1, 15)
    assert prorate_amount(5000, same, same, same) == 0


def test_prorate_amount_inverted_period():
    start = _dt(2026, 2, 1)
    end = _dt(2026, 1, 1)
    mid = _dt(2026, 1, 15)
    assert prorate_amount(5000, start, end, mid) == 0


def test_prorate_amount_very_short_period():
    start = datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC)
    end = datetime(2026, 1, 1, 11, 0, 0, tzinfo=UTC)
    mid = datetime(2026, 1, 1, 10, 30, 0, tzinfo=UTC)
    assert prorate_amount(1000, start, end, mid) == 500


def test_prorate_amount_large_amount():
    start = _dt(2026, 1, 1)
    end = _dt(2026, 2, 1)  # 31 days
    # 10 days remaining
    at = _dt(2026, 1, 22)
    # 10/31 * 10_000_000 = 3_225_806.45... → 3_225_806
    expected = int(10_000_000 * 10 / 31)
    assert prorate_amount(10_000_000, start, end, at) == expected


def test_prorate_amount_near_period_end():
    # 1 day remaining out of a 31-day period → 1/31 of full amount.
    # Exercises the edge case at the tail of a plan-change proration.
    start = _dt(2026, 3, 1)
    end = _dt(2026, 4, 1)
    at = _dt(2026, 3, 31)
    assert prorate_amount(1500_00, start, end, at) == int(1500_00 * 1 / 31)
