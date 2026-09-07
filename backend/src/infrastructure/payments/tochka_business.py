import asyncio
import logging
import re
import time
from datetime import timedelta
from decimal import Decimal, DecimalException
from enum import StrEnum
from typing import Any

import httpx2
import jwt
from jwt.algorithms import RSAAlgorithm

from src.config import CONFIG
from src.enums.billing import PaymentChannelEnum
from src.infrastructure.payments.base import (
    InvoiceResult,
    SbpQrResult,
    WebhookEvent,
    WebhookEventType,
    retry_transient,
    status_to_event,
)
from src.utils.tax_id import is_valid_inn, is_valid_kpp
from src.utils.time_utils import iso_date, utcnow

logger = logging.getLogger(__name__)

API_VERSION = "v1.0"
HTTP_TIMEOUT = 15.0

INVOICE_CREATE_PATH = f"/invoice/{API_VERSION}/bills"
INVOICE_STATUS_PATH_TEMPLATE = f"/invoice/{API_VERSION}/bills/{{customer_code}}/{{document_id}}/payment-status"
SBP_QR_REGISTER_PATH_TEMPLATE = f"/sbp/{API_VERSION}/b2b-qr-code/merchant/{{merchant_id}}/{{account_id}}"


class _InvoicePaymentStatus(StrEnum):
    WAITING = "payment_waiting"
    EXPIRED = "payment_expired"
    PAID = "payment_paid"


INVOICE_NUMBER_RE = re.compile(r"\b(\d{13})\b")


PUBLIC_KEY_CACHE: dict[str, Any] = {"key": None, "fetched_at": 0.0}
PUBLIC_KEY_LOCK = asyncio.Lock()
PUBLIC_KEY_TTL_SECONDS = 24 * 60 * 60


async def _fetch_public_key() -> Any:
    async with PUBLIC_KEY_LOCK:
        now = time.monotonic()
        if PUBLIC_KEY_CACHE["key"] and (now - PUBLIC_KEY_CACHE["fetched_at"]) < PUBLIC_KEY_TTL_SECONDS:
            return PUBLIC_KEY_CACHE["key"]
        try:
            async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT) as client:
                resp = await client.get(CONFIG.TOCHKA_BUSINESS_WEBHOOK_PUBLIC_KEY_URL)
                resp.raise_for_status()
                body = resp.text.strip()
        except httpx2.HTTPError as e:
            logger.warning(f"Tochka public key fetch failed: {e}")
            return None
        try:
            key = RSAAlgorithm.from_jwk(body)
        except (ValueError, KeyError, TypeError) as e:
            logger.warning(f"Tochka public key JWK parse failed: {e}; raw body head={body[:120]!r}")
            return None
        PUBLIC_KEY_CACHE["key"] = key
        PUBLIC_KEY_CACHE["fetched_at"] = time.monotonic()
        return key


