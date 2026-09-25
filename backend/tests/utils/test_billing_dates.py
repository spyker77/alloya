from datetime import UTC, datetime

import pytest

from src.utils.billing_dates import next_billing_date


def _dt(year: int, month: int, day: int) -> datetime:
    return datetime(year, month, day, tzinfo=UTC)


def _dtt(year: int, month: int, day: int, hour: int, minute: int, second: int) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=UTC)


@pytest.mark.parametrize(
    "anchor,from_date,expected",
    [
        (15, _dt(2026, 1, 15), _dt(2026, 2, 15)),
        (1, _dt(2026, 3, 1), _dt(2026, 4, 1)),
        (30, _dt(2026, 4, 30), _dt(2026, 5, 30)),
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
        (31, _dt(2026, 1, 31), _dt(2026, 2, 28)),
        (31, _dt(2028, 1, 31), _dt(2028, 2, 29)),
        (30, _dt(2026, 1, 30), _dt(2026, 2, 28)),
        (29, _dt(2026, 1, 29), _dt(2026, 2, 28)),
        (29, _dt(2028, 1, 29), _dt(2028, 2, 29)),
        (31, _dt(2026, 3, 31), _dt(2026, 4, 30)),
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
    for expected_day in expected_days:
        d = next_billing_date(31, d)
        assert d.day == expected_day


@pytest.mark.parametrize(
    "anchor,from_date,expected",
    [
        (15, _dtt(2026, 1, 15, 14, 30, 45), _dtt(2026, 2, 15, 14, 30, 45)),
        (31, _dtt(2026, 1, 31, 3, 0, 0), _dtt(2026, 2, 28, 3, 0, 0)),
    ],
)
def test_next_billing_date_preserves_time(anchor: int, from_date: datetime, expected: datetime):
    result = next_billing_date(anchor, from_date)
    assert result == expected
    assert result.tzinfo == from_date.tzinfo


def test_anchor_1_always_valid():
    d = _dt(2026, 1, 1)
    for _ in range(12):
        d = next_billing_date(1, d)
        assert d.day == 1


def test_from_date_day_differs_from_anchor():
    result = next_billing_date(31, _dt(2026, 2, 28))
    assert result == _dt(2026, 3, 31)


@pytest.mark.parametrize("anchor", [28, 29, 30, 31])
def test_high_anchors_never_error(anchor: int):
    d = _dt(2026, 1, min(anchor, 31))
    for _ in range(24):
        d = next_billing_date(anchor, d)
        assert 1 <= d.day <= 31
