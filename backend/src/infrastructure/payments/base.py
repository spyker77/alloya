import logging
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

import httpx2
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.config import CONFIG
from src.enums.billing import PaymentChannelEnum, PaymentProviderEnum

logger = logging.getLogger(__name__)


def parse_int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError, TypeError:
        return None


class WebhookEventType(StrEnum):
    PAYMENT_SUCCEEDED = "payment.succeeded"
    PAYMENT_FAILED = "payment.failed"
    PAYMENT_AUTHORIZED = "payment.authorized"
    PAYMENT_AUTHENTICATION_REQUIRED = "payment.authentication_required"
    PAYMENT_UNRESOLVED = "payment.unresolved"
    REFUND = "payment.refund"


PAYMENT_WEBHOOK_PATHS: dict[PaymentProviderEnum, str] = {
    PaymentProviderEnum.CLOUDPAYMENTS: "/cloudpayments",
    PaymentProviderEnum.BEPAID: "/bepaid",
    PaymentProviderEnum.TBANK_BUSINESS: "/tbank",
    PaymentProviderEnum.TOCHKA_BUSINESS: "/tochka",
}


def payment_webhook_url(provider: PaymentProviderEnum) -> str:
    return f"https://{CONFIG.DOMAIN}/api/webhook/payment{PAYMENT_WEBHOOK_PATHS[provider]}"


retry_transient = retry(
    retry=retry_if_exception_type((httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout)),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=0.5, min=0.5, max=4),
    reraise=True,
)


@dataclass(frozen=True)
class CheckoutResult:
    success: bool
    checkout_token: str | None = None
    redirect_url: str | None = None
    provider_payment_id: str | None = None
    error: str | None = None


class ChargeOutcome(StrEnum):
    APPROVED = "approved"
    DECLINED = "declined"
    UNKNOWN = "unknown"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True)
class ChargeResult:
    outcome: ChargeOutcome
    provider_transaction_id: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class WebhookEvent:
    event_type: str
    provider_transaction_id: str
    amount: int
    currency: str
    metadata: dict[str, Any] = field(default_factory=dict)
    card_last_four: str | None = None
    card_brand: str | None = None
    card_expiry_month: int | None = None
    card_expiry_year: int | None = None
    token: str | None = None


@dataclass(frozen=True)
class InvoiceResult:
    success: bool
    invoice_id: str | None = None
    invoice_number: str | None = None
    pdf_url: str | None = None
    incoming_invoice_url: str | None = None
    metadata: dict[str, Any] | None = None
    error: str | None = None


@dataclass(frozen=True)
class SbpQrResult:
    success: bool
    qr_id: str | None = None
    deeplink: str | None = None
    error: str | None = None


WIRE_PROVIDERS: tuple[PaymentProviderEnum, ...] = (
    PaymentProviderEnum.TBANK_BUSINESS,
    PaymentProviderEnum.TOCHKA_BUSINESS,
)

CARD_PROVIDERS: tuple[PaymentProviderEnum, ...] = (
    PaymentProviderEnum.CLOUDPAYMENTS,
    PaymentProviderEnum.BEPAID,
)

SAVED_CARD_CHARGE_PROVIDERS = (PaymentProviderEnum.CLOUDPAYMENTS,)


def wire_provider_configured(provider: PaymentProviderEnum) -> bool:
    match provider:
        case PaymentProviderEnum.TBANK_BUSINESS:
            return all(
                (
                    CONFIG.TBANK_BUSINESS_API_TOKEN,
                    CONFIG.TBANK_BUSINESS_ACCOUNT_NUMBER,
                    CONFIG.TBANK_BUSINESS_WEBHOOK_USER,
                    CONFIG.TBANK_BUSINESS_WEBHOOK_PASSWORD,
                )
            )
        case PaymentProviderEnum.TOCHKA_BUSINESS:
            return all(
                (
                    CONFIG.TOCHKA_BUSINESS_API_TOKEN,
                    CONFIG.TOCHKA_BUSINESS_CUSTOMER_CODE,
                    CONFIG.TOCHKA_BUSINESS_ACCOUNT_NUMBER,
                    CONFIG.TOCHKA_BUSINESS_BIC,
                )
            )
        case _:
            return False


class CardProvider(Protocol):
    async def create_checkout(
        self,
        amount: int,
        currency: str,
        order_id: str,
        description: str,
        customer_email: str,
        success_url: str,
        fail_url: str,
        notification_url: str,
        account_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> CheckoutResult: ...

    async def charge_saved(
        self,
        token: str,
        amount: int,
        currency: str,
        order_id: str,
        account_id: str,
        description: str,
        payer_phone: str | None,
    ) -> ChargeResult: ...

    async def get_status(self, transaction_id: str) -> WebhookEvent | None: ...

    async def verify_webhook(self, body: bytes, headers: dict[str, str]) -> WebhookEvent | None: ...


class WireProvider(Protocol):
    async def create_invoice(
        self,
        invoice_number: str,
        amount: int,
        currency: str,
        description: str,
        payer_name: str,
        payer_tax_id: str,
        payer_kpp: str | None,
        contact_email: str,
        contact_phone: str | None,
        due_date_days: int = 14,
    ) -> InvoiceResult: ...

    async def create_sbp_qr_link(
        self,
        amount: int,
        purpose: str,
        ttl_days: int = 1,
        vat: str | None = None,
    ) -> SbpQrResult: ...

    async def get_invoice_status(self, document_id: str) -> WebhookEvent | None: ...

    async def get_sbp_status(self, qrc_id: str) -> WebhookEvent | None: ...

    def polls_channel(self, channel: PaymentChannelEnum) -> bool: ...

    async def verify_webhook(self, body: bytes, headers: dict[str, str]) -> WebhookEvent | None: ...


PaymentProvider = CardProvider | WireProvider


def wire_channel(provider_data: dict[str, Any] | None) -> PaymentChannelEnum:
    channel = (provider_data or {}).get("channel")
    return PaymentChannelEnum(channel) if channel else PaymentChannelEnum.INVOICE


async def poll_wire_payment(
    provider: WireProvider,
    provider_transaction_id: str,
    provider_data: dict[str, Any] | None,
) -> WebhookEvent | None:
    data = provider_data or {}
    if wire_channel(data) is PaymentChannelEnum.SBP_B2B:
        return await provider.get_sbp_status(str(data.get("qr_id") or provider_transaction_id))
    return await provider.get_invoice_status(str(data.get("document_id") or provider_transaction_id))


def status_to_event(
    status: str,
    provider_transaction_id: str,
    channel: PaymentChannelEnum,
    id_key: str,
    event_map: dict[str, WebhookEventType],
) -> WebhookEvent:
    event_type: WebhookEventType | str = event_map.get(
        status,
        f"payment.{status.lower()}" if status else "payment.unknown",
    )
    return WebhookEvent(
        event_type=event_type,
        provider_transaction_id=provider_transaction_id,
        amount=0,
        currency="RUB",
        metadata={id_key: provider_transaction_id, "status": status, "channel": channel},
    )
