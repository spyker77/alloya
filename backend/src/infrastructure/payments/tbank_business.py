import base64
import hmac
import logging
from datetime import timedelta
from enum import StrEnum
from typing import Any

import httpx2
import orjson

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

INVOICE_SEND_PATH = "/v1/invoice/send"
INVOICE_INFO_PATH_TEMPLATE = "/v1/openapi/invoice/{invoice_id}/info"
SBP_QR_ONETIME_PATH = "/v1/b2b/qr/onetime"
SBP_QR_INFO_PATH_TEMPLATE = "/v1/b2b/qr/{qr_id}/info"
HTTP_TIMEOUT = 15.0


class _InvoiceStatus(StrEnum):
    SUBMITTED = "SUBMITTED"
    EXECUTED = "EXECUTED"
    PAID = "PAID"


class _SbpQrPollStatus(StrEnum):
    READY = "Ready"
    PAID = "Paid"
    CANCELLED = "Cancelled"
    EXPIRED = "Expired"
    FAILED = "Failed"


class _SbpQrStatus(StrEnum):
    # https://developer.tbank.ru/docs/intro/webhooks/sbp-qr
    PAID = "PAID"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


class TBankBusinessProvider:
    def __init__(self, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    def _auth_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {CONFIG.TBANK_BUSINESS_API_TOKEN}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _base_url(self) -> str:
        return CONFIG.TBANK_BUSINESS_BASE_URL.rstrip("/")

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
            return InvoiceResult(success=False, error=f"T-Bank Business only supports RUB invoices (got {currency})")

        if not invoice_number.isdigit() or len(invoice_number) > 15:
            return InvoiceResult(
                success=False,
                error=f"invoice_number must be 1-15 digits per T-API regex ^\\d{{1,15}}$ (got {invoice_number!r})",
            )

        if not is_valid_inn(payer_tax_id):
            return InvoiceResult(success=False, error=f"payer_tax_id must be 10 or 12 digits (got {payer_tax_id!r})")

        if payer_kpp is not None and not is_valid_kpp(payer_kpp):
            return InvoiceResult(success=False, error=f"payer_kpp must be 9 digits (got {payer_kpp!r})")

        decimal_amount = amount / 100
        today = utcnow().date()
        due = today + timedelta(days=max(1, due_date_days))

        payer: dict[str, Any] = {"name": payer_name[:512], "inn": payer_tax_id}
        if payer_kpp:
            payer["kpp"] = payer_kpp

        items: list[dict[str, Any]] = [
            {
                "name": description[:1000],
                "price": decimal_amount,
                "unit": "Шт",
                "vat": "None",  # УСН
                "amount": decimal_amount,
            }
        ]

        payload: dict[str, Any] = {
            "invoiceNumber": invoice_number,
            "invoiceDate": iso_date(today),
            "dueDate": iso_date(due),
            "payer": payer,
            "items": items,
            "contacts": [{"email": contact_email}],
            "customPaymentPurpose": (f"Оплата подписки аллоя по счёту № {invoice_number}. Без НДС.")[:512],
        }
        if contact_phone:
            payload["contactPhone"] = contact_phone  # top-level per T-API, not nested

        if CONFIG.TBANK_BUSINESS_ACCOUNT_NUMBER:
            payload["accountNumber"] = CONFIG.TBANK_BUSINESS_ACCOUNT_NUMBER

        try:
            result = await self._post(INVOICE_SEND_PATH, payload)
        except httpx2.HTTPStatusError as e:
            err_body = e.response.text[:500] if e.response is not None else ""
            logger.warning(f"T-API create_invoice HTTP error: status={e.response.status_code} body={err_body!r}")
            return InvoiceResult(success=False, error=f"T-API HTTP {e.response.status_code}: {err_body[:200]}")
        except httpx2.HTTPError as e:
            logger.exception("T-API create_invoice transport error")
            return InvoiceResult(success=False, error=str(e))

        invoice_id = result.get("invoiceId")
        if not invoice_id:
            logger.warning(f"T-API create_invoice: no invoiceId in response {result!r}")
            return InvoiceResult(success=False, error="T-API response missing invoiceId")

        logger.info(
            f"T-API invoice issued: invoice_id={invoice_id} invoice_number={invoice_number} "
            f"pdf_url={'present' if result.get('pdfUrl') else 'absent'}"
        )
        return InvoiceResult(
            success=True,
            invoice_id=str(invoice_id),
            invoice_number=invoice_number,
            pdf_url=result.get("pdfUrl"),
            incoming_invoice_url=result.get("incomingInvoiceUrl"),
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
        if len(purpose) > 210:
            return SbpQrResult(success=False, error="purpose must be ≤ 210 chars per T-API")

        payload: dict[str, Any] = {"sum": amount / 100, "purpose": purpose[:210], "ttl": max(1, ttl_days)}
        if vat is not None:
            payload["vat"] = vat
        if CONFIG.TBANK_BUSINESS_ACCOUNT_NUMBER:
            payload["accountNumber"] = CONFIG.TBANK_BUSINESS_ACCOUNT_NUMBER

        try:
            result = await self._post(SBP_QR_ONETIME_PATH, payload)
        except httpx2.HTTPStatusError as e:
            err_body = e.response.text[:500] if e.response is not None else ""
            logger.warning(f"T-API SBP QR HTTP error: status={e.response.status_code} body={err_body!r}")
            return SbpQrResult(success=False, error=f"T-API HTTP {e.response.status_code}: {err_body[:200]}")
        except httpx2.HTTPError as e:
            logger.exception("T-API SBP QR transport error")
            return SbpQrResult(success=False, error=str(e))

        qr_id = result.get("qrId") or result.get("id")
        deeplink = result.get("payload") or result.get("url") or result.get("qrUrl")
        if not qr_id or not deeplink:
            logger.warning(f"T-API SBP QR: missing qrId or payload in response {result!r}")
            return SbpQrResult(success=False, error="T-API SBP response missing qrId or payload")

        logger.info(f"T-API SBP QR issued: qr_id={qr_id}")
        return SbpQrResult(success=True, qr_id=str(qr_id), deeplink=str(deeplink))

    async def get_invoice_status(self, document_id: str) -> WebhookEvent | None:
        try:
            result = await self._get(INVOICE_INFO_PATH_TEMPLATE.format(invoice_id=document_id))
        except httpx2.HTTPError as e:
            logger.warning(f"T-API get_invoice_status failed for invoice_id={document_id}: {e}")
            return None

        status = (result.get("status") or "").upper()
        return invoice_status_to_event(status=status, invoice_id=document_id)

    async def get_sbp_status(self, qrc_id: str) -> WebhookEvent | None:
        try:
            result = await self._get(SBP_QR_INFO_PATH_TEMPLATE.format(qr_id=qrc_id))
        except httpx2.HTTPError as e:
            logger.warning(f"T-API get_sbp_status failed for qr_id={qrc_id}: {e}")
            return None

        return status_to_event(
            status=str(result.get("status") or ""),
            provider_transaction_id=qrc_id,
            channel=PaymentChannelEnum.SBP_B2B,
            id_key="qr_id",
            event_map=SBP_POLL_STATUS_EVENT_MAP,
        )

    def polls_channel(self, channel: PaymentChannelEnum) -> bool:
        return True

    async def verify_webhook(self, body: bytes, headers: dict[str, str]) -> WebhookEvent | None:
        if not self._verify_basic_auth(headers):
            logger.warning("T-Bank webhook: HTTP Basic auth failed")
            return None

        try:
            data = orjson.loads(body)
        except orjson.JSONDecodeError:
            logger.warning("T-Bank webhook: invalid JSON body")
            return None

        invoice_id = data.get("invoiceId")
        qr_id = data.get("qrId")
        status = (data.get("status") or "").upper()

        if invoice_id:
            return invoice_status_to_event(status=status, invoice_id=str(invoice_id))
        if qr_id:
            return sbp_status_to_event(status=status, qr_id=str(qr_id))

        logger.warning(f"T-Bank webhook: payload has neither invoiceId nor qrId — {data!r}")
        return None

    @staticmethod
    def _verify_basic_auth(headers: dict[str, str]) -> bool:
        expected_user = CONFIG.TBANK_BUSINESS_WEBHOOK_USER
        expected_pass = CONFIG.TBANK_BUSINESS_WEBHOOK_PASSWORD
        if not expected_user or not expected_pass:
            return False

        auth = headers.get("authorization") or headers.get("Authorization") or ""
        if not auth.startswith("Basic "):
            return False

        try:
            decoded = base64.b64decode(auth[6:]).decode()
            user, password = decoded.split(":", 1)
        except ValueError, UnicodeDecodeError:
            return False

        return hmac.compare_digest(user, expected_user) and hmac.compare_digest(password, expected_pass)


INVOICE_STATUS_EVENT_MAP: dict[str, WebhookEventType] = {
    _InvoiceStatus.EXECUTED: WebhookEventType.PAYMENT_SUCCEEDED,
    _InvoiceStatus.PAID: WebhookEventType.PAYMENT_SUCCEEDED,
    _InvoiceStatus.SUBMITTED: WebhookEventType.PAYMENT_AUTHORIZED,  # non-terminal
}

SBP_POLL_STATUS_EVENT_MAP: dict[str, WebhookEventType] = {
    _SbpQrPollStatus.PAID: WebhookEventType.PAYMENT_SUCCEEDED,
    _SbpQrPollStatus.CANCELLED: WebhookEventType.PAYMENT_FAILED,
    _SbpQrPollStatus.EXPIRED: WebhookEventType.PAYMENT_FAILED,
    _SbpQrPollStatus.FAILED: WebhookEventType.PAYMENT_FAILED,
    _SbpQrPollStatus.READY: WebhookEventType.PAYMENT_AUTHORIZED,
}

SBP_STATUS_EVENT_MAP: dict[str, WebhookEventType] = {
    _SbpQrStatus.PAID: WebhookEventType.PAYMENT_SUCCEEDED,
    _SbpQrStatus.CANCELLED: WebhookEventType.PAYMENT_FAILED,
    _SbpQrStatus.EXPIRED: WebhookEventType.PAYMENT_FAILED,
}


def invoice_status_to_event(status: str, invoice_id: str) -> WebhookEvent:
    return status_to_event(
        status=status,
        provider_transaction_id=invoice_id,
        channel=PaymentChannelEnum.INVOICE,
        id_key="invoice_id",
        event_map=INVOICE_STATUS_EVENT_MAP,
    )


def sbp_status_to_event(status: str, qr_id: str) -> WebhookEvent:
    return status_to_event(
        status=status,
        provider_transaction_id=qr_id,
        channel=PaymentChannelEnum.SBP_B2B,
        id_key="qr_id",
        event_map=SBP_STATUS_EVENT_MAP,
    )
