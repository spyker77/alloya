from datetime import datetime
from urllib.parse import urlsplit

from src.enums.billing import (
    PaymentChannelEnum,
    PaymentRecoveryActionEnum,
    PaymentRecoveryStateEnum,
    PaymentStatusEnum,
)
from src.infrastructure.payments.base import CARD_PROVIDERS, WebhookEventType, wire_channel
from src.infrastructure.payments.factory import create_wire_provider
from src.models.billing import Payment
from src.schemas.billing import PaymentRecoveryResponse, PaymentResponse
from src.services.payment_lifetime import UNKNOWN_OUTCOME_KEY, pending_payment_expires_at

PAYMENT_PROGRESS_KEY = "payment_progress"


def secure_payment_url(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.hostname and not url.username and not url.password:
            return value
    except ValueError:
        pass
    return None


def payment_recovery(payment: Payment, now: datetime) -> PaymentRecoveryResponse:
    data = payment.provider_data or {}
    card = payment.payment_provider in CARD_PROVIDERS
    pending = payment.status == PaymentStatusEnum.PENDING
    can_check = pending and not payment.reconciliation_required
    if not card:
        can_check = bool(
            can_check
            and payment.provider_transaction_id
            and create_wire_provider(payment.payment_provider).polls_channel(wire_channel(data))
        )
    action = None
    action_url = None
    if payment.reconciliation_required:
        state = PaymentRecoveryStateEnum.AWAITING_CONFIRMATION
    elif payment.status == PaymentStatusEnum.SUCCEEDED:
        state = PaymentRecoveryStateEnum.PAID
    elif payment.status == PaymentStatusEnum.FAILED:
        state = PaymentRecoveryStateEnum.DECLINED if data.get("declined") is True else PaymentRecoveryStateEnum.FAILED
    elif data.get(PAYMENT_PROGRESS_KEY) == WebhookEventType.PAYMENT_AUTHENTICATION_REQUIRED:
        state = PaymentRecoveryStateEnum.AUTHENTICATION_REQUIRED
    elif data.get(UNKNOWN_OUTCOME_KEY) is not None:
        state = PaymentRecoveryStateEnum.AWAITING_CONFIRMATION
    else:
        expires_at = pending_payment_expires_at(payment)
        if expires_at is not None and now <= expires_at:
            if card:
                action_url = secure_payment_url(data.get("redirect_url"))
                action = PaymentRecoveryActionEnum.OPEN_PAYMENT
            elif wire_channel(data) == PaymentChannelEnum.SBP_B2B:
                action_url = secure_payment_url(data.get("deeplink"))
                action = PaymentRecoveryActionEnum.OPEN_PAYMENT
            else:
                action_url = secure_payment_url(data.get("pdf_url")) or secure_payment_url(
                    data.get("incoming_invoice_url")
                )
                action = PaymentRecoveryActionEnum.OPEN_INVOICE
        state = PaymentRecoveryStateEnum.AWAITING_PAYMENT if action_url else PaymentRecoveryStateEnum.PROCESSING
    return PaymentRecoveryResponse(
        state=state,
        can_check_status=can_check,
        action=action if action_url else None,
        action_url=action_url,
    )


def payment_response(payment: Payment, now: datetime) -> PaymentResponse:
    return PaymentResponse.model_validate(payment).model_copy(update={"recovery": payment_recovery(payment, now)})
