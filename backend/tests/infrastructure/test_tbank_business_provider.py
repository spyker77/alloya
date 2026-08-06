import httpx2
import orjson
import pytest

from src.enums.billing import PaymentProviderEnum
from src.infrastructure.payments.base import InvoiceResult, WebhookEventType
from src.infrastructure.payments.factory import create_payment_provider
from src.infrastructure.payments.tbank_business import TBankBusinessProvider


def test_factory_creates_tbank_business_provider(tbank_config):
    provider = create_payment_provider(PaymentProviderEnum.TBANK_BUSINESS)
    assert isinstance(provider, TBankBusinessProvider)


async def test_create_invoice_rejects_non_rub_currency(tbank_config, mock_json_handler):
    tbank_config()
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(mock_json_handler({})))

    result = await provider.create_invoice(
        invoice_number="100",
        amount=99000,
        currency="USD",
        description="x",
        payer_name="Acme",
        payer_tax_id="7712345678",
        payer_kpp="770101001",
        contact_email="a@b.ru",
        contact_phone=None,
    )

    assert result.success is False
    assert "only supports RUB" in (result.error or "")


async def test_create_invoice_rejects_non_numeric_invoice_number(tbank_config, mock_json_handler):
    tbank_config()
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(mock_json_handler({})))

    result = await provider.create_invoice(
        invoice_number="INV-100",
        amount=99000,
        currency="RUB",
        description="x",
        payer_name="Acme",
        payer_tax_id="7712345678",
        payer_kpp="770101001",
        contact_email="a@b.ru",
        contact_phone=None,
    )

    assert result.success is False
    assert "1-15 digits" in (result.error or "")


async def test_create_invoice_rejects_too_long_invoice_number(tbank_config, mock_json_handler):
    tbank_config()
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(mock_json_handler({})))

    result = await provider.create_invoice(
        invoice_number="1234567890123456",  # 16 digits — over the 15 limit
        amount=99000,
        currency="RUB",
        description="x",
        payer_name="Acme",
        payer_tax_id="7712345678",
        payer_kpp="770101001",
        contact_email="a@b.ru",
        contact_phone=None,
    )

    assert result.success is False
    assert "1-15 digits" in (result.error or "")


@pytest.mark.parametrize("bad_inn", ["123", "abcdefghij", "1234567890a", "12345678901"])  # too short, alpha, 11-digit
async def test_create_invoice_rejects_invalid_inn(bad_inn, tbank_config, mock_json_handler):
    tbank_config()
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(mock_json_handler({})))

    result = await provider.create_invoice(
        invoice_number="100",
        amount=99000,
        currency="RUB",
        description="x",
        payer_name="Acme",
        payer_tax_id=bad_inn,
        payer_kpp="770101001",
        contact_email="a@b.ru",
        contact_phone=None,
    )

    assert result.success is False
    assert "10 or 12 digits" in (result.error or "")


async def test_create_invoice_rejects_invalid_kpp(tbank_config, mock_json_handler):
    tbank_config()
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(mock_json_handler({})))

    result = await provider.create_invoice(
        invoice_number="100",
        amount=99000,
        currency="RUB",
        description="x",
        payer_name="Acme",
        payer_tax_id="7712345678",
        payer_kpp="abc",
        contact_email="a@b.ru",
        contact_phone=None,
    )

    assert result.success is False
    assert "9 digits" in (result.error or "")


