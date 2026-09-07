import time

import httpx2
import jwt as jwt_lib
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from src.enums.billing import PaymentProviderEnum
from src.infrastructure.payments import tochka_business
from src.infrastructure.payments.base import WebhookEventType
from src.infrastructure.payments.factory import create_payment_provider
from src.infrastructure.payments.tochka_business import TochkaBusinessProvider, _extract_invoice_number


def _generate_rsa_keypair() -> tuple[str, str]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    return private_pem, public_pem


def _patch_public_key(monkeypatch, public_pem: str) -> None:
    key_obj = serialization.load_pem_public_key(public_pem.encode())
    monkeypatch.setattr(
        "src.infrastructure.payments.tochka_business.PUBLIC_KEY_CACHE",
        {"key": key_obj, "fetched_at": time.monotonic()},
    )


def test_factory_creates_tochka_business_provider():
    provider = create_payment_provider(PaymentProviderEnum.TOCHKA_BUSINESS)
    assert isinstance(provider, TochkaBusinessProvider)


async def test_create_invoice_builds_correct_request_body(tochka_config, mock_json_handler):
    tochka_config()
    handler = mock_json_handler({"Data": {"documentId": "doc-uuid-123"}, "Links": {}, "Meta": {}})
    provider = TochkaBusinessProvider(transport=httpx2.MockTransport(handler))

    result = await provider.create_invoice(
        invoice_number="1762800000123",
        amount=125_000,  # 1250 RUB in kopecks
        currency="RUB",
        description="Подписка alloya Pro (monthly)",
        payer_name="ООО Тест",
        payer_tax_id="7712345678",
        payer_kpp="770101001",
        contact_email="acc@test.ru",
        contact_phone="+71234567890",
        due_date_days=14,
    )

    assert result.success
    # invoice_id MUST equal invoice_number (the webhook join key for Tochka).
    assert result.invoice_id == "1762800000123"
    assert result.metadata == {"document_id": "doc-uuid-123"}
    # PDF URL intentionally absent — Tochka doesn't host one.
    assert result.pdf_url is None

    body = handler.last["body"]
    data = body["Data"]
    assert data["accountId"] == "40817810802000000008/044525104"
    assert data["customerCode"] == "300000092"

    second_side = data["SecondSide"]
    assert second_side["taxCode"] == "7712345678"
    assert second_side["type"] == "company"  # 10-digit ИНН → юрлицо
    assert second_side["kpp"] == "770101001"

    invoice = data["Content"]["Invoice"]
    assert invoice["number"] == "1762800000123"
    assert invoice["totalAmount"] == 1250.0  # rubles, decimal
    position = invoice["Positions"][0]
    assert position["unitCode"] == "усл.ед."  # trailing dot enforced by Tochka
    assert position["ndsKind"] == "without_nds"
    assert position["price"] == 1250.0
    # Comment embeds our invoice_number for the webhook correlation path.
    assert "1762800000123" in invoice["comment"]

    headers = handler.last["headers"]
    assert headers["authorization"] == "Bearer tochka_test_token"
    assert headers["customercode"] == "300000092"


async def test_create_invoice_uses_ip_type_for_12_digit_inn(tochka_config, mock_json_handler):
    tochka_config()
    handler = mock_json_handler({"Data": {"documentId": "doc-x"}, "Links": {}, "Meta": {}})
    provider = TochkaBusinessProvider(transport=httpx2.MockTransport(handler))

    await provider.create_invoice(
        invoice_number="2",
        amount=100_000,
        currency="RUB",
        description="x",
        payer_name="ИП Иванов",
        payer_tax_id="660000000000",  # 12 digits
        payer_kpp=None,
        contact_email="ip@test.ru",
        contact_phone=None,
        due_date_days=14,
    )

    second_side = handler.last["body"]["Data"]["SecondSide"]
    assert second_side["type"] == "ip"
    assert "kpp" not in second_side


async def test_create_invoice_rejects_non_rub_currency(tochka_config):
    tochka_config()
    provider = TochkaBusinessProvider()
    result = await provider.create_invoice(
        invoice_number="1",
        amount=10000,
        currency="USD",
        description="x",
        payer_name="x",
        payer_tax_id="7712345678",
        payer_kpp=None,
        contact_email="x@x.x",
        contact_phone=None,
    )
    assert not result.success
    assert "RUB" in result.error


