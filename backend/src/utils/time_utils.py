from datetime import UTC, date, datetime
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


def from_iso(value: str) -> datetime:
    # Parse ISO 8601 → aware datetime; naive inputs are interpreted as UTC.
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def is_within_calling_hours(calling_hours: dict) -> bool:
    now = utcnow()

    if now.isoweekday() not in calling_hours["days"]:
        return False

    # Stored as "HH:MM:SS" (pydantic time → JSON); take hour+minute and tolerate the optional seconds part.
    start_hour, start_minute = map(int, calling_hours["start"].split(":")[:2])
    end_hour, end_minute = map(int, calling_hours["end"].split(":")[:2])

    start_time = now.replace(hour=start_hour, minute=start_minute, second=0, microsecond=0)
    end_time = now.replace(hour=end_hour, minute=end_minute, second=0, microsecond=0)

    return start_time <= now <= end_time
