import hashlib
import hmac
import logging
from base64 import b64encode
from enum import StrEnum
from typing import Any

import httpx
import orjson

from src.config import CONFIG
from src.enums.billing import PaymentProviderEnum
from src.infrastructure.payments import (
    ChargeResult,
    CheckoutResult,
    RefundResult,
    WebhookEvent,
    WebhookEventType,
    parse_int_or_none,
    retry_transient,
)

logger = logging.getLogger(__name__)
_BASE_URL = "https://api.cloudpayments.ru"
_HTTP_TIMEOUT = 15.0


class _CloudPaymentsStatus(StrEnum):
    COMPLETED = "Completed"
    DECLINED = "Declined"
    AUTHORIZED = "Authorized"


class CloudPaymentsProvider:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    @property
    def provider_name(self) -> PaymentProviderEnum:
        return PaymentProviderEnum.CLOUDPAYMENTS

    def _auth(self) -> tuple[str, str]:
        return (CONFIG.CLOUDPAYMENTS_PUBLIC_ID, CONFIG.CLOUDPAYMENTS_API_SECRET)

    @retry_transient
    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT, transport=self._transport) as client:
            resp = await client.post(
                f"{_BASE_URL}{path}",
                json=payload,
                auth=self._auth(),
            )
            resp.raise_for_status()
            return resp.json()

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
    ) -> CheckoutResult:
        try:
            # CloudPayments expects amount as a float (e.g. 100.00 for 100 RUB).
            decimal_amount = amount / 100

            payload: dict[str, Any] = {
                "Amount": decimal_amount,
                "Currency": currency,
                "Description": description,
                "Email": customer_email,
                "InvoiceId": order_id,
                "SuccessRedirectUrl": success_url,
                "FailRedirectUrl": fail_url,
            }
            if metadata:
                payload["JsonData"] = orjson.dumps(metadata).decode()

            result = await self._post("/orders/create", payload)

            if result.get("Success"):
                model = result.get("Model", {})
                return CheckoutResult(
                    success=True,
                    checkout_token=model.get("Id"),
                    redirect_url=model.get("Url"),
                    provider_payment_id=model.get("Id"),
                )

            error_msg = result.get("Message") or "Unknown error"
            logger.warning("CloudPayments checkout failed: %s", error_msg)
            return CheckoutResult(success=False, error=error_msg)

        except httpx.HTTPError as e:
            logger.exception("CloudPayments API error during checkout")
            return CheckoutResult(success=False, error=str(e))

    async def charge_token(
        self,
        token: str,
        amount: int,
        currency: str,
        order_id: str,
        description: str,
        customer_email: str,
    ) -> ChargeResult:
        try:
            decimal_amount = amount / 100

            payload: dict[str, Any] = {
                "Amount": decimal_amount,
                "Currency": currency,
                "AccountId": customer_email,
                "Token": token,
                "InvoiceId": order_id,
                "Description": description,
                "Email": customer_email,
            }

            result = await self._post("/payments/tokens/charge", payload)

            if result.get("Success"):
                model = result.get("Model", {})
                return ChargeResult(
                    success=True,
                    provider_transaction_id=str(model.get("TransactionId", "")),
                )

            error_msg = result.get("Message") or "Charge failed"
            logger.warning("CloudPayments token charge failed: %s", error_msg)
            return ChargeResult(success=False, error=error_msg)

        except httpx.HTTPError as e:
            logger.exception("CloudPayments API error during token charge")
            return ChargeResult(success=False, error=str(e))

    async def refund(
        self,
        provider_transaction_id: str,
        amount: int,
    ) -> RefundResult:
        try:
            decimal_amount = amount / 100

            result = await self._post(
                "/payments/refund",
                {"TransactionId": int(provider_transaction_id), "Amount": decimal_amount},
            )

            if result.get("Success"):
                return RefundResult(success=True)

            error_msg = result.get("Message") or "Refund failed"
            logger.warning("CloudPayments refund failed: %s", error_msg)
            return RefundResult(success=False, error=error_msg)

        except httpx.HTTPError as e:
            logger.exception("CloudPayments API error during refund")
            return RefundResult(success=False, error=str(e))

    async def get_payment_status(self, order_id: str) -> WebhookEvent | None:
        # Reconciler fallback for dropped webhooks — /payments/find with
        # our order_id (sent as InvoiceId on checkout) returns the latest
        # transaction in the same shape as a regular Pay/Fail notification.
        try:
            result = await self._post("/payments/find", {"InvoiceId": order_id})
        except httpx.HTTPError as e:
            logger.warning("CloudPayments /payments/find failed for order_id=%s: %s", order_id, e)
            return None

        # CloudPayments returns Success=false with Model=null when no
        # transaction matches — that's a pending order, not an error.
        if not result.get("Success"):
            return None

        model = result.get("Model")
        if not model or not isinstance(model, dict):
            return None

        status = model.get("Status")
        # Skip non-terminal states (e.g. AUTHORIZED 3-DS holds still in flight).
        if status not in (_CloudPaymentsStatus.COMPLETED, _CloudPaymentsStatus.DECLINED):
            return None

        return self._parse_webhook_data(model)

    def verify_webhook(
        self,
        body: bytes,
        headers: dict[str, str],
    ) -> WebhookEvent | None:
        # CloudPayments signs the raw POST body with HMAC-SHA256 using
        # api_secret and sends Base64(digest) in the Content-HMAC header.
        expected_hmac = headers.get("Content-HMAC") or headers.get("content-hmac")
        if not expected_hmac:
            logger.warning("CloudPayments webhook missing Content-HMAC header")
            return None

        computed = b64encode(
            hmac.new(
                CONFIG.CLOUDPAYMENTS_API_SECRET.encode(),
                body,
                hashlib.sha256,
            ).digest()
        ).decode()

        if not hmac.compare_digest(computed, expected_hmac):
            logger.warning("CloudPayments webhook HMAC mismatch")
            return None

        try:
            data = orjson.loads(body)
        except orjson.JSONDecodeError:
            logger.warning("CloudPayments webhook: invalid JSON body")
            return None

        return self._parse_webhook_data(data)

    @staticmethod
    def _parse_webhook_data(data: dict[str, Any]) -> WebhookEvent:
        status = data.get("Status", "")
        event_type: WebhookEventType | str
        if status == _CloudPaymentsStatus.COMPLETED:
            event_type = WebhookEventType.PAYMENT_SUCCEEDED
        elif status == _CloudPaymentsStatus.DECLINED:
            event_type = WebhookEventType.PAYMENT_FAILED
        elif status == _CloudPaymentsStatus.AUTHORIZED:
            event_type = WebhookEventType.PAYMENT_AUTHORIZED
        else:
            logger.warning("CloudPayments webhook: unrecognized Status=%r", status)
            event_type = f"payment.{status.lower()}" if status else "payment.unknown"

        # Amount comes as float from CloudPayments; convert to minimal units.
        raw_amount = data.get("Amount", 0)
        amount = round(float(raw_amount) * 100)

        metadata: dict = {}
        json_data = data.get("JsonData")
        if json_data and isinstance(json_data, str):
            try:
                metadata = orjson.loads(json_data)
            except orjson.JSONDecodeError:
                logger.warning("CloudPayments webhook: failed to parse JsonData: %s", json_data[:200])
        elif isinstance(json_data, dict):
            metadata = json_data

        return WebhookEvent(
            event_type=event_type,
            provider_transaction_id=str(data.get("TransactionId", "")),
            amount=amount,
            currency=data.get("Currency", ""),
            metadata=metadata,
            card_last_four=data.get("CardLastFour"),
            card_brand=data.get("CardType"),
            card_expiry_month=parse_int_or_none(data.get("CardExpMonth")),
            card_expiry_year=parse_int_or_none(data.get("CardExpYear")),
            token=data.get("Token"),
        )
