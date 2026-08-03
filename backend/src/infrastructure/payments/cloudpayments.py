import hashlib
import hmac
import logging
from base64 import b64encode
from enum import StrEnum
from typing import Any

import httpx2
import orjson

from src.config import CONFIG
from src.infrastructure.payments.base import (
    CheckoutResult,
    WebhookEvent,
    WebhookEventType,
    parse_int_or_none,
    retry_transient,
)

logger = logging.getLogger(__name__)

BASE_URL = "https://api.cloudpayments.ru"
HTTP_TIMEOUT = 15.0


class _CloudPaymentsStatus(StrEnum):
    COMPLETED = "Completed"
    DECLINED = "Declined"
    AUTHORIZED = "Authorized"


class CloudPaymentsProvider:
    def __init__(self, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    def _auth(self) -> tuple[str, str]:
        return (CONFIG.CLOUDPAYMENTS_PUBLIC_ID, CONFIG.CLOUDPAYMENTS_API_SECRET)

    @retry_transient
    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT, transport=self._transport) as client:
            resp = await client.post(f"{BASE_URL}{path}", json=payload, auth=self._auth())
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
            logger.warning(f"CloudPayments checkout failed: {error_msg}")
            return CheckoutResult(success=False, error=error_msg)

        except httpx2.HTTPError as e:
            logger.exception("CloudPayments API error during checkout")
            return CheckoutResult(success=False, error=str(e))

    async def create_subscription_checkout(
        self,
        amount: int,
        currency: str,
        order_id: str,
        description: str,
        customer_email: str,
        account_id: str,
        interval: str,
        success_url: str,
        fail_url: str,
        metadata: dict | None = None,
    ) -> CheckoutResult:
        try:
            payload: dict[str, Any] = {
                "Amount": amount / 100,
                "Currency": currency,
                "Description": description,
                "Email": customer_email,
                "InvoiceId": order_id,
                "AccountId": account_id,
                "SubscriptionBehavior": interval,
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
            logger.warning(f"CloudPayments subscription checkout failed: {error_msg}")
            return CheckoutResult(success=False, error=error_msg)
        except httpx2.HTTPError as e:
            logger.exception("CloudPayments API error during subscription checkout")
            return CheckoutResult(success=False, error=str(e))

    async def find_subscription_id(self, account_id: str) -> str | None:
        try:
            result = await self._post("/subscriptions/find", {"accountId": account_id})
        except httpx2.HTTPError as e:
            logger.warning(f"CloudPayments /subscriptions/find failed for account_id={account_id}: {e}")
            return None
        if not result.get("Success"):
            return None
        model = result.get("Model")
        if isinstance(model, list) and model:
            return model[0].get("Id")
        if isinstance(model, dict):
            return model.get("Id")
        return None

    async def cancel_subscription(self, subscription_id: str) -> bool:
        try:
            result = await self._post("/subscriptions/cancel", {"Id": subscription_id})
        except httpx2.HTTPError as e:
            logger.warning(f"CloudPayments /subscriptions/cancel failed for id={subscription_id}: {e}")
            return False
        return bool(result.get("Success"))

    async def get_status(self, transaction_id: str) -> WebhookEvent | None:
        try:
            result = await self._post("/payments/find", {"InvoiceId": transaction_id})
        except httpx2.HTTPError as e:
            logger.warning(f"CloudPayments /payments/find failed for transaction_id={transaction_id}: {e}")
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

    async def verify_webhook(self, body: bytes, headers: dict[str, str]) -> WebhookEvent | None:
        # CloudPayments signs the raw POST body with HMAC-SHA256 using
        # api_secret and sends Base64(digest) in the Content-HMAC header.
        expected_hmac = headers.get("Content-HMAC") or headers.get("content-hmac")
        if not expected_hmac:
            logger.warning("CloudPayments webhook missing Content-HMAC header")
            return None

        computed = b64encode(hmac.new(CONFIG.CLOUDPAYMENTS_API_SECRET.encode(), body, hashlib.sha256).digest()).decode()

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
        refund_original = data.get("PaymentTransactionId")
        if refund_original:
            return WebhookEvent(
                event_type=WebhookEventType.REFUND,
                provider_transaction_id=str(refund_original),
                amount=round(float(data.get("Amount", 0)) * 100),
                currency=data.get("Currency", ""),
                metadata={"refund_id": str(data.get("TransactionId", ""))},
            )
        status = data.get("Status", "")
        event_type: WebhookEventType | str
        if status == _CloudPaymentsStatus.COMPLETED:
            event_type = WebhookEventType.PAYMENT_SUCCEEDED
        elif status == _CloudPaymentsStatus.DECLINED:
            event_type = WebhookEventType.PAYMENT_FAILED
        elif status == _CloudPaymentsStatus.AUTHORIZED:
            event_type = WebhookEventType.PAYMENT_AUTHORIZED
        else:
            logger.warning(f"CloudPayments webhook: unrecognized Status={status!r}")
            event_type = f"payment.{status.lower()}" if status else "payment.unknown"

        raw_amount = data.get("Amount", 0)
        amount = round(float(raw_amount) * 100)

        metadata: dict = {}
        json_data = data.get("JsonData")
        if json_data and isinstance(json_data, str):
            try:
                metadata = orjson.loads(json_data)
            except orjson.JSONDecodeError:
                logger.warning(f"CloudPayments webhook: failed to parse JsonData: {json_data[:200]}")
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
