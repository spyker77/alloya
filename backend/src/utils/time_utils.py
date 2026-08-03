from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from src.config import CONFIG


def utcnow() -> datetime:
    return datetime.now(UTC)


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


def current_business_time() -> datetime:
    return utcnow().astimezone(ZoneInfo(CONFIG.TIMEZONE))


def iso_date(d: date) -> str:
    return d.isoformat()


def local_day_start(day: date, tz: str) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=ZoneInfo(tz)).astimezone(UTC)


def local_day_end(day: date, tz: str) -> datetime:
    if day >= date.max:
        return datetime(date.max.year, date.max.month, date.max.day, 23, 59, 59, 999999, tzinfo=UTC)
    return local_day_start(day + timedelta(days=1), tz)


def from_iso(value: str) -> datetime:
    # Parse ISO 8601 → aware datetime; naive inputs are interpreted as UTC.
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def parse_local_future_iso(value: str | None, tz: str) -> datetime | None:
    # A human-named time (spoken by a caller / picked in the UI) where a NAIVE ISO means LOCAL `tz`, not UTC.
    # Localize naive→tz, normalize→UTC, and return only if strictly in the future. Use ONLY at human-time ingest
    # edges; from_iso keeps its naive→UTC default for genuine machine-UTC ISO. `tz` is explicit so a future
    # per-workspace/per-caller timezone is a parameter change, not a rewrite.
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(tz))
    parsed = parsed.astimezone(UTC)
    return parsed if parsed > utcnow() else None


def is_within_calling_hours(calling_hours: dict, tz: str) -> bool:
    # Business hours are LOCAL — evaluate the window (and the weekday gate) on the caller's local clock, not UTC.
    # `tz` is explicit so a future per-campaign/per-workspace timezone is a parameter change, not a rewrite.
    now = utcnow().astimezone(ZoneInfo(tz))

    if now.isoweekday() not in calling_hours["days"]:
        return False

    # Stored as "HH:MM:SS" (pydantic time → JSON); take hour+minute and tolerate the optional seconds part.
    start_hour, start_minute = map(int, calling_hours["start"].split(":")[:2])
    end_hour, end_minute = map(int, calling_hours["end"].split(":")[:2])

    start_time = now.replace(hour=start_hour, minute=start_minute, second=0, microsecond=0)
    end_time = now.replace(hour=end_hour, minute=end_minute, second=0, microsecond=0)

    return start_time <= now <= end_time
