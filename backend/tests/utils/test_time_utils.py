from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from src.utils.time_utils import is_within_calling_hours, parse_local_future_iso, utcnow, utcnow_iso


def test_parse_local_future_iso_accepts_aware_future():
    future = (utcnow() + timedelta(hours=1)).replace(microsecond=0)  # aware UTC
    assert parse_local_future_iso(future.isoformat(), "Europe/Moscow") == future  # aware input keeps its instant


def test_parse_local_future_iso_rejects_past():
    assert parse_local_future_iso((utcnow() - timedelta(hours=1)).isoformat(), "Europe/Moscow") is None


def test_parse_local_future_iso_rejects_invalid_and_empty():
    assert parse_local_future_iso("next Tuesday at 3pm", "Europe/Moscow") is None
    assert parse_local_future_iso("", "Europe/Moscow") is None
    assert parse_local_future_iso(None, "Europe/Moscow") is None


def test_parse_local_future_iso_naive_is_local_not_utc():
    assert parse_local_future_iso("2099-06-15T15:00:00", "Europe/Moscow") == datetime(2099, 6, 15, 12, 0, tzinfo=UTC)
    assert parse_local_future_iso("2099-06-15T15:00:00", "UTC") == datetime(2099, 6, 15, 15, 0, tzinfo=UTC)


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

    # Should be parseable as ISO format with timezone.
    parsed = datetime.fromisoformat(result)
    assert parsed.tzinfo is not None
    assert "+00:00" in result or "Z" in result


def test_utcnow_iso_is_close_to_now():
    before = datetime.now(UTC)
    result = utcnow_iso()
    after = datetime.now(UTC)

    parsed = datetime.fromisoformat(result)
    assert before <= parsed <= after


def test_is_within_calling_hours_within_hours():
    # Mock time to be Wednesday at 10:00 UTC.
    mock_time = datetime(2025, 1, 15, 10, 0, 0, tzinfo=UTC)  # Wednesday

    calling_hours = {
        "start": "09:00",
        "end": "18:00",
        "days": [1, 2, 3, 4, 5],  # Monday-Friday
    }

    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        result = is_within_calling_hours(calling_hours, "UTC")

    assert result is True


def test_is_within_calling_hours_outside_hours_too_early():
    # Mock time to be Wednesday at 08:00 UTC (before 09:00 start).
    mock_time = datetime(2025, 1, 15, 8, 0, 0, tzinfo=UTC)  # Wednesday

    calling_hours = {
        "start": "09:00",
        "end": "18:00",
        "days": [1, 2, 3, 4, 5],
    }

    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        result = is_within_calling_hours(calling_hours, "UTC")

    assert result is False


def test_is_within_calling_hours_outside_hours_too_late():
    # Mock time to be Wednesday at 19:00 UTC (after 18:00 end).
    mock_time = datetime(2025, 1, 15, 19, 0, 0, tzinfo=UTC)  # Wednesday

    calling_hours = {
        "start": "09:00",
        "end": "18:00",
        "days": [1, 2, 3, 4, 5],
    }

    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        result = is_within_calling_hours(calling_hours, "UTC")

    assert result is False


def test_is_within_calling_hours_wrong_day():
    # Mock time to be Saturday at 10:00 UTC (within hours but wrong day).
    mock_time = datetime(2025, 1, 18, 10, 0, 0, tzinfo=UTC)  # Saturday = day 6

    calling_hours = {
        "start": "09:00",
        "end": "18:00",
        "days": [1, 2, 3, 4, 5],  # Monday-Friday only
    }

    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        result = is_within_calling_hours(calling_hours, "UTC")

    assert result is False


def test_is_within_calling_hours_weekend_allowed():
    # Mock time to be Saturday at 10:00 UTC.
    mock_time = datetime(2025, 1, 18, 10, 0, 0, tzinfo=UTC)  # Saturday = day 6

    calling_hours = {
        "start": "09:00",
        "end": "18:00",
        "days": [6, 7],  # Saturday-Sunday only
    }

    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        result = is_within_calling_hours(calling_hours, "UTC")

    assert result is True


def test_is_within_calling_hours_at_exact_start():
    # Mock time to be exactly at start time.
    mock_time = datetime(2025, 1, 15, 9, 0, 0, tzinfo=UTC)  # Wednesday 09:00

    calling_hours = {
        "start": "09:00",
        "end": "18:00",
        "days": [1, 2, 3, 4, 5],
    }

    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        result = is_within_calling_hours(calling_hours, "UTC")

    assert result is True


def test_is_within_calling_hours_at_exact_end():
    # Mock time to be exactly at end time.
    mock_time = datetime(2025, 1, 15, 18, 0, 0, tzinfo=UTC)  # Wednesday 18:00

    calling_hours = {
        "start": "09:00",
        "end": "18:00",
        "days": [1, 2, 3, 4, 5],
    }

    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        result = is_within_calling_hours(calling_hours, "UTC")

    assert result is True


def test_is_within_calling_hours_all_days():
    # Allow all days of the week.
    mock_time = datetime(2025, 1, 19, 12, 0, 0, tzinfo=UTC)  # Sunday = day 7

    calling_hours = {
        "start": "00:00",
        "end": "23:59",
        "days": [1, 2, 3, 4, 5, 6, 7],
    }

    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        result = is_within_calling_hours(calling_hours, "UTC")

    assert result is True


def test_is_within_calling_hours_narrow_window():
    # Very narrow 1-hour window.
    mock_time = datetime(2025, 1, 15, 12, 30, 0, tzinfo=UTC)  # Wednesday 12:30

    calling_hours = {
        "start": "12:00",
        "end": "13:00",
        "days": [3],  # Wednesday only
    }

    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        result = is_within_calling_hours(calling_hours, "UTC")

    assert result is True


def test_is_within_calling_hours_just_outside_window():
    # Just outside the narrow window.
    mock_time = datetime(2025, 1, 15, 13, 1, 0, tzinfo=UTC)  # Wednesday 13:01

    calling_hours = {
        "start": "12:00",
        "end": "13:00",
        "days": [3],
    }

    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        result = is_within_calling_hours(calling_hours, "UTC")

    assert result is False


def test_is_within_calling_hours_window_evaluated_in_local_tz():
    mock_time = datetime(2025, 1, 15, 7, 0, 0, tzinfo=UTC)  # Wednesday
    calling_hours = {"start": "09:00", "end": "18:00", "days": [1, 2, 3, 4, 5]}
    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        assert is_within_calling_hours(calling_hours, "Europe/Moscow") is True
        assert is_within_calling_hours(calling_hours, "UTC") is False  # the old UTC-clock behaviour, now wrong


def test_is_within_calling_hours_weekday_gate_uses_local_day():
    mock_time = datetime(2025, 1, 17, 22, 0, 0, tzinfo=UTC)  # Friday 22:00 UTC
    calling_hours = {"start": "00:00", "end": "23:59", "days": [1, 2, 3, 4, 5]}
    with patch("src.utils.time_utils.utcnow", return_value=mock_time):
        assert is_within_calling_hours(calling_hours, "Europe/Moscow") is False  # Saturday locally
        assert is_within_calling_hours(calling_hours, "UTC") is True  # Friday on the UTC clock — the old bug
