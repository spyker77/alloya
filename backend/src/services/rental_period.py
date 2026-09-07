from datetime import datetime

from src.enums.billing import BillingIntervalEnum
from src.models.phone_number import PhoneNumber
from src.utils.billing_dates import next_billing_date


def start_rental_month(phone: PhoneNumber, at: datetime) -> datetime:
    phone.rental_anchor_day = at.day
    phone.last_charged_at = at
    return schedule_next_rental_charge(phone, at)


def schedule_next_rental_charge(phone: PhoneNumber, from_date: datetime) -> datetime:
    anchor_day = phone.rental_anchor_day or from_date.day
    due = next_billing_date(anchor_day, from_date, BillingIntervalEnum.MONTHLY)
    phone.next_charged_at = due
    return due
