import base64
import hmac
import logging
from enum import StrEnum
from typing import Any

import httpx2
import orjson

from src.config import CONFIG
from src.enums.common import EnvironmentEnum
from src.infrastructure.payments.base import (
    ChargeOutcome,
    ChargeResult,
    CheckoutResult,
    WebhookEvent,
    WebhookEventType,
    parse_int_or_none,
    retry_transient,
)

logger = logging.getLogger(__name__)

CHECKOUT_URL = "https://checkout.bepaid.by/ctp/api/checkouts"
GATEWAY_URL = "https://gateway.bepaid.by"
HTTP_TIMEOUT = 15.0
API_VERSION = "2"


class _BePaidTxStatus(StrEnum):
    SUCCESSFUL = "successful"
    FAILED = "failed"
    INCOMPLETE = "incomplete"


class _BePaidTxType(StrEnum):
    PAYMENT = "payment"
    REFUND = "refund"


class BePaidProvider:
    def __init__(self, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    def _auth(self) -> tuple[str, str]:
        return (CONFIG.BEPAID_SHOP_ID, CONFIG.BEPAID_SECRET_KEY)

    @retry_transient
    async def _checkout_post(self, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT, transport=self._transport) as client:
            resp = await client.post(
                CHECKOUT_URL,
                json=payload,
                auth=self._auth(),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "X-API-Version": API_VERSION,
                },
            )
            resp.raise_for_status()
            return resp.json()

    @retry_transient
    async def _gateway_get(self, path: str) -> dict[str, Any] | list[dict[str, Any]]:
        async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT, transport=self._transport) as client:
            resp = await client.get(
                f"{GATEWAY_URL}{path}",
                auth=self._auth(),
                headers={"Accept": "application/json", "X-API-Version": "3"},
            )
            resp.raise_for_status()
            return resp.json()

    @retry_transient
    async def _gateway_post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT, transport=self._transport) as client:
            resp = await client.post(
                f"{GATEWAY_URL}{path}",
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
        account_id: str,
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
            logger.warning(f"bePaid checkout failed: {error_msg}")
            return CheckoutResult(success=False, error=error_msg)

        except httpx2.HTTPError as e:
            logger.exception("bePaid API error during checkout")
            return CheckoutResult(success=False, error=str(e))

    async def get_status(self, transaction_id: str) -> WebhookEvent | None:
        try:
            result = await self._gateway_get(f"/v2/transactions/tracking_id/{transaction_id}")
        except httpx2.HTTPError as e:
            logger.warning(f"bePaid tracking_id lookup failed for transaction_id={transaction_id}: {e}")
            raise

        if isinstance(result, list):
            result = {"transactions": result}
        transaction: dict[str, Any] | None
        if isinstance(result.get("transaction"), dict):
            transaction = result["transaction"]
        elif isinstance(result.get("transactions"), list) and len(result["transactions"]) == 1:
            transaction = result["transactions"][0]
        elif isinstance(result.get("transactions"), list) and len(result["transactions"]) > 1:
            return WebhookEvent(
                event_type=WebhookEventType.PAYMENT_UNRESOLVED,
                provider_transaction_id="",
                amount=0,
                currency="",
                metadata={"tracking_id": transaction_id},
            )
        else:
            transaction = None

        if not transaction:
            return None

        status = transaction.get("status")
        if status not in _BePaidTxStatus:
            return None

        return self._parse_webhook_data(transaction)

    async def charge_saved(
        self,
        token: str,
        amount: int,
        currency: str,
        order_id: str,
        account_id: str,
        description: str,
        payer_phone: str | None,
    ) -> ChargeResult:
        return ChargeResult(ChargeOutcome.UNSUPPORTED, error="bepaid_token_charges_not_implemented")

    async def verify_webhook(self, body: bytes, headers: dict[str, str]) -> WebhookEvent | None:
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
        if not CONFIG.BEPAID_SHOP_ID or not CONFIG.BEPAID_SECRET_KEY:
            logger.error("bePaid webhook refused: shop credentials are not configured, nothing can be verified")
            return False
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
        elif status == _BePaidTxStatus.SUCCESSFUL and tx_type == _BePaidTxType.REFUND:
            event_type = WebhookEventType.REFUND
        elif status == _BePaidTxStatus.FAILED:
            event_type = WebhookEventType.PAYMENT_FAILED
        elif status == _BePaidTxStatus.INCOMPLETE:
            event_type = WebhookEventType.PAYMENT_UNRESOLVED
        else:
            logger.warning(f"bePaid webhook: unrecognized status={status!r} type={tx_type!r}")
            event_type = f"payment.{status.lower()}" if status else "payment.unknown"

        amount = int(transaction.get("amount", 0))

        card_info = transaction.get("credit_card", {})
        token = card_info.get("token")
        card_last_four = card_info.get("last_4")
        card_brand = card_info.get("brand")
        card_expiry_month = parse_int_or_none(card_info.get("exp_month"))
        card_expiry_year = parse_int_or_none(card_info.get("exp_year"))

        metadata: dict = {}
        if status == _BePaidTxStatus.FAILED:
            metadata["declined"] = True
        tracking_id = transaction.get("tracking_id")
        if tracking_id:
            metadata["tracking_id"] = tracking_id

        is_refund = event_type == WebhookEventType.REFUND
        if is_refund:
            metadata["refund_id"] = transaction.get("uid", "")
        original_txn = transaction.get("parent_uid", "") if is_refund else transaction.get("uid", "")

        return WebhookEvent(
            event_type=event_type,
            provider_transaction_id=original_txn,
            amount=amount,
            currency=transaction.get("currency", ""),
            metadata=metadata,
            card_last_four=card_last_four,
            card_brand=card_brand,
            card_expiry_month=card_expiry_month,
            card_expiry_year=card_expiry_year,
            token=token,
        )
