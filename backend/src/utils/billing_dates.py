from calendar import monthrange
from datetime import datetime

from src.enums.billing import BillingIntervalEnum


def next_billing_date(
    anchor_day: int,
    from_date: datetime,
    interval: BillingIntervalEnum = BillingIntervalEnum.MONTHLY,
) -> datetime:
    # Clamps to last day of target month (e.g. anchor 31 in Feb → 28/29).
    if interval == BillingIntervalEnum.YEARLY:
        year = from_date.year + 1
        month = from_date.month
    else:
        year = from_date.year
        month = from_date.month + 1
        if month > 12:
            month = 1
            year += 1

    max_day = monthrange(year, month)[1]
    day = min(anchor_day, max_day)
    return from_date.replace(year=year, month=month, day=day)


def prorate_amount(
    full_amount: int,
    period_start: datetime,
    period_end: datetime,
    as_of: datetime,
) -> int:
    # Floored to avoid over-charging. Before period → full amount; after → 0.
    total_seconds = (period_end - period_start).total_seconds()
    if total_seconds <= 0:
        return 0

    remaining_seconds = (period_end - as_of).total_seconds()
    if remaining_seconds <= 0:
        return 0
    if remaining_seconds >= total_seconds:
        return full_amount

    return int(full_amount * remaining_seconds / total_seconds)


def generate_order_ref(now: datetime) -> str:
    # Unix milliseconds as a string, sliced to the last 13 digits. Fits T-Bank
    # invoice_number (^\d{1,15}$) and Tochka invoice_number (13-digit regex).
    return str(int(now.timestamp() * 1000))[-13:]