async def test_create_invoice_rejects_invalid_inn(tochka_config):
    tochka_config()
    provider = TochkaBusinessProvider()
    result = await provider.create_invoice(
        invoice_number="1",
        amount=10000,
        currency="RUB",
        description="x",
        payer_name="x",
        payer_tax_id="123",  # too short
        payer_kpp=None,
        contact_email="x@x.x",
        contact_phone=None,
    )
    assert not result.success
    assert "10 or 12 digits" in result.error


async def test_create_invoice_handles_http_error(tochka_config, mock_json_handler):
    tochka_config()
    handler = mock_json_handler({"Errors": [{"Code": "bad-account"}]}, status_code=400)
    provider = TochkaBusinessProvider(transport=httpx2.MockTransport(handler))

    result = await provider.create_invoice(
        invoice_number="1",
        amount=10000,
        currency="RUB",
        description="x",
        payer_name="x",
        payer_tax_id="7712345678",
        payer_kpp=None,
        contact_email="x@x.x",
        contact_phone=None,
    )
    assert not result.success
    assert "Tochka HTTP 400" in result.error


async def test_create_invoice_handles_missing_document_id_in_response(tochka_config, mock_json_handler):
    tochka_config()
    handler = mock_json_handler({"Data": {}, "Links": {}, "Meta": {}})
    provider = TochkaBusinessProvider(transport=httpx2.MockTransport(handler))

    result = await provider.create_invoice(
        invoice_number="1",
        amount=10000,
        currency="RUB",
        description="x",
        payer_name="x",
        payer_tax_id="7712345678",
        payer_kpp=None,
        contact_email="x@x.x",
        contact_phone=None,
    )
    assert not result.success
    assert "missing documentId" in result.error


async def test_sbp_qr_builds_correct_request_body(tochka_config, mock_json_handler):
    tochka_config()
    handler = mock_json_handler(
        {
            "Data": {
                "payload": "https://qr.nspk.ru/AS1000670?type=01&bank=100000000001&sum=10000&cur=RUB",
                "qrcId": "AS000000000000000000000000000001",
            },
            "Links": {},
            "Meta": {},
        }
    )
    provider = TochkaBusinessProvider(transport=httpx2.MockTransport(handler))

    result = await provider.create_sbp_qr_link(
        amount=1_250_00,  # 1250 RUB in kopecks
        purpose="Оплата подписки аллоя — Pro (monthly)",
        ttl_days=1,
    )
    assert result.success
    assert result.qr_id == "AS000000000000000000000000000001"
    assert result.deeplink.startswith("https://qr.nspk.ru/")

    url = handler.last["url"]
    # Path: /sbp/v1.0/b2b-qr-code/merchant/{merchantId}/{accountId}
    assert "/sbp/v1.0/b2b-qr-code/merchant/MF0000000001/40817810802000000008/044525104" in url

    body = handler.last["body"]["Data"]
    assert body["amount"] == 1_250_00  # integer kopecks, NOT decimal rubles
    assert body["ttl"] == 1440  # 1 day = 1440 minutes
    assert body["paymentPurpose"].startswith("Оплата подписки")
    assert body["takeTax"] is False


async def test_sbp_qr_rejects_zero_amount(tochka_config):
    tochka_config()
    provider = TochkaBusinessProvider()
    result = await provider.create_sbp_qr_link(amount=0, purpose="x")
    assert not result.success
    assert "amount must be > 0" in result.error


async def test_sbp_qr_rejects_amount_over_cap(tochka_config):
    tochka_config()
    provider = TochkaBusinessProvider()
    result = await provider.create_sbp_qr_link(amount=100_000_001, purpose="x")
    assert not result.success
    assert "exceeds Tochka SBP B2B cap" in result.error


async def test_sbp_qr_rejects_missing_merchant_id(tochka_config):
    tochka_config(merchant_id="")
    provider = TochkaBusinessProvider()
    result = await provider.create_sbp_qr_link(amount=10000, purpose="x")
    assert not result.success
    assert "MERCHANT_ID" in result.error


async def test_get_invoice_status_maps_paid(tochka_config, mock_json_handler):
    tochka_config()
    handler = mock_json_handler({"Data": {"paymentStatus": "payment_paid"}, "Links": {}, "Meta": {}})
    provider = TochkaBusinessProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_invoice_status("doc-uuid-123")
    assert event is not None
    assert event.event_type == WebhookEventType.PAYMENT_SUCCEEDED
    assert event.provider_transaction_id == "doc-uuid-123"