class TochkaBusinessProvider:
    def __init__(self, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    def _auth_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {CONFIG.TOCHKA_BUSINESS_API_TOKEN}",
            "CustomerCode": CONFIG.TOCHKA_BUSINESS_CUSTOMER_CODE,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _base_url(self) -> str:
        return CONFIG.TOCHKA_BUSINESS_BASE_URL.rstrip("/")

    def _account_id(self) -> str:
        return f"{CONFIG.TOCHKA_BUSINESS_ACCOUNT_NUMBER}/{CONFIG.TOCHKA_BUSINESS_BIC}"

    @retry_transient
    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT, transport=self._transport) as client:
            resp = await client.post(f"{self._base_url()}{path}", json=payload, headers=self._auth_headers())
            resp.raise_for_status()
            return resp.json()

    @retry_transient
    async def _get(self, path: str) -> dict[str, Any]:
        async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT, transport=self._transport) as client:
            resp = await client.get(f"{self._base_url()}{path}", headers=self._auth_headers())
            resp.raise_for_status()
            return resp.json()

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
    ) -> InvoiceResult:
        if currency.upper() != "RUB":
            return InvoiceResult(success=False, error=f"Tochka only supports RUB invoices (got {currency})")
        if not is_valid_inn(payer_tax_id):
            return InvoiceResult(success=False, error=f"payer_tax_id must be 10 or 12 digits (got {payer_tax_id!r})")
        if payer_kpp is not None and not is_valid_kpp(payer_kpp):
            return InvoiceResult(success=False, error=f"payer_kpp must be 9 digits (got {payer_kpp!r})")

        decimal_amount = amount / 100
        today = utcnow().date()
        due = today + timedelta(days=max(1, due_date_days))

        second_side_type = "ip" if len(payer_tax_id) == 12 else "company"
        second_side: dict[str, Any] = {
            "taxCode": payer_tax_id,
            "type": second_side_type,
            "secondSideName": payer_name[:500],
        }
        if payer_kpp and second_side_type == "company":
            second_side["kpp"] = payer_kpp

        positions: list[dict[str, Any]] = [
            {
                "positionName": description[:500],
                "unitCode": "усл.ед.",
                "ndsKind": "without_nds",
                "price": decimal_amount,
                "quantity": 1,
                "totalAmount": decimal_amount,
            }
        ]

        payload: dict[str, Any] = {
            "Data": {
                "accountId": self._account_id(),
                "customerCode": CONFIG.TOCHKA_BUSINESS_CUSTOMER_CODE,
                "SecondSide": second_side,
                "Content": {
                    "Invoice": {
                        "number": invoice_number,
                        "totalAmount": decimal_amount,
                        "Positions": positions,
                        "date": iso_date(today),
                        "paymentExpiryDate": iso_date(due),
                        "comment": f"Оплата подписки аллоя по счёту № {invoice_number}. Без НДС.",
                    }
                },
            }
        }

        try:
            result = await self._post(INVOICE_CREATE_PATH, payload)
        except httpx2.HTTPStatusError as e:
            err_body = e.response.text[:500] if e.response is not None else ""
            logger.warning(f"Tochka create_invoice HTTP error: status={e.response.status_code} body={err_body!r}")
            return InvoiceResult(success=False, error=f"Tochka HTTP {e.response.status_code}: {err_body[:200]}")
        except httpx2.HTTPError as e:
            logger.exception("Tochka create_invoice transport error")
            return InvoiceResult(success=False, error=str(e))

        document_id = (result.get("Data") or {}).get("documentId")
        if not document_id:
            logger.warning(f"Tochka create_invoice: no documentId in response {result!r}")
            return InvoiceResult(success=False, error="Tochka response missing documentId")

        logger.info(f"Tochka invoice issued: document_id={document_id} invoice_number={invoice_number}")
        return InvoiceResult(
            success=True,
            invoice_id=invoice_number,
            invoice_number=invoice_number,
            metadata={"document_id": document_id},
        )

    async def create_sbp_qr_link(
        self,
        amount: int,
        purpose: str,
        ttl_days: int = 1,
        vat: str | None = None,
    ) -> SbpQrResult:
        if amount <= 0:
            return SbpQrResult(success=False, error="amount must be > 0")
        if amount > 100_000_000:
            return SbpQrResult(success=False, error="amount exceeds Tochka SBP B2B cap of 1M RUB")
        if len(purpose) > 140:
            return SbpQrResult(success=False, error="purpose must be ≤ 140 chars per Tochka")
        if not CONFIG.TOCHKA_BUSINESS_MERCHANT_ID:
            return SbpQrResult(success=False, error="TOCHKA_BUSINESS_MERCHANT_ID not configured")

        ttl_minutes = max(1, min(ttl_days * 24 * 60, 129_600))

        payload: dict[str, Any] = {
            "Data": {
                "amount": amount,
                "paymentPurpose": purpose[:140],
                "sourceName": "alloya-billing",
                "takeTax": False,
                "ttl": ttl_minutes,
            }
        }

        path = SBP_QR_REGISTER_PATH_TEMPLATE.format(
            merchant_id=CONFIG.TOCHKA_BUSINESS_MERCHANT_ID,
            account_id=self._account_id(),
        )

        try:
            result = await self._post(path, payload)
        except httpx2.HTTPStatusError as e:
            err_body = e.response.text[:500] if e.response is not None else ""
            logger.warning(f"Tochka SBP QR HTTP error: status={e.response.status_code} body={err_body!r}")
            return SbpQrResult(success=False, error=f"Tochka HTTP {e.response.status_code}: {err_body[:200]}")
        except httpx2.HTTPError as e:
            logger.exception("Tochka SBP QR transport error")
            return SbpQrResult(success=False, error=str(e))

        data = result.get("Data") or {}
        qrc_id = data.get("qrcId")
        deeplink = data.get("payload")
        if not qrc_id or not deeplink:
            logger.warning(f"Tochka SBP QR: missing qrcId or payload in {result!r}")
            return SbpQrResult(success=False, error="Tochka SBP response missing qrcId or payload")

        logger.info(f"Tochka SBP QR issued: qrc_id={qrc_id}")
        return SbpQrResult(success=True, qr_id=str(qrc_id), deeplink=str(deeplink))

    async def get_invoice_status(self, document_id: str) -> WebhookEvent | None:
        path = INVOICE_STATUS_PATH_TEMPLATE.format(
            customer_code=CONFIG.TOCHKA_BUSINESS_CUSTOMER_CODE,
            document_id=document_id,
        )
        try:
            result = await self._get(path)
        except httpx2.HTTPError as e:
            logger.warning(f"Tochka get_invoice_status failed for document_id={document_id}: {e}")
            return None

        status = (result.get("Data") or {}).get("paymentStatus") or ""
        return invoice_status_to_event(status=status, document_id=document_id)

    async def get_sbp_status(self, qrc_id: str) -> WebhookEvent | None:
        logger.info(f"Tochka publishes no B2B QR status endpoint; qrc_id={qrc_id} settles by incomingSbpB2BPayment")
        return None

    def polls_channel(self, channel: PaymentChannelEnum) -> bool:
        return channel is not PaymentChannelEnum.SBP_B2B

    async def verify_webhook(self, body: bytes, headers: dict[str, str]) -> WebhookEvent | None:
        token = body.decode("utf-8", errors="ignore").strip()
        if not token:
            logger.warning("Tochka webhook: empty body")
            return None

        public_key = await _fetch_public_key()
        if not public_key:
            logger.warning("Tochka webhook: public key unavailable, dropping event")
            return None

        try:
            payload = jwt.decode(token, public_key, algorithms=["RS256"], options={"verify_aud": False})
        except jwt.InvalidTokenError as e:
            logger.warning(f"Tochka webhook: JWT decode failed — {e}")
            return None

        webhook_type = payload.get("webhookType")
        if webhook_type in ("incomingPayment", "incomingSbpB2BPayment") and (
            not CONFIG.TOCHKA_BUSINESS_CUSTOMER_CODE
            or payload.get("customerCode") != CONFIG.TOCHKA_BUSINESS_CUSTOMER_CODE
        ):
            logger.warning("Tochka webhook: recipient customer does not match this deployment")
            return None
        if webhook_type == "incomingPayment":
            recipient = payload.get("SideRecipient")
            if (
                not isinstance(recipient, dict)
                or not CONFIG.TOCHKA_BUSINESS_ACCOUNT_NUMBER
                or not CONFIG.TOCHKA_BUSINESS_BIC
                or recipient.get("account") != CONFIG.TOCHKA_BUSINESS_ACCOUNT_NUMBER
                or recipient.get("bankCode") != CONFIG.TOCHKA_BUSINESS_BIC
            ):
                logger.warning("Tochka incomingPayment: recipient account does not match this deployment")
                return None
            return _wire_payment_event(payload)
        if webhook_type == "incomingSbpB2BPayment":
            return _sbp_b2b_payment_event(payload)
        if webhook_type == "incomingSbpPayment":
            logger.info("Tochka webhook: incomingSbpPayment ignored (C2B not subscribed to)")
            return None

        logger.warning(f"Tochka webhook: unknown webhookType={webhook_type!r}")
        return None


