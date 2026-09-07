from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_

from src.enums.billing import PaymentChannelEnum
from src.infrastructure.payments.base import CARD_PROVIDERS, WIRE_PROVIDERS
from src.models.billing import Payment

CARD_MAX_AGE = timedelta(hours=24)
WIRE_MAX_AGE = timedelta(days=21)
SBP_QR_MAX_AGE = timedelta(days=2)
UNKNOWN_OUTCOME_KEY = "unknown_outcome"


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
