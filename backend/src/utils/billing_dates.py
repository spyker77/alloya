from calendar import monthrange
from datetime import datetime

from src.enums.billing import BillingIntervalEnum


def add_months(anchor_day: int, from_date: datetime, months: int) -> datetime:
    total = from_date.year * 12 + from_date.month - 1 + months
    year, month = divmod(total, 12)
    month += 1
    day = min(anchor_day, monthrange(year, month)[1])
    return from_date.replace(year=year, month=month, day=day)


def next_billing_date(
    anchor_day: int,
    from_date: datetime,
    interval: BillingIntervalEnum = BillingIntervalEnum.MONTHLY,
) -> datetime:
    return add_months(anchor_day, from_date, 12 if interval == BillingIntervalEnum.YEARLY else 1)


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