async def test_create_invoice_accepts_null_kpp_for_individual_entrepreneur(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler(
        {
            "invoiceId": "tbk_inv_uuid_abc",
            "pdfUrl": "https://x/pdf",
            "incomingInvoiceUrl": "https://x/in",
        }
    )
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    result = await provider.create_invoice(
        invoice_number="2024010100001",
        amount=990000,
        currency="RUB",
        description="Подписка sprout",
        payer_name="ИП Иванов И. И.",
        payer_tax_id="123456789012",  # 12 digits = ИП
        payer_kpp=None,
        contact_email="iv@example.ru",
        contact_phone=None,
    )

    assert result.success is True
    # KPP should be absent from request payload — T-API rejects empty KPP.
    payload = handler.last["body"]
    assert "kpp" not in payload["payer"]


async def test_create_invoice_request_body_matches_t_api_schema(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler(
        {
            "invoiceId": "tbk_uuid_xyz",
            "pdfUrl": "https://x/pdf",
            "incomingInvoiceUrl": "https://x/in",
        }
    )
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    result = await provider.create_invoice(
        invoice_number="100500",
        amount=990000,  # 9900.00 RUB in kopecks
        currency="RUB",
        description="Подписка аллоя — Sprout (monthly)",
        payer_name="ООО Тест",
        payer_tax_id="7712345678",
        payer_kpp="770101001",
        contact_email="bills@test.ru",
        contact_phone="+79991234567",
        due_date_days=14,
    )

    assert result.success is True
    assert result.invoice_id == "tbk_uuid_xyz"
    assert result.invoice_number == "100500"
    assert result.pdf_url == "https://x/pdf"
    assert result.incoming_invoice_url == "https://x/in"

    payload = handler.last["body"]
    # Top-level structure
    assert payload["invoiceNumber"] == "100500"
    assert payload["payer"]["name"] == "ООО Тест"
    assert payload["payer"]["inn"] == "7712345678"
    assert payload["payer"]["kpp"] == "770101001"
    # Items: T-API expects items[].price + items[].amount in DECIMAL RUBLES, not kopecks
    assert payload["items"][0]["price"] == 9900.0
    assert payload["items"][0]["amount"] == 9900.0
    assert payload["items"][0]["unit"] == "Шт", "T-API expects capitalized 'Шт' per published example"
    assert payload["items"][0]["vat"] == "None"
    # Contacts: emails only — phone goes to TOP-LEVEL contactPhone, NOT inside contacts[]
    assert payload["contacts"] == [{"email": "bills@test.ru"}]
    assert payload["contactPhone"] == "+79991234567", "T-API schema puts contactPhone at top level (not in contacts[])"
    # URL hit
    assert "v1/invoice/send" in handler.last["url"]
    # Auth header sent on the underlying request
    assert handler.last["headers"]["authorization"] == "Bearer tbk_test_token"


async def test_create_invoice_omits_contact_phone_when_not_provided(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler({"invoiceId": "tbk_x"})
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    await provider.create_invoice(
        invoice_number="1",
        amount=10000,
        currency="RUB",
        description="x",
        payer_name="ООО",
        payer_tax_id="7712345678",
        payer_kpp="770101001",
        contact_email="a@b.ru",
        contact_phone=None,
    )

    payload = handler.last["body"]
    assert "contactPhone" not in payload


async def test_create_invoice_uses_default_account_number_when_configured(monkeypatch, tbank_config, mock_json_handler):
    tbank_config()
    monkeypatch.setattr(
        "src.infrastructure.payments.tbank_business.CONFIG.TBANK_BUSINESS_ACCOUNT_NUMBER",
        "40702810800000012345",
    )
    handler = mock_json_handler({"invoiceId": "inv-1"})
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    await provider.create_invoice(
        invoice_number="1",
        amount=10000,
        currency="RUB",
        description="x",
        payer_name="ООО",
        payer_tax_id="7712345678",
        payer_kpp="770101001",
        contact_email="a@b.ru",
        contact_phone=None,
    )

    payload = handler.last["body"]
    assert payload["accountNumber"] == "40702810800000012345"


async def test_create_invoice_handles_t_api_http_error(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler({"message": "invalid payer.inn"}, status_code=422)
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    result = await provider.create_invoice(
        invoice_number="100",
        amount=10000,
        currency="RUB",
        description="x",
        payer_name="ООО",
        payer_tax_id="7712345678",
        payer_kpp="770101001",
        contact_email="a@b.ru",
        contact_phone=None,
    )

    assert result.success is False
    assert "422" in (result.error or "")


async def test_create_invoice_handles_transport_error(tbank_config):
    tbank_config()

    def handler(_request):
        raise httpx2.ConnectTimeout("simulated connection timeout")

    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    result = await provider.create_invoice(
        invoice_number="100",
        amount=10000,
        currency="RUB",
        description="x",
        payer_name="ООО",
        payer_tax_id="7712345678",
        payer_kpp="770101001",
        contact_email="a@b.ru",
        contact_phone=None,
    )

    assert result.success is False
    assert "timeout" in (result.error or "").lower() or "connect" in (result.error or "").lower()


async def test_get_invoice_status_handles_transport_error(tbank_config):
    tbank_config()

    def handler(_request):
        raise httpx2.ConnectTimeout("simulated connection timeout")

    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_invoice_status("any-id")
    assert event is None


async def test_create_invoice_handles_missing_invoice_id_in_response(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler({})
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    result = await provider.create_invoice(
        invoice_number="100",
        amount=10000,
        currency="RUB",
        description="x",
        payer_name="ООО",
        payer_tax_id="7712345678",
        payer_kpp="770101001",
        contact_email="a@b.ru",
        contact_phone=None,
    )

    assert result.success is False
    assert "invoiceId" in (result.error or "")


async def test_get_invoice_status_paid_maps_to_payment_succeeded(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler({"status": "PAID"})
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_invoice_status("tbk_uuid_abc")

    assert event is not None
    assert event.event_type == WebhookEventType.PAYMENT_SUCCEEDED
    assert event.provider_transaction_id == "tbk_uuid_abc"
    assert event.amount == 0
    assert event.metadata["invoice_id"] == "tbk_uuid_abc"
    assert event.metadata["status"] == "PAID"


async def test_get_invoice_status_submitted_maps_to_payment_authorized(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler({"status": "SUBMITTED"})
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_invoice_status("tbk_uuid_def")

    assert event is not None
    assert event.event_type == WebhookEventType.PAYMENT_AUTHORIZED


async def test_get_invoice_status_unknown_status_returns_unknown_event(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler({"status": "EXPIRED"})
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_invoice_status("tbk_uuid_xxx")

    assert event is not None
    assert event.event_type == "payment.expired"


async def test_get_invoice_status_uses_double_openapi_path(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler({"status": "PAID"})
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    await provider.get_invoice_status("the-uuid")

    assert "/v1/openapi/invoice/the-uuid/info" in handler.last["url"]


@pytest.mark.parametrize(
    "case,config_user,config_pass,header_user,header_pass,malformed_auth",
    [
        ("missing_auth", "wh_user", "wh_pass", None, None, None),
        ("wrong_password", "wh_user", "wh_pass", "wh_user", "wrong_password", None),
        ("wrong_user", "wh_user", "wh_pass", "wrong_user", "wh_pass", None),
        # Safer default: unset creds (pre-launch) reject all traffic even when
        # caller supplies arbitrary credentials.
        ("config_not_set", "", "", "anything", "anything", None),
        ("malformed_base64", "wh_user", "wh_pass", None, None, "Basic !!!not-base64!!!"),
    ],
    ids=lambda v: str(v) if isinstance(v, str) else "",
)
async def test_webhook_rejects_invalid_basic_auth(
    case,
    config_user,
    config_pass,
    header_user,
    header_pass,
    malformed_auth,
    tbank_config,
    basic_auth_header,
):
    tbank_config(webhook_user=config_user, webhook_password=config_pass)
    provider = TBankBusinessProvider()
    body = orjson.dumps({"invoiceId": "u", "status": "PAID"})

    headers: dict[str, str] = {}
    if malformed_auth is not None:
        headers["Authorization"] = malformed_auth
    elif header_user is not None and header_pass is not None:
        headers.update(basic_auth_header(header_user, header_pass))

    assert await provider.verify_webhook(body, headers) is None, f"case={case} should reject"


async def test_webhook_rejects_malformed_json(tbank_config, basic_auth_header):
    tbank_config()
    provider = TBankBusinessProvider()
    body = b"this-is-not-json"

    assert await provider.verify_webhook(body, basic_auth_header("wh_user", "wh_pass")) is None


async def test_webhook_accepts_invoice_paid_event(tbank_config, basic_auth_header):
    tbank_config()
    provider = TBankBusinessProvider()
    body = orjson.dumps({"invoiceId": "3fa85f64-5717-4562-b3fc-2c963f66afa6", "status": "PAID"})

    event = await provider.verify_webhook(body, basic_auth_header("wh_user", "wh_pass"))

    assert event is not None
    assert event.event_type == WebhookEventType.PAYMENT_SUCCEEDED
    assert event.provider_transaction_id == "3fa85f64-5717-4562-b3fc-2c963f66afa6"
    assert event.amount == 0  # webhook payload doesn't carry amount
    assert event.metadata["invoice_id"] == "3fa85f64-5717-4562-b3fc-2c963f66afa6"


async def test_webhook_returns_none_when_invoice_id_missing(tbank_config, basic_auth_header):
    tbank_config()
    provider = TBankBusinessProvider()
    body = orjson.dumps({"status": "PAID"})  # no invoiceId

    assert await provider.verify_webhook(body, basic_auth_header("wh_user", "wh_pass")) is None


async def test_webhook_handles_lowercase_status_defensively(tbank_config, basic_auth_header):
    tbank_config()
    provider = TBankBusinessProvider()
    body = orjson.dumps({"invoiceId": "u", "status": "paid"})

    event = await provider.verify_webhook(body, basic_auth_header("wh_user", "wh_pass"))

    assert event is not None
    assert event.event_type == WebhookEventType.PAYMENT_SUCCEEDED


def test_invoice_result_dataclass_defaults(tbank_config):
    r = InvoiceResult(success=False, error="x")
    assert r.invoice_id is None
    assert r.invoice_number is None
    assert r.pdf_url is None
    assert r.incoming_invoice_url is None


async def test_base_url_reads_from_config_at_request_time(monkeypatch, tbank_config, mock_json_handler):
    tbank_config()
    monkeypatch.setattr(
        "src.infrastructure.payments.tbank_business.CONFIG.TBANK_BUSINESS_BASE_URL",
        "https://sandbox.tbank.ru/openapi/api/",  # trailing slash defensively stripped
    )

    handler = mock_json_handler({"invoiceId": "sb-1"})
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    await provider.create_invoice(
        invoice_number="1",
        amount=10000,
        currency="RUB",
        description="x",
        payer_name="ООО",
        payer_tax_id="7712345678",
        payer_kpp="770101001",
        contact_email="a@b.ru",
        contact_phone=None,
    )

    # URL hits the sandbox host with the trailing slash stripped.
    assert handler.last["url"].startswith("https://sandbox.tbank.ru/openapi/api/v1/invoice/send")


async def test_get_invoice_status_handles_lowercase_status_defensively(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler({"status": "paid"})  # lowercase
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_invoice_status("u")

    assert event is not None
    assert event.event_type == WebhookEventType.PAYMENT_SUCCEEDED


async def test_create_sbp_qr_success_returns_deeplink(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler({"qrId": "sbp_uuid_xyz", "payload": "https://qr.nspk.ru/AS123XYZ"})
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    result = await provider.create_sbp_qr_link(
        amount=990000,
        purpose="Оплата подписки аллоя, № 100500",
    )

    assert result.success is True
    assert result.qr_id == "sbp_uuid_xyz"
    assert result.deeplink == "https://qr.nspk.ru/AS123XYZ"

    # Request payload — T-API takes decimal rubles in `sum`.
    body = handler.last["body"]
    assert body["sum"] == 9900.0
    assert "Оплата подписки аллоя" in body["purpose"]
    assert body["ttl"] == 1  # default
    assert "/v1/b2b/qr/onetime" in handler.last["url"]


async def test_create_sbp_qr_rejects_zero_amount(tbank_config):
    tbank_config()
    provider = TBankBusinessProvider()
    result = await provider.create_sbp_qr_link(amount=0, purpose="x")
    assert result.success is False
    assert "amount" in (result.error or "").lower()


async def test_create_sbp_qr_truncates_purpose_to_t_api_limit(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler({"qrId": "x", "payload": "https://x"})
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    long_purpose = "ы" * 300  # 300 Cyrillic chars
    result = await provider.create_sbp_qr_link(amount=1000, purpose=long_purpose)

    assert result.success is False  # >210 chars rejected at validation
    assert "≤ 210" in (result.error or "")


async def test_create_sbp_qr_handles_missing_qr_id_in_response(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler({"payload": "https://x"})  # no qrId
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    result = await provider.create_sbp_qr_link(amount=1000, purpose="x")
    assert result.success is False
    assert "qrId" in (result.error or "")


async def test_webhook_dispatches_invoice_event_when_invoice_id_present(tbank_config, basic_auth_header):
    tbank_config()
    provider = TBankBusinessProvider()
    body = orjson.dumps({"invoiceId": "inv-uuid", "status": "PAID"})

    event = await provider.verify_webhook(body, basic_auth_header("wh_user", "wh_pass"))

    assert event is not None
    assert event.event_type == WebhookEventType.PAYMENT_SUCCEEDED
    assert event.provider_transaction_id == "inv-uuid"
    assert event.metadata["channel"] == "invoice"


async def test_webhook_dispatches_sbp_event_when_qr_id_present(tbank_config, basic_auth_header):
    tbank_config()
    provider = TBankBusinessProvider()
    body = orjson.dumps({"qrId": "qr-uuid", "status": "PAID"})

    event = await provider.verify_webhook(body, basic_auth_header("wh_user", "wh_pass"))

    assert event is not None
    assert event.event_type == WebhookEventType.PAYMENT_SUCCEEDED
    assert event.provider_transaction_id == "qr-uuid"
    assert event.metadata["channel"] == "sbp_b2b"


@pytest.mark.parametrize(
    "status,expected_event",
    [
        ("PAID", WebhookEventType.PAYMENT_SUCCEEDED),
        ("CANCELLED", WebhookEventType.PAYMENT_FAILED),
        ("EXPIRED", WebhookEventType.PAYMENT_FAILED),
    ],
)
async def test_sbp_webhook_terminal_status_mapping(status, expected_event, tbank_config, basic_auth_header):
    tbank_config()
    provider = TBankBusinessProvider()
    body = orjson.dumps({"qrId": "qr-uuid", "status": status})

    event = await provider.verify_webhook(body, basic_auth_header("wh_user", "wh_pass"))

    assert event is not None
    assert event.event_type == expected_event


async def test_webhook_rejects_when_neither_invoice_nor_qr_id_present(tbank_config, basic_auth_header):
    tbank_config()
    provider = TBankBusinessProvider()
    body = orjson.dumps({"status": "PAID", "amount": 1000})  # no id

    assert await provider.verify_webhook(body, basic_auth_header("wh_user", "wh_pass")) is None


async def test_sbp_poll_uses_the_b2b_qr_info_endpoint_and_its_own_vocabulary(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler({"qrId": "qr-uuid", "status": "Paid"})
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_sbp_status("qr-uuid")

    assert "/b2b/qr/qr-uuid/info" in handler.last["url"], handler.last["url"]
    assert event is not None
    assert event.event_type == WebhookEventType.PAYMENT_SUCCEEDED


async def test_a_polled_invoice_reports_executed_not_the_webhook_word(tbank_config, mock_json_handler):
    tbank_config()
    handler = mock_json_handler({"status": "EXECUTED"})
    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_invoice_status("inv-uuid")

    assert event is not None
    assert event.event_type == WebhookEventType.PAYMENT_SUCCEEDED
