from datetime import datetime

from src.enums.billing import BillingIntervalEnum
from src.models.phone_number import PhoneNumber
from src.utils.billing_dates import next_billing_date


def schedule_next_rental_charge(phone: PhoneNumber, from_date: datetime) -> datetime:
    anchor_day = (phone.created_at or from_date).day
    due = next_billing_date(anchor_day, from_date, BillingIntervalEnum.MONTHLY)
    phone.next_charged_at = due
    return due