INVOICE_STATUS_EVENT_MAP: dict[str, WebhookEventType] = {
    _InvoicePaymentStatus.PAID: WebhookEventType.PAYMENT_SUCCEEDED,
    _InvoicePaymentStatus.EXPIRED: WebhookEventType.PAYMENT_FAILED,
    _InvoicePaymentStatus.WAITING: WebhookEventType.PAYMENT_AUTHORIZED,
}


def invoice_status_to_event(status: str, document_id: str) -> WebhookEvent:
    return status_to_event(
        status=status,
        provider_transaction_id=document_id,
        channel=PaymentChannelEnum.INVOICE,
        id_key="document_id",
        event_map=INVOICE_STATUS_EVENT_MAP,
    )


def _extract_invoice_number(purpose: str) -> str | None:
    if not isinstance(purpose, str) or not purpose:
        return None
    match = INVOICE_NUMBER_RE.search(purpose)
    return match.group(1) if match else None


def _receipt_amount_minor(raw: object) -> int | None:
    try:
        amount = Decimal(str(raw))
        if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal("0.01")):
            return None
        minor = amount * 100
        if minor > 2**63 - 1:
            return None
        return int(minor)
    except DecimalException:
        return None


def _wire_payment_event(payload: dict[str, Any]) -> WebhookEvent | None:
    purpose = payload.get("purpose") or ""
    invoice_number = _extract_invoice_number(purpose)
    if not invoice_number:
        logger.warning(f"Tochka incomingPayment: no invoice_number in purpose={purpose!r} — cannot correlate")
        return None

    recipient = payload.get("SideRecipient")
    if not isinstance(recipient, dict):
        logger.warning("Tochka incomingPayment: missing recipient fields")
        return None
    amount = _receipt_amount_minor(recipient.get("amount"))
    currency = recipient.get("currency")
    receipt_id = payload.get("paymentId")
    if (
        amount is None
        or not isinstance(currency, str)
        or not re.fullmatch(r"[A-Z]{3}", currency.upper())
        or not isinstance(receipt_id, str)
        or not receipt_id.strip()
    ):
        logger.warning("Tochka incomingPayment: invalid receipt amount, currency or identity")
        return None

    return WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id=invoice_number,
        amount=amount,
        currency=currency.upper(),
        metadata={
            "invoice_number": invoice_number,
            "provider_receipt_id": receipt_id,
            "purpose": purpose[:500],
            "channel": PaymentChannelEnum.WIRE,
            "document_number": payload.get("documentNumber"),
        },
    )


def _sbp_b2b_payment_event(payload: dict[str, Any]) -> WebhookEvent | None:
    qrc_id = payload.get("qrcId")
    if not qrc_id:
        logger.warning(f"Tochka SBP B2B webhook: missing qrcId in {payload!r}")
        return None

    try:
        amount_rubles = float(payload.get("amount") or 0)
    except TypeError, ValueError:
        amount_rubles = 0.0

    return WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id=str(qrc_id),
        amount=round(amount_rubles * 100),
        currency="RUB",
        metadata={
            "qr_id": str(qrc_id),
            "purpose": (payload.get("purpose") or "")[:500],
            "channel": PaymentChannelEnum.SBP_B2B,
        },
    )
