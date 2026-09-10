from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_

from src.enums.billing import PaymentChannelEnum
from src.infrastructure.payments.base import CARD_PROVIDERS, WIRE_PROVIDERS, wire_channel
from src.models.billing import Payment

CARD_MAX_AGE = timedelta(hours=24)
WIRE_MAX_AGE = timedelta(days=21)
SBP_QR_MAX_AGE = timedelta(days=2)
UNKNOWN_OUTCOME_KEY = "unknown_outcome"


def pending_payment_expires_at(payment: Payment) -> datetime | None:
    if (payment.provider_data or {}).get(UNKNOWN_OUTCOME_KEY) is not None:
        return None
    if payment.payment_provider in CARD_PROVIDERS:
        return payment.created_at + CARD_MAX_AGE
    if wire_channel(payment.provider_data) == PaymentChannelEnum.SBP_B2B:
        return payment.created_at + SBP_QR_MAX_AGE
    return payment.created_at + WIRE_MAX_AGE


def pending_can_still_settle(now: datetime):
    channel = func.coalesce(Payment.provider_data["channel"].astext, PaymentChannelEnum.INVOICE.value)
    return or_(
        Payment.provider_data[UNKNOWN_OUTCOME_KEY].astext.is_not(None),
        and_(Payment.payment_provider.in_(CARD_PROVIDERS), Payment.created_at >= now - CARD_MAX_AGE),
        and_(
            Payment.payment_provider.in_(WIRE_PROVIDERS),
            channel == PaymentChannelEnum.SBP_B2B.value,
            Payment.created_at >= now - SBP_QR_MAX_AGE,
        ),
        and_(
            Payment.payment_provider.in_(WIRE_PROVIDERS),
            channel != PaymentChannelEnum.SBP_B2B.value,
            Payment.created_at >= now - WIRE_MAX_AGE,
        ),
    )
