from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

from src.utils.time_utils import is_within_calling_hours, parse_local_future_iso, utcnow, utcnow_iso


def test_parse_local_future_iso_accepts_aware_future():
    future = (utcnow() + timedelta(hours=1)).replace(microsecond=0)
    assert parse_local_future_iso(future.isoformat(), "Europe/Moscow") == future


def test_parse_local_future_iso_rejects_past():
    assert parse_local_future_iso((utcnow() - timedelta(hours=1)).isoformat(), "Europe/Moscow") is None


def test_parse_local_future_iso_rejects_invalid_and_empty():
    assert parse_local_future_iso("next Tuesday at 3pm", "Europe/Moscow") is None
    assert parse_local_future_iso("", "Europe/Moscow") is None
    assert parse_local_future_iso(None, "Europe/Moscow") is None
    for value in ("2099-06-15", "20990615", "2099-W24-1"):
        assert parse_local_future_iso(value, "Europe/Moscow") is None


def test_parse_local_future_iso_naive_is_local_not_utc():
    assert parse_local_future_iso("2099-06-15T15:00:00", "Europe/Moscow") == datetime(2099, 6, 15, 12, 0, tzinfo=UTC)
    assert parse_local_future_iso("2099-06-15T15:00:00", "UTC") == datetime(2099, 6, 15, 15, 0, tzinfo=UTC)
    for value in ("2099-06-15T00:00:00", "2099-06-15 00:00+03:00", "20990615T000000+0300"):
        assert parse_local_future_iso(value, "Europe/Moscow") == datetime(2099, 6, 14, 21, 0, tzinfo=UTC)
    assert parse_local_future_iso("2099-W24-1T00:00:00Z", "Europe/Moscow") == datetime(2099, 6, 8, tzinfo=UTC)


def test_utcnow_returns_aware_datetime():
    result = utcnow()

    assert isinstance(result, datetime)
    assert result.tzinfo is not None
    assert result.tzinfo == UTC


def test_utcnow_is_close_to_now():
    before = datetime.now(UTC)
    result = utcnow()
    after = datetime.now(UTC)

    assert before <= result <= after


def test_utcnow_iso_returns_string():
    result = utcnow_iso()

    assert isinstance(result, str)


def test_utcnow_iso_format():
    result = utcnow_iso()

    parsed = datetime.fromisoformat(result)
    assert parsed.tzinfo is not None
    assert "+00:00" in result or "Z" in result


def test_utcnow_iso_is_close_to_now():
    before = datetime.now(UTC)
    result = utcnow_iso()
    after = datetime.now(UTC)

    parsed = datetime.fromisoformat(result)
    assert before <= parsed <= after


WORKDAYS = [1, 2, 3, 4, 5]
EVERY_DAY = [1, 2, 3, 4, 5, 6, 7]


@pytest.mark.parametrize(
    "moment,start,end,days,expected",
    [
        (datetime(2025, 1, 15, 10, 0, tzinfo=UTC), "09:00", "18:00", WORKDAYS, True),
        (datetime(2025, 1, 15, 8, 0, tzinfo=UTC), "09:00", "18:00", WORKDAYS, False),
        (datetime(2025, 1, 15, 19, 0, tzinfo=UTC), "09:00", "18:00", WORKDAYS, False),
        (datetime(2025, 1, 18, 10, 0, tzinfo=UTC), "09:00", "18:00", WORKDAYS, False),
        (datetime(2025, 1, 18, 10, 0, tzinfo=UTC), "09:00", "18:00", [6, 7], True),
        (datetime(2025, 1, 15, 9, 0, tzinfo=UTC), "09:00", "18:00", WORKDAYS, True),
        (datetime(2025, 1, 15, 18, 0, tzinfo=UTC), "09:00", "18:00", WORKDAYS, True),
        (datetime(2025, 1, 19, 12, 0, tzinfo=UTC), "00:00", "23:59", EVERY_DAY, True),
        (datetime(2025, 1, 15, 12, 30, tzinfo=UTC), "12:00", "13:00", [3], True),
        (datetime(2025, 1, 15, 13, 1, tzinfo=UTC), "12:00", "13:00", [3], False),
    ],
    ids=[
        "inside the window",
        "before the window opens",
        "after the window closes",
        "right time on an excluded weekday",
        "a weekend-only window allows Saturday",
        "exactly at the opening minute",
        "exactly at the closing minute",
        "every day, around the clock",
        "inside a one-hour window",
        "one minute past a one-hour window",
    ],
)
def test_is_within_calling_hours(moment, start, end, days, expected):
    with patch("src.utils.time_utils.utcnow", return_value=moment):
        assert is_within_calling_hours({"start": start, "end": end, "days": days}, "UTC") is expected


def test_is_within_calling_hours_window_evaluated_in_local_tz():
    mock_time = datetime(2025, 1, 15, 7, 0, 0, tzinfo=UTC)
    calling_hours = {"start": "09:00", "end": "18:00", "days": [1, 2, 3, 4, 5]}
    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        assert is_within_calling_hours(calling_hours, "Europe/Moscow") is True
        assert is_within_calling_hours(calling_hours, "UTC") is False


def test_is_within_calling_hours_weekday_gate_uses_local_day():
    mock_time = datetime(2025, 1, 17, 22, 0, 0, tzinfo=UTC)
    calling_hours = {"start": "00:00", "end": "23:59", "days": [1, 2, 3, 4, 5]}
    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        assert is_within_calling_hours(calling_hours, "Europe/Moscow") is False
        assert is_within_calling_hours(calling_hours, "UTC") is True
