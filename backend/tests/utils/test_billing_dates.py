from datetime import UTC, datetime

import pytest

from src.enums.billing import BillingIntervalEnum
from src.utils.billing_dates import next_billing_date


def _dt(year: int, month: int, day: int) -> datetime:
    return datetime(year, month, day, tzinfo=UTC)


def _dtt(year: int, month: int, day: int, hour: int, minute: int, second: int) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=UTC)


@pytest.mark.parametrize(
    "anchor,from_date,expected",
    [
        # Standard month transitions.
        (15, _dt(2026, 1, 15), _dt(2026, 2, 15)),
        (1, _dt(2026, 3, 1), _dt(2026, 4, 1)),
        (30, _dt(2026, 4, 30), _dt(2026, 5, 30)),
        # Year boundary.
        (15, _dt(2026, 12, 15), _dt(2027, 1, 15)),
        (31, _dt(2026, 12, 31), _dt(2027, 1, 31)),
    ],
)
def test_next_billing_date_monthly_standard(anchor: int, from_date: datetime, expected: datetime):
    assert next_billing_date(anchor, from_date) == expected


def test_next_billing_date_sequential_months():
    d1 = _dt(2026, 1, 15)
    d2 = next_billing_date(15, d1)
    d3 = next_billing_date(15, d2)
    d4 = next_billing_date(15, d3)
    assert d2 == _dt(2026, 2, 15)
    assert d3 == _dt(2026, 3, 15)
    assert d4 == _dt(2026, 4, 15)


@pytest.mark.parametrize(
    "anchor,from_date,expected",
    [
        # 31 → Feb 28 in a non-leap year.
        (31, _dt(2026, 1, 31), _dt(2026, 2, 28)),
        # 31 → Feb 29 in a leap year (2028).
        (31, _dt(2028, 1, 31), _dt(2028, 2, 29)),
        # 30 → Feb 28.
        (30, _dt(2026, 1, 30), _dt(2026, 2, 28)),
        # 29 → Feb 28.
        (29, _dt(2026, 1, 29), _dt(2026, 2, 28)),
        # 29 → Feb 29 in a leap year.
        (29, _dt(2028, 1, 29), _dt(2028, 2, 29)),
        # 31 → Apr 30 (April has 30 days).
        (31, _dt(2026, 3, 31), _dt(2026, 4, 30)),
        # 31 → Jun 30.
        (31, _dt(2026, 5, 31), _dt(2026, 6, 30)),
    ],
)
def test_next_billing_date_anchor_clamping(anchor: int, from_date: datetime, expected: datetime):
    assert next_billing_date(anchor, from_date) == expected


def test_anchor_31_recovers_after_short_month():
    feb = next_billing_date(31, _dt(2026, 1, 31))
    assert feb == _dt(2026, 2, 28)
    mar = next_billing_date(31, feb)
    assert mar == _dt(2026, 3, 31)


def test_anchor_31_full_year_cycle():
    expected_days = [28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31, 31]
    d = _dt(2026, 1, 31)
    for i, expected_day in enumerate(expected_days):
        d = next_billing_date(31, d)
        month = (i + 2) if (i + 2) <= 12 else (i + 2 - 12)
        assert d.day == expected_day, f"Month {month}: expected day {expected_day}, got {d.day}"


@pytest.mark.parametrize(
    "anchor,from_date,expected",
    [
        # Hour, minute, second, tzinfo must survive the transition.
        (15, _dtt(2026, 1, 15, 14, 30, 45), _dtt(2026, 2, 15, 14, 30, 45)),
        # Time preserved on clamped day.
        (31, _dtt(2026, 1, 31, 3, 0, 0), _dtt(2026, 2, 28, 3, 0, 0)),
    ],
)
def test_next_billing_date_preserves_time(anchor: int, from_date: datetime, expected: datetime):
    result = next_billing_date(anchor, from_date)
    assert result == expected
    assert result.tzinfo == from_date.tzinfo


@pytest.mark.parametrize(
    "anchor,from_date,expected",
    [
        # Basic yearly rollover.
        (15, _dt(2026, 6, 15), _dt(2027, 6, 15)),
        # Feb 29 in leap year → Feb 28 in non-leap year.
        (29, _dt(2028, 2, 29), _dt(2029, 2, 28)),
        # December rollover.
        (25, _dt(2026, 12, 25), _dt(2027, 12, 25)),
    ],
)
def test_next_billing_date_yearly(anchor: int, from_date: datetime, expected: datetime):
    assert next_billing_date(anchor, from_date, BillingIntervalEnum.YEARLY) == expected


def test_next_billing_date_yearly_preserves_time():
    d = _dtt(2026, 3, 15, 10, 0, 0)
    result = next_billing_date(15, d, BillingIntervalEnum.YEARLY)
    assert result == _dtt(2027, 3, 15, 10, 0, 0)


def test_anchor_1_always_valid():
    d = _dt(2026, 1, 1)
    for _ in range(12):
        d = next_billing_date(1, d)
        assert d.day == 1


def test_from_date_day_differs_from_anchor():
    # Feb 28 with anchor 31 → should go to Mar 31, not Mar 28.
    result = next_billing_date(31, _dt(2026, 2, 28))
    assert result == _dt(2026, 3, 31)


@pytest.mark.parametrize("anchor", [28, 29, 30, 31])
def test_high_anchors_never_error(anchor: int):
    d = _dt(2026, 1, min(anchor, 31))
    for _ in range(24):  # 2 full years
        d = next_billing_date(anchor, d)
        assert 1 <= d.day <= 31
