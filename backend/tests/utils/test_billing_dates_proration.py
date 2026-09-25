from datetime import UTC, datetime

import pytest

from src.utils.billing_dates import prorate_amount


def _dt(year: int, month: int, day: int, hour: int = 0) -> datetime:
    return datetime(year, month, day, hour, tzinfo=UTC)


@pytest.mark.parametrize(
    "as_of,expected",
    [
        (_dt(2026, 1, 1), 3100),
        (_dt(2026, 2, 1), 0),
        (_dt(2026, 3, 1), 0),
        (_dt(2025, 12, 1), 3100),
    ],
    ids=["at-period-start", "at-period-end", "after-period-end", "before-period-start"],
)
def test_prorate_amount_boundary_conditions(as_of: datetime, expected: int):
    start = _dt(2026, 1, 1)
    end = _dt(2026, 2, 1)
    assert prorate_amount(3100, start, end, as_of) == expected


@pytest.mark.parametrize(
    "full_amount,start,end,as_of,expected",
    [
        (3000, _dt(2026, 1, 1), _dt(2026, 1, 31), _dt(2026, 1, 16), 1500),
        (
            3100,
            _dt(2026, 1, 1),
            _dt(2026, 2, 1),
            datetime(2026, 1, 16, 12, 0, 0, tzinfo=UTC),
            1550,
        ),
    ],
    ids=["half-of-30-days", "half-of-31-days"],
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
        (_dt(2026, 1, 16), 1000),
        (_dt(2026, 1, 6), 3000),
    ],
    ids=["quarter-remaining", "three-quarters-remaining"],
)
def test_prorate_amount_quarters(as_of: datetime, expected: int):
    start = _dt(2026, 1, 1)
    end = _dt(2026, 1, 21)
    assert prorate_amount(4000, start, end, as_of) == expected


def test_prorate_amount_rounds_down():
    start = _dt(2026, 1, 1)
    end = _dt(2026, 1, 4)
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
    end = _dt(2026, 2, 1)
    at = _dt(2026, 1, 22)
    expected = int(10_000_000 * 10 / 31)
    assert prorate_amount(10_000_000, start, end, at) == expected


def test_prorate_amount_near_period_end():
    start = _dt(2026, 3, 1)
    end = _dt(2026, 4, 1)
    at = _dt(2026, 3, 31)
    assert prorate_amount(1500_00, start, end, at) == int(1500_00 * 1 / 31)
