from datetime import UTC, datetime


def utcnow() -> datetime:
    return datetime.now(UTC)


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


def is_within_calling_hours(calling_hours: dict) -> bool:
    # calling_hours validated upstream by CallingHours schema (start/end as HH:MM, days 1-7).
    now = utcnow()

    if now.isoweekday() not in calling_hours["days"]:
        return False

    start_hour, start_minute = map(int, calling_hours["start"].split(":"))
    end_hour, end_minute = map(int, calling_hours["end"].split(":"))

    start_time = now.replace(hour=start_hour, minute=start_minute, second=0, microsecond=0)
    end_time = now.replace(hour=end_hour, minute=end_minute, second=0, microsecond=0)

    return start_time <= now <= end_time