async def test_get_invoice_status_maps_expired_to_failed(tochka_config, mock_json_handler):
    tochka_config()
    handler = mock_json_handler({"Data": {"paymentStatus": "payment_expired"}, "Links": {}, "Meta": {}})
    provider = TochkaBusinessProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_invoice_status("doc-x")
    assert event.event_type == WebhookEventType.PAYMENT_FAILED


async def test_get_invoice_status_maps_waiting_to_authorized(tochka_config, mock_json_handler):
    tochka_config()
    handler = mock_json_handler({"Data": {"paymentStatus": "payment_waiting"}, "Links": {}, "Meta": {}})
    provider = TochkaBusinessProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_invoice_status("doc-x")
    assert event.event_type == WebhookEventType.PAYMENT_AUTHORIZED


async def test_get_invoice_status_returns_none_on_transport_error(tochka_config):
    tochka_config()

    def boom(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("network down")

    provider = TochkaBusinessProvider(transport=httpx2.MockTransport(boom))
    event = await provider.get_invoice_status("doc-x")
    assert event is None


async def test_verify_webhook_rejects_empty_body(monkeypatch, tochka_config):
    tochka_config()
    _, public_pem = _generate_rsa_keypair()
    _patch_public_key(monkeypatch, public_pem)
    provider = TochkaBusinessProvider()
    assert await provider.verify_webhook(b"", {}) is None


async def test_verify_webhook_rejects_invalid_signature(monkeypatch, tochka_config):
    tochka_config()
    _, public_pem = _generate_rsa_keypair()
    _patch_public_key(monkeypatch, public_pem)

    # Sign with a DIFFERENT key — signature won't verify against the cached public.
    other_private, _ = _generate_rsa_keypair()
    token = jwt_lib.encode({"webhookType": "incomingPayment", "amount": "100", "purpose": "x"}, other_private, "RS256")
    provider = TochkaBusinessProvider()
    assert await provider.verify_webhook(token.encode(), {}) is None


async def test_verify_webhook_incoming_payment_extracts_invoice_number(monkeypatch, tochka_config):
    tochka_config()
    private_pem, public_pem = _generate_rsa_keypair()
    _patch_public_key(monkeypatch, public_pem)

    token = jwt_lib.encode(
        {
            "webhookType": "incomingPayment",
            "SideRecipient": {
                "amount": "1250.00",
                "currency": "RUB",
                "account": "40817810802000000008",
                "bankCode": "044525104",
            },
            "purpose": "Оплата по счёту № 1762800000123. Без НДС.",
            "paymentId": "pmt-9999",
            "customerCode": "300000092",
            "payerTaxCode": "7712345678",
        },
        private_pem,
        algorithm="RS256",
    )
    provider = TochkaBusinessProvider()
    event = await provider.verify_webhook(token.encode(), {})

    assert event is not None
    assert event.event_type == WebhookEventType.PAYMENT_SUCCEEDED
    # provider_transaction_id = invoice_number parsed from purpose.
    assert event.provider_transaction_id == "1762800000123"
    assert event.amount == 125000  # 1250 rubles → kopecks
    assert event.metadata["provider_receipt_id"] == "pmt-9999"
    assert "payment_id" not in event.metadata
    assert event.metadata["channel"] == "wire"


async def test_verify_webhook_incoming_payment_returns_none_without_invoice_number(monkeypatch, tochka_config):
    tochka_config()
    private_pem, public_pem = _generate_rsa_keypair()
    _patch_public_key(monkeypatch, public_pem)

    token = jwt_lib.encode(
        {
            "webhookType": "incomingPayment",
            "SideRecipient": {
                "amount": "1250.00",
                "currency": "RUB",
                "account": "40817810802000000008",
                "bankCode": "044525104",
            },
            "purpose": "Payment for invoice",  # no 13-digit ref
            "paymentId": "pmt-1",
            "customerCode": "300000092",
        },
        private_pem,
        algorithm="RS256",
    )
    provider = TochkaBusinessProvider()
    assert await provider.verify_webhook(token.encode(), {}) is None


async def test_verify_webhook_sbp_b2b_uses_qrc_id_as_join_key(monkeypatch, tochka_config):
    tochka_config()
    private_pem, public_pem = _generate_rsa_keypair()
    _patch_public_key(monkeypatch, public_pem)

    token = jwt_lib.encode(
        {
            "webhookType": "incomingSbpB2BPayment",
            "amount": "1250.00",  # decimal-string rubles
            "qrcId": "AS000000000000000000000000000001",
            "purpose": "Оплата по счёту № 1762800000123. Без НДС.",
            "customerCode": "300000092",
        },
        private_pem,
        algorithm="RS256",
    )
    provider = TochkaBusinessProvider()
    event = await provider.verify_webhook(token.encode(), {})

    assert event is not None
    assert event.event_type == WebhookEventType.PAYMENT_SUCCEEDED
    assert event.provider_transaction_id == "AS000000000000000000000000000001"
    assert event.amount == 125000  # 1250 rubles → kopecks
    assert event.metadata["channel"] == "sbp_b2b"


async def test_verify_webhook_ignores_c2b_sbp(monkeypatch, tochka_config):
    tochka_config()
    private_pem, public_pem = _generate_rsa_keypair()
    _patch_public_key(monkeypatch, public_pem)

    token = jwt_lib.encode(
        {"webhookType": "incomingSbpPayment", "amount": "100", "qrcId": "Q"},
        private_pem,
        algorithm="RS256",
    )
    provider = TochkaBusinessProvider()
    assert await provider.verify_webhook(token.encode(), {}) is None


async def test_verify_webhook_ignores_unknown_type(monkeypatch, tochka_config):
    tochka_config()
    private_pem, public_pem = _generate_rsa_keypair()
    _patch_public_key(monkeypatch, public_pem)

    token = jwt_lib.encode({"webhookType": "outgoingPayment", "amount": "100"}, private_pem, algorithm="RS256")
    provider = TochkaBusinessProvider()
    assert await provider.verify_webhook(token.encode(), {}) is None


def test_extract_invoice_number_finds_13_digit_ref():
    assert _extract_invoice_number("Оплата по счёту № 1762800000123") == "1762800000123"
    assert _extract_invoice_number("платёж 9999999999999 за услуги") == "9999999999999"


def test_extract_invoice_number_returns_none_when_absent():
    assert _extract_invoice_number("Оплата по договору № 42") is None
    assert _extract_invoice_number("") is None
    assert _extract_invoice_number(None) is None


def test_extract_invoice_number_ignores_other_digit_counts():
    assert _extract_invoice_number("ИНН 660000000000") is None
    assert _extract_invoice_number("ref 12345678901234") is None


def test_wire_receipt_uses_recipient_currency_and_amount_not_payer_or_flat_amount():
    event = tochka_business._wire_payment_event(
        {
            "paymentId": "bank-receipt-1",
            "purpose": "Оплата по счёту № 1762800000123",
            "SideRecipient": {"amount": "1234.56", "currency": "RUB"},
            "SidePayer": {"amount": "17.00", "currency": "USD"},
            "amount": "999.99",
            "currency": "USD",
        }
    )
    assert event.amount == 123456
    assert event.currency == "RUB"
    assert event.provider_transaction_id == "1762800000123"
    assert event.metadata["provider_receipt_id"] == "bank-receipt-1"
    assert "payment_id" not in event.metadata


@pytest.mark.parametrize(
    "amount,minor",
    [
        ("0.01", 1),
        ("40.0", 4000),
        ("1250.00", 125000),
        ("90071992547409.91", 9007199254740991),
    ],
)
def test_wire_receipt_amount_preserves_decimal_minor_units(amount, minor):
    event = tochka_business._wire_payment_event(
        {
            "paymentId": "bank-receipt-1",
            "purpose": "Оплата по счёту № 1762800000123",
            "SideRecipient": {"amount": amount, "currency": "RUB"},
        }
    )
    assert event is not None and event.amount == minor


@pytest.mark.parametrize(
    "amount",
    [
        None,
        "",
        "bad",
        "NaN",
        "Infinity",
        "-1",
        "0",
        "0.001",
        "1.00000000000000000000000000001",
        True,
        {},
        "1e100000000",
    ],
)
def test_wire_receipt_invalid_amount_never_becomes_unknown_amount_success(amount):
    event = tochka_business._wire_payment_event(
        {
            "paymentId": "bank-receipt-1",
            "purpose": "Оплата по счёту № 1762800000123",
            "SideRecipient": {"amount": amount, "currency": "RUB"},
        }
    )
    assert event is None


@pytest.mark.parametrize("recipient", [None, [], {}, {"amount": "100"}, {"amount": "100", "currency": None}])
def test_wire_receipt_missing_recipient_fields_do_not_fall_back_to_flat_guesses(recipient):
    event = tochka_business._wire_payment_event(
        {
            "paymentId": "bank-receipt-1",
            "purpose": "Оплата по счёту № 1762800000123",
            "SideRecipient": recipient,
            "amount": "100",
            "currency": "RUB",
        }
    )
    assert event is None


@pytest.mark.parametrize("receipt_id", [None, "", " ", 123])
def test_wire_receipt_requires_a_bank_identity(receipt_id):
    event = tochka_business._wire_payment_event(
        {
            "paymentId": receipt_id,
            "purpose": "Оплата по счёту № 1762800000123",
            "SideRecipient": {"amount": "100", "currency": "RUB"},
        }
    )
    assert event is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("customerCode", "another-customer"),
        ("customerCode", None),
        ("account", "another-account"),
        ("account", None),
        ("bankCode", "another-bank"),
        ("bankCode", None),
    ],
)
async def test_signed_wire_receipt_cannot_cross_recipient_boundary(monkeypatch, field, value):
    monkeypatch.setattr(tochka_business.CONFIG, "TOCHKA_BUSINESS_CUSTOMER_CODE", "300000092")
    monkeypatch.setattr(tochka_business.CONFIG, "TOCHKA_BUSINESS_ACCOUNT_NUMBER", "40817810802000000008")
    monkeypatch.setattr(tochka_business.CONFIG, "TOCHKA_BUSINESS_BIC", "044525104")
    private_pem, public_pem = _generate_rsa_keypair()
    _patch_public_key(monkeypatch, public_pem)
    payload = {
        "webhookType": "incomingPayment",
        "customerCode": "300000092",
        "paymentId": "bank-receipt-1",
        "purpose": "Оплата по счёту № 1762800000123",
        "SideRecipient": {
            "amount": "1234.56",
            "currency": "RUB",
            "account": "40817810802000000008",
            "bankCode": "044525104",
        },
    }
    provider = TochkaBusinessProvider()
    token = jwt_lib.encode(payload, private_pem, algorithm="RS256")
    accepted = await provider.verify_webhook(token.encode(), {})
    assert accepted.amount == 123456
    assert accepted.metadata["provider_receipt_id"] == "bank-receipt-1"

    target = payload if field == "customerCode" else payload["SideRecipient"]
    target[field] = value
    token = jwt_lib.encode(payload, private_pem, algorithm="RS256")
    assert await provider.verify_webhook(token.encode(), {}) is None


