import base64
import hmac
import logging
from enum import StrEnum
from typing import Any

import httpx
import orjson

from src.config import CONFIG
from src.enums.billing import PaymentProviderEnum
from src.enums.common import EnvironmentEnum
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
_CHECKOUT_URL = "https://checkout.bepaid.by/ctp/api/checkouts"
_GATEWAY_URL = "https://gateway.bepaid.by"
_HTTP_TIMEOUT = 15.0
_API_VERSION = "2"


class _BePaidTxStatus(StrEnum):
    SUCCESSFUL = "successful"
    FAILED = "failed"


class _BePaidTxType(StrEnum):
    PAYMENT = "payment"
    REFUND = "refund"


class BePaidProvider:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    @property
    def provider_name(self) -> PaymentProviderEnum:
        return PaymentProviderEnum.BEPAID

    def _auth(self) -> tuple[str, str]:
        return (CONFIG.BEPAID_SHOP_ID, CONFIG.BEPAID_SECRET_KEY)

    @retry_transient
    async def _checkout_post(self, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT, transport=self._transport) as client:
            resp = await client.post(
                _CHECKOUT_URL,
                json=payload,
                auth=self._auth(),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "X-API-Version": _API_VERSION,
                },
            )
            resp.raise_for_status()
            return resp.json()

    @retry_transient
    async def _gateway_get(self, path: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT, transport=self._transport) as client:
            resp = await client.get(
                f"{_GATEWAY_URL}{path}",
                auth=self._auth(),
                headers={
                    "Accept": "application/json",
                    "X-API-Version": "3",
                },
            )
            resp.raise_for_status()
            return resp.json()

    @retry_transient
    async def _gateway_post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT, transport=self._transport) as client:
            resp = await client.post(
                f"{_GATEWAY_URL}{path}",
                json=payload,
                auth=self._auth(),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "X-API-Version": "3",
                },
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
            payload: dict[str, Any] = {
                "checkout": {
                    "test": CONFIG.ENVIRONMENT != EnvironmentEnum.PROD,
                    "transaction_type": _BePaidTxType.PAYMENT,
                    "attempts": 3,
                    "settings": {
                        "success_url": success_url,
                        "decline_url": fail_url,
                        "fail_url": fail_url,
                        "cancel_url": fail_url,
                        "notification_url": notification_url,
                        "language": "ru",
                        "save_card_toggle": {"display": True, "customer_contract": True},
                    },
                    "order": {
                        "amount": amount,
                        "currency": currency,
                        "description": description,
                        "tracking_id": order_id,
                    },
                    "customer": {
                        "email": customer_email,
                    },
                },
            }
            if metadata:
                payload["checkout"]["order"]["additional_data"] = {
                    "receipt": [f"{k}:{v}" for k, v in metadata.items()],
                }

            result = await self._checkout_post(payload)
            checkout = result.get("checkout", {})
            token = checkout.get("token")
            redirect_url = checkout.get("redirect_url")

            if token:
                return CheckoutResult(
                    success=True,
                    checkout_token=token,
                    redirect_url=redirect_url,
                    provider_payment_id=token,
                )

            error_msg = checkout.get("message") or "Checkout creation failed"
            logger.warning("bePaid checkout failed: %s", error_msg)
            return CheckoutResult(success=False, error=error_msg)

        except httpx.HTTPError as e:
            logger.exception("bePaid API error during checkout")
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
            payload: dict[str, Any] = {
                "request": {
                    "amount": amount,
                    "currency": currency,
                    "description": description,
                    "tracking_id": order_id,
                    "credit_card": {"token": token},
                    "customer": {"email": customer_email},
                },
            }

            result = await self._gateway_post("/transactions/charges", payload)
            transaction = result.get("transaction", {})
            status = transaction.get("status")

            if status == _BePaidTxStatus.SUCCESSFUL:
                return ChargeResult(
                    success=True,
                    provider_transaction_id=transaction.get("uid", ""),
                )

            error_msg = transaction.get("message") or f"Charge failed with status: {status}"
            logger.warning("bePaid token charge failed: %s", error_msg)
            return ChargeResult(success=False, error=error_msg)

        except httpx.HTTPError as e:
            logger.exception("bePaid API error during token charge")
            return ChargeResult(success=False, error=str(e))

    async def refund(
        self,
        provider_transaction_id: str,
        amount: int,
    ) -> RefundResult:
        try:
            payload: dict[str, Any] = {
                "request": {
                    "parent_uid": provider_transaction_id,
                    "amount": amount,
                    "reason": "Возврат по запросу клиента",
                },
            }

            result = await self._gateway_post("/transactions/refunds", payload)
            transaction = result.get("transaction", {})
            status = transaction.get("status")

            if status == _BePaidTxStatus.SUCCESSFUL:
                return RefundResult(success=True)

            error_msg = transaction.get("message") or f"Refund failed with status: {status}"
            logger.warning("bePaid refund failed: %s", error_msg)
            return RefundResult(success=False, error=error_msg)

        except httpx.HTTPError as e:
            logger.exception("bePaid API error during refund")
            return RefundResult(success=False, error=str(e))

    async def get_payment_status(self, order_id: str) -> WebhookEvent | None:
        # Reconciler fallback when a webhook never arrives: GET
        # /transactions/tracking_id/{order_id} returns the latest tx for
        # that order in the same shape as the webhook body.
        try:
            result = await self._gateway_get(f"/transactions/tracking_id/{order_id}")
        except httpx.HTTPError as e:
            logger.warning("bePaid tracking_id lookup failed for order_id=%s: %s", order_id, e)
            return None

        # bePaid returns the transaction directly at top level or wrapped
        # in a `transactions` list depending on result count; normalize.
        transaction: dict[str, Any] | None
        if isinstance(result.get("transaction"), dict):
            transaction = result["transaction"]
        elif isinstance(result.get("transactions"), list) and result["transactions"]:
            transaction = result["transactions"][0]
        else:
            transaction = None

        if not transaction:
            return None

        status = transaction.get("status")
        # Only replay terminal states; pending stays for the next sweep.
        if status not in (_BePaidTxStatus.SUCCESSFUL, _BePaidTxStatus.FAILED):
            return None

        return self._parse_webhook_data(transaction)

    def verify_webhook(
        self,
        body: bytes,
        headers: dict[str, str],
    ) -> WebhookEvent | None:
        # bePaid authenticates webhooks via HTTP Basic Auth
        # (shop_id:secret_key in the Authorization header).
        if not self._verify_auth(headers):
            logger.warning("bePaid webhook: authentication failed")
            return None

        try:
            data = orjson.loads(body)
        except orjson.JSONDecodeError:
            logger.warning("bePaid webhook: invalid JSON body")
            return None

        return self._parse_webhook_data(data.get("transaction", {}))

    @staticmethod
    def _verify_auth(headers: dict[str, str]) -> bool:
        auth = headers.get("authorization") or headers.get("Authorization") or ""
        if not auth.startswith("Basic "):
            return False
        try:
            decoded = base64.b64decode(auth[6:]).decode()
            shop_id, secret = decoded.split(":", 1)
            return hmac.compare_digest(shop_id, CONFIG.BEPAID_SHOP_ID) and hmac.compare_digest(
                secret, CONFIG.BEPAID_SECRET_KEY
            )
        except Exception:
            return False

    @staticmethod
    def _parse_webhook_data(transaction: dict[str, Any]) -> WebhookEvent:
        status = transaction.get("status", "")
        tx_type = transaction.get("type", "")

        event_type: WebhookEventType | str
        if status == _BePaidTxStatus.SUCCESSFUL and tx_type == _BePaidTxType.PAYMENT:
            event_type = WebhookEventType.PAYMENT_SUCCEEDED
        elif status == _BePaidTxStatus.FAILED:
            event_type = WebhookEventType.PAYMENT_FAILED
        elif status == _BePaidTxStatus.SUCCESSFUL and tx_type == _BePaidTxType.REFUND:
            event_type = WebhookEventType.REFUND_SUCCEEDED
        else:
            logger.warning("bePaid webhook: unrecognized status=%r type=%r", status, tx_type)
            event_type = f"payment.{status}" if status else "payment.unknown"

        # bePaid sends amount in minimal units already.
        amount = int(transaction.get("amount", 0))

        card_info = transaction.get("credit_card", {})
        token = card_info.get("token")
        card_last_four = card_info.get("last_4")
        card_brand = card_info.get("brand")
        card_expiry_month = parse_int_or_none(card_info.get("exp_month"))
        card_expiry_year = parse_int_or_none(card_info.get("exp_year"))

        metadata: dict = {}
        tracking_id = transaction.get("tracking_id")
        if tracking_id:
            metadata["tracking_id"] = tracking_id

        return WebhookEvent(
            event_type=event_type,
            provider_transaction_id=transaction.get("uid", ""),
            amount=amount,
            currency=transaction.get("currency", ""),
            metadata=metadata,
            card_last_four=card_last_four,
            card_brand=card_brand,
            card_expiry_month=card_expiry_month,
            card_expiry_year=card_expiry_year,
            token=token,
        )
