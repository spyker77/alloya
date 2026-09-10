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
    ChargeOutcome,
    ChargeResult,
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
    AWAITING_AUTHENTICATION = "AwaitingAuthentication"
    CANCELLED = "Cancelled"


def _decode_pass_through(raw: Any) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw:
        try:
            return orjson.loads(raw)
        except orjson.JSONDecodeError:
            logger.warning(f"CloudPayments: unparseable pass-through payload {raw[:200]}")
    return {}


def _is_failure_reason(reason_code: Any) -> bool:
    try:
        return int(reason_code) != 0
    except TypeError, ValueError:
        return False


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
        account_id: str,
        metadata: dict | None = None,
    ) -> CheckoutResult:
        try:
            decimal_amount = amount / 100

            payload: dict[str, Any] = {
                "Amount": decimal_amount,
                "Currency": currency,
                "Description": description,
                "Email": customer_email,
                "InvoiceId": order_id,
                "AccountId": account_id,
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
        payload: dict[str, Any] = {
            "Amount": amount / 100,
            "Currency": currency,
            "InvoiceId": order_id,
            "Description": description,
            "AccountId": account_id,
            "Token": token,
            "TrInitiatorCode": 0,
            "PaymentScheduled": 1,
        }
        if payer_phone:
            payload["Payer"] = {"Phone": payer_phone}
        try:
            async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT, transport=self._transport) as client:
                resp = await client.post(
                    f"{BASE_URL}/payments/tokens/charge",
                    json=payload,
                    auth=self._auth(),
                    headers={"X-Request-ID": order_id},
                )
                resp.raise_for_status()
                result = resp.json()
        except (httpx2.HTTPError, ValueError) as e:
            logger.exception(f"CloudPayments token charge outcome unknown for order {order_id}")
            return ChargeResult(ChargeOutcome.UNKNOWN, error=str(e))

        model = result.get("Model") or {}
        transaction_id = str(model["TransactionId"]) if model.get("TransactionId") else None
        status = model.get("Status")

        if status == _CloudPaymentsStatus.COMPLETED:
            return ChargeResult(ChargeOutcome.APPROVED, provider_transaction_id=transaction_id)

        if status == _CloudPaymentsStatus.DECLINED:
            reason = model.get("CardHolderMessage") or result.get("Message") or "declined"
            logger.warning(f"CloudPayments token charge declined for order {order_id}: {reason}")
            return ChargeResult(ChargeOutcome.DECLINED, provider_transaction_id=transaction_id, error=str(reason))

        reason = result.get("Message") or f"Status={status}"
        logger.error(f"CloudPayments token charge for order {order_id} is not a settled outcome: {reason}")
        return ChargeResult(ChargeOutcome.UNKNOWN, provider_transaction_id=transaction_id, error=str(reason))

    async def get_status(self, transaction_id: str) -> WebhookEvent | None:
        try:
            result = await self._post("/payments/find", {"InvoiceId": transaction_id})
        except httpx2.HTTPError as e:
            logger.warning(f"CloudPayments /payments/find failed for transaction_id={transaction_id}: {e}")
            raise

        if not result.get("Success"):
            return None

        model = result.get("Model")
        if not model or not isinstance(model, dict):
            return None

        status = model.get("Status")
        if status not in _CloudPaymentsStatus:
            return None

        return self._parse_transaction_model(model)

    async def verify_webhook(self, body: bytes, headers: dict[str, str]) -> WebhookEvent | None:
        if not CONFIG.CLOUDPAYMENTS_API_SECRET:
            logger.error("CloudPayments webhook refused: API secret is not configured, nothing can be verified")
            return None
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

        return self._parse_notification(data)

    @staticmethod
    def _card_expiry(raw: Any) -> tuple[int | None, int | None]:
        if not isinstance(raw, str) or "/" not in raw:
            return None, None
        month, _, year = raw.partition("/")
        parsed_month = parse_int_or_none(month.strip())
        parsed_year = parse_int_or_none(year.strip())
        if parsed_year is not None and parsed_year < 100:
            parsed_year += 2000
        return parsed_month, parsed_year

    @staticmethod
    def _money_and_card(data: dict[str, Any]) -> dict[str, Any]:
        expiry_month, expiry_year = CloudPaymentsProvider._card_expiry(data.get("CardExpDate"))
        return {
            "amount": round(float(data.get("Amount", 0)) * 100),
            "currency": data.get("Currency", ""),
            "card_last_four": data.get("CardLastFour"),
            "card_brand": data.get("CardType"),
            "card_expiry_month": expiry_month,
            "card_expiry_year": expiry_year,
            "token": data.get("Token"),
        }

    @staticmethod
    def _refund_event(data: dict[str, Any], original_transaction_id: Any) -> WebhookEvent:
        metadata = _decode_pass_through(data.get("Data") or data.get("JsonData"))
        metadata["refund_id"] = str(data.get("TransactionId", ""))
        invoice_id = data.get("InvoiceId")
        if invoice_id:
            metadata.setdefault("payment_id", str(invoice_id))
        return WebhookEvent(
            event_type=WebhookEventType.REFUND,
            provider_transaction_id=str(original_transaction_id),
            amount=round(float(data.get("Amount", 0)) * 100),
            currency=data.get("Currency", ""),
            metadata=metadata,
        )

    @staticmethod
    def _event_type_from_status(status: str) -> WebhookEventType | str:
        if status == _CloudPaymentsStatus.COMPLETED:
            return WebhookEventType.PAYMENT_SUCCEEDED
        if status in (_CloudPaymentsStatus.DECLINED, _CloudPaymentsStatus.CANCELLED):
            return WebhookEventType.PAYMENT_FAILED
        if status == _CloudPaymentsStatus.AUTHORIZED:
            return WebhookEventType.PAYMENT_AUTHORIZED
        if status == _CloudPaymentsStatus.AWAITING_AUTHENTICATION:
            return WebhookEventType.PAYMENT_AUTHENTICATION_REQUIRED
        return ""

    @staticmethod
    def _parse_notification(data: dict[str, Any]) -> WebhookEvent:
        refund_original = data.get("PaymentTransactionId")
        if refund_original:
            return CloudPaymentsProvider._refund_event(data, refund_original)

        status = str(data.get("Status") or "")
        event_type = CloudPaymentsProvider._event_type_from_status(status)
        if not event_type and _is_failure_reason(data.get("ReasonCode")):
            event_type = WebhookEventType.PAYMENT_FAILED
        if not event_type:
            logger.warning(
                f"CloudPayments notification: Status={status!r} ReasonCode={data.get('ReasonCode')!r} "
                "is not a settled outcome — left PENDING for the reconciler"
            )
            event_type = f"payment.{status.lower()}" if status else "payment.unknown"

        metadata = _decode_pass_through(data.get("Data"))
        metadata.pop("declined", None)
        if status == _CloudPaymentsStatus.DECLINED or _is_failure_reason(data.get("ReasonCode")):
            metadata["declined"] = True
        invoice_id = data.get("InvoiceId")
        if invoice_id:
            metadata["payment_id"] = str(invoice_id)
        reason = data.get("Reason")
        if reason:
            metadata.setdefault("error", str(reason))

        return WebhookEvent(
            event_type=event_type,
            provider_transaction_id=str(data.get("TransactionId", "")),
            metadata=metadata,
            **CloudPaymentsProvider._money_and_card(data),
        )

    @staticmethod
    def _parse_transaction_model(model: dict[str, Any]) -> WebhookEvent:
        refund_original = model.get("PaymentTransactionId")
        if refund_original:
            return CloudPaymentsProvider._refund_event(model, refund_original)

        status = model.get("Status") or ""
        event_type = CloudPaymentsProvider._event_type_from_status(status)
        if not event_type:
            logger.warning(f"CloudPayments /payments/find: unrecognized Status={status!r}")
            event_type = f"payment.{status.lower()}" if status else "payment.unknown"

        metadata = _decode_pass_through(model.get("JsonData"))
        metadata.pop("declined", None)
        if status == _CloudPaymentsStatus.DECLINED:
            metadata["declined"] = True
        invoice_id = model.get("InvoiceId")
        if invoice_id:
            metadata["payment_id"] = str(invoice_id)

        return WebhookEvent(
            event_type=event_type,
            provider_transaction_id=str(model.get("TransactionId", "")),
            metadata=metadata,
            **CloudPaymentsProvider._money_and_card(model),
        )
