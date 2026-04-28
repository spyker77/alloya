import logging
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.enums.billing import PaymentProviderEnum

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
    REFUND_SUCCEEDED = "refund.succeeded"


#: Retries transport-level httpx errors only (not HTTP 4xx/5xx).
retry_transient = retry(
    retry=retry_if_exception_type(httpx.RequestError),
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


@dataclass(frozen=True)
class ChargeResult:
    success: bool
    provider_transaction_id: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class RefundResult:
    success: bool
    error: str | None = None


@dataclass(frozen=True)
class WebhookEvent:
    event_type: str
    provider_transaction_id: str
    amount: int  # minor currency units (kopecks for RUB, etc.)
    currency: str
    metadata: dict = field(default_factory=dict)
    card_last_four: str | None = None
    card_brand: str | None = None
    card_expiry_month: int | None = None
    card_expiry_year: int | None = None
    token: str | None = None


class PaymentProvider(Protocol):
    """Common interface implemented by CloudPayments and bePaid.
    ``get_payment_status`` returns ``None`` for non-terminal/unknown orders
    so the reconciler can retry; ``verify_webhook`` returns ``None`` on
    signature-verification failure.
    """

    @property
    def provider_name(self) -> PaymentProviderEnum: ...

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
        metadata: dict | None = None,
    ) -> CheckoutResult: ...

    async def charge_token(
        self,
        token: str,
        amount: int,
        currency: str,
        order_id: str,
        description: str,
        customer_email: str,
    ) -> ChargeResult: ...

    async def refund(
        self,
        provider_transaction_id: str,
        amount: int,
    ) -> RefundResult: ...

    async def get_payment_status(self, order_id: str) -> WebhookEvent | None: ...

    def verify_webhook(
        self,
        body: bytes,
        headers: dict[str, str],
    ) -> WebhookEvent | None: ...


def create_payment_provider(provider: PaymentProviderEnum) -> PaymentProvider:
    match provider:
        case PaymentProviderEnum.CLOUDPAYMENTS:
            from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider

            return CloudPaymentsProvider()
        case PaymentProviderEnum.BEPAID:
            from src.infrastructure.payments.bepaid import BePaidProvider

            return BePaidProvider()
        case PaymentProviderEnum.BANK_TRANSFER:
            raise ValueError(f"Bank transfer is a manual flow with no provider integration: {provider}")