async def test_public_key_parser_handles_real_tochka_jwk_format(monkeypatch):
    # JWK shape verified against the actual live endpoint.
    real_jwk_body = (
        '{"kty":"RSA","e":"AQAB","n":"rwm77av7GIttq-JF1itEgLCGEZW_zz16RlUQVYlLbJtyRSu61fCec_rroP6'
        "PxjXU2uLzUOaGaLgAPeUZAJrGuVp9nryKgbZceHckdHDYgJd9TsdJ1MYUsXaOb9joN9vmsCscBx1lwSlFQyNQsHU"
        "srjuDk-opf6RCuazRQ9gkoDCX70HV8WBMFoVm-YWQKJHZEaIQxg_DU4gMFyKRkDGKsYKA0POL-UgWA1qkg6nHY5"
        "BOMKaqxbc5ky87muWB5nNk4mfmsckyFv9j1gBiXLKekA_y4UwG2o1pbOLpJS3bP_c95rm4M9ZBmGXqfOQhbjz8z"
        "-s9C11i-jmOQ2ByohS-ST3E5sqBzIsxxrxyQDTw--bZNhzpbciyYW4GfkkqyeYoOPd_84jPTBDKQXssvj8ZOj2X"
        'boS77tvEO1n1WlwUzh8HPCJod5_fEgSXuozpJtOggXBv0C2ps7yXlDZf-7Jar0UYc_NJEHJF-xShlqd6Q3sVL02PhSCM-ibn9DN9BKmD"}'
    )

    monkeypatch.setattr(tochka_business, "PUBLIC_KEY_CACHE", {"key": None, "fetched_at": 0.0})

    class _FakeResponse:
        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            pass

    class _FakeAsyncClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            return _FakeResponse(real_jwk_body)

    monkeypatch.setattr(httpx2, "AsyncClient", _FakeAsyncClient)

    key = await tochka_business._fetch_public_key()
    # Must be a usable RSA public key object, not a string.
    assert key is not None
    assert not isinstance(key, str)
    assert isinstance(key, rsa.RSAPublicKey)


async def test_a_b2b_qr_is_never_polled_against_an_endpoint_tochka_does_not_publish(tochka_config, mock_json_handler):
    tochka_config()
    handler = mock_json_handler({"Data": {}, "Links": {}, "Meta": {}})
    provider = TochkaBusinessProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_sbp_status("qrc-abc-123")

    assert event is None
    assert not handler.last
