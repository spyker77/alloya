import base64
import hashlib
import hmac
from base64 import b64encode
from collections.abc import Callable

import httpx
import orjson
import pytest

from src.enums.billing import PaymentProviderEnum
from src.infrastructure.payments import WebhookEvent, create_payment_provider, parse_int_or_none
from src.infrastructure.payments.bepaid import BePaidProvider
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider


def _make_signed_headers(body: bytes, api_secret: str) -> dict[str, str]:
    digest = hmac.new(api_secret.encode(), body, hashlib.sha256).digest()
    return {"Content-HMAC": b64encode(digest).decode()}


def _basic_auth_header(shop_id: str, secret: str) -> dict[str, str]:
    creds = base64.b64encode(f"{shop_id}:{secret}".encode()).decode()
    return {"Authorization": f"Basic {creds}"}


def _cp_config(monkeypatch) -> None:
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_PUBLIC_ID", "pk_test")
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "sk_test")


def _bp_config(monkeypatch) -> None:
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.ENVIRONMENT", "test")


def _json_handler(response_json: dict, status_code: int = 200) -> Callable[[httpx.Request], httpx.Response]:
    # Capture the most recent request so tests can assert on what was sent.
    last: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        last["request"] = request
        last["body"] = orjson.loads(request.content) if request.content else None
        return httpx.Response(status_code, json=response_json)

    handler.last = last  # type: ignore[attr-defined]
    return handler


def _raising_handler(exc: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise exc

    return handler


def test_factory_create_cloudpayments():
    provider = create_payment_provider(PaymentProviderEnum.CLOUDPAYMENTS)
    assert isinstance(provider, CloudPaymentsProvider)


def test_factory_create_bepaid():
    provider = create_payment_provider(PaymentProviderEnum.BEPAID)
    assert isinstance(provider, BePaidProvider)


def test_factory_bank_transfer_has_no_provider_integration():
    # BANK_TRANSFER is a manual flow — no automated provider is wired up.
    with pytest.raises(ValueError, match="Bank transfer"):
        create_payment_provider(PaymentProviderEnum.BANK_TRANSFER)


def test_factory_provider_name_property():
    cp = CloudPaymentsProvider()
    assert cp.provider_name == "cloudpayments"

    bp = BePaidProvider()
    assert bp.provider_name == "bepaid"


def test_cp_webhook_verify_valid(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = orjson.dumps(
        {
            "TransactionId": 12345,
            "Amount": 150.00,
            "Currency": "RUB",
            "Status": "Completed",
            "InvoiceId": "order-123",
            "CardLastFour": "4242",
            "CardType": "Visa",
            "CardExpMonth": "12",
            "CardExpYear": "2027",
            "Token": "ct_recurring_abc",
            "JsonData": '{"workspace_id":"ws-1","plan_id":"plan-1","payment_id":"pay-1"}',
        }
    )
    headers = _make_signed_headers(body, "test-secret")
    event = provider.verify_webhook(body, headers)

    assert event is not None
    assert event.event_type == "payment.succeeded"
    assert event.provider_transaction_id == "12345"
    assert event.amount == 15000  # 150.00 * 100
    assert event.currency == "RUB"
    assert event.card_last_four == "4242"
    assert event.card_brand == "Visa"
    assert event.card_expiry_month == 12
    assert event.card_expiry_year == 2027
    assert event.token == "ct_recurring_abc"
    assert event.metadata["workspace_id"] == "ws-1"
    assert event.metadata["plan_id"] == "plan-1"


def test_cp_webhook_verify_invalid_hmac(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = orjson.dumps({"TransactionId": 1, "Status": "Completed", "Amount": 10})
    headers = {"Content-HMAC": "invalid-hmac-value"}

    event = provider.verify_webhook(body, headers)
    assert event is None


def test_cp_webhook_verify_missing_hmac_header(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = orjson.dumps({"TransactionId": 1})

    event = provider.verify_webhook(body, {})
    assert event is None


def test_cp_webhook_verify_invalid_json(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = b"not-json"
    headers = _make_signed_headers(body, "test-secret")

    event = provider.verify_webhook(body, headers)
    assert event is None


def test_cp_webhook_parse_declined_status(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = orjson.dumps({"TransactionId": 999, "Amount": 50.00, "Currency": "EUR", "Status": "Declined"})
    headers = _make_signed_headers(body, "test-secret")

    event = provider.verify_webhook(body, headers)
    assert event is not None
    assert event.event_type == "payment.failed"
    assert event.amount == 5000


def test_cp_webhook_parse_authorized_status(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = orjson.dumps({"TransactionId": 555, "Amount": 99.99, "Currency": "USD", "Status": "Authorized"})
    headers = _make_signed_headers(body, "test-secret")

    event = provider.verify_webhook(body, headers)
    assert event is not None
    assert event.event_type == "payment.authorized"
    assert event.amount == 9999


def test_cp_webhook_parse_json_data_as_dict(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = orjson.dumps(
        {
            "TransactionId": 1,
            "Amount": 10,
            "Currency": "RUB",
            "Status": "Completed",
            "JsonData": {"key": "value"},
        }
    )
    headers = _make_signed_headers(body, "test-secret")

    event = provider.verify_webhook(body, headers)
    assert event is not None
    assert event.metadata == {"key": "value"}


def test_cp_webhook_parse_missing_optional_fields(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = orjson.dumps({"TransactionId": 1, "Amount": 0, "Currency": "RUB", "Status": "Completed"})
    headers = _make_signed_headers(body, "test-secret")

    event = provider.verify_webhook(body, headers)
    assert event is not None
    assert event.card_last_four is None
    assert event.token is None
    assert event.metadata == {}


def test_bp_webhook_verify_valid(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-123")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-abc")

    provider = BePaidProvider()
    body = orjson.dumps(
        {
            "transaction": {
                "uid": "txn-abc-123",
                "status": "successful",
                "type": "payment",
                "amount": 5000,
                "currency": "BYN",
                "tracking_id": "pay-uuid-here",
                "credit_card": {
                    "token": "bpt_recurring_xyz",
                    "last_4": "1234",
                    "brand": "mastercard",
                    "exp_month": 6,
                    "exp_year": 2028,
                },
            },
        }
    )

    event = provider.verify_webhook(body, _basic_auth_header("shop-123", "secret-abc"))
    assert event is not None
    assert event.event_type == "payment.succeeded"
    assert event.provider_transaction_id == "txn-abc-123"
    assert event.amount == 5000
    assert event.currency == "BYN"
    assert event.card_last_four == "1234"
    assert event.card_brand == "mastercard"
    assert event.card_expiry_month == 6
    assert event.card_expiry_year == 2028
    assert event.token == "bpt_recurring_xyz"
    assert event.metadata["tracking_id"] == "pay-uuid-here"


def test_bp_webhook_verify_wrong_credentials(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-123")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-abc")

    provider = BePaidProvider()
    body = orjson.dumps({"transaction": {"status": "successful", "type": "payment"}})

    event = provider.verify_webhook(body, _basic_auth_header("wrong-shop", "wrong-secret"))
    assert event is None


def test_bp_webhook_verify_missing_auth_header(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-123")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-abc")

    provider = BePaidProvider()
    body = orjson.dumps({"transaction": {"status": "successful", "type": "payment"}})

    event = provider.verify_webhook(body, {})
    assert event is None


def test_bp_webhook_verify_invalid_json(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-123")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-abc")

    provider = BePaidProvider()
    event = provider.verify_webhook(b"not-json", _basic_auth_header("shop-123", "secret-abc"))
    assert event is None


def test_bp_webhook_parse_failed_payment(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-123")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-abc")

    provider = BePaidProvider()
    body = orjson.dumps(
        {
            "transaction": {
                "uid": "txn-fail-1",
                "status": "failed",
                "type": "payment",
                "amount": 3000,
                "currency": "BYN",
            },
        }
    )

    event = provider.verify_webhook(body, _basic_auth_header("shop-123", "secret-abc"))
    assert event is not None
    assert event.event_type == "payment.failed"


def test_bp_webhook_parse_refund(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-123")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-abc")

    provider = BePaidProvider()
    body = orjson.dumps(
        {
            "transaction": {
                "uid": "txn-refund-1",
                "status": "successful",
                "type": "refund",
                "amount": 1500,
                "currency": "BYN",
            },
        }
    )

    event = provider.verify_webhook(body, _basic_auth_header("shop-123", "secret-abc"))
    assert event is not None
    assert event.event_type == "refund.succeeded"
    assert event.amount == 1500


def test_bp_webhook_parse_missing_card_info(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-123")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-abc")

    provider = BePaidProvider()
    body = orjson.dumps(
        {
            "transaction": {
                "uid": "txn-no-card",
                "status": "successful",
                "type": "payment",
                "amount": 1000,
                "currency": "EUR",
            },
        }
    )

    event = provider.verify_webhook(body, _basic_auth_header("shop-123", "secret-abc"))
    assert event is not None
    assert event.card_last_four is None
    assert event.card_brand is None
    assert event.token is None


def test_webhook_event_default_metadata():
    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-1",
        amount=1000,
        currency="EUR",
    )
    assert event.metadata == {}
    assert event.token is None


def test_webhook_event_frozen_dataclass():
    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-1",
        amount=1000,
        currency="EUR",
    )
    with pytest.raises(AttributeError):
        event.amount = 999


def test_parse_int_or_none():
    assert parse_int_or_none(42) == 42
    assert parse_int_or_none("12") == 12
    assert parse_int_or_none(0) == 0
    assert parse_int_or_none(None) is None
    assert parse_int_or_none("abc") is None  # ValueError
    assert parse_int_or_none([]) is None  # TypeError


async def test_cp_http_create_checkout_success(monkeypatch):
    _cp_config(monkeypatch)
    handler = _json_handler(
        {"Success": True, "Model": {"Id": "inv-123", "Url": "https://pay.cloudpayments.ru/inv-123"}}
    )
    provider = CloudPaymentsProvider(transport=httpx.MockTransport(handler))

    result = await provider.create_checkout(
        amount=10000,
        currency="RUB",
        order_id="order-1",
        description="Test payment",
        customer_email="test@example.com",
        success_url="https://example.com/success",
        fail_url="https://example.com/fail",
        notification_url="https://example.com/webhook",
    )

    assert result.success is True
    assert result.checkout_token == "inv-123"
    assert result.redirect_url == "https://pay.cloudpayments.ru/inv-123"
    assert result.provider_payment_id == "inv-123"

    request = handler.last["request"]
    assert request.url.path == "/orders/create"
    # Basic auth is encoded by httpx and must appear on the wire.
    assert request.headers["authorization"].startswith("Basic ")

    body = handler.last["body"]
    assert body["Amount"] == 100.00  # 10000 / 100
    assert body["Currency"] == "RUB"
    assert body["Email"] == "test@example.com"
    assert body["InvoiceId"] == "order-1"


async def test_cp_http_create_checkout_with_metadata(monkeypatch):
    _cp_config(monkeypatch)
    handler = _json_handler({"Success": True, "Model": {"Id": "inv-456"}})
    provider = CloudPaymentsProvider(transport=httpx.MockTransport(handler))

    result = await provider.create_checkout(
        amount=5000,
        currency="RUB",
        order_id="order-2",
        description="Test",
        customer_email="test@example.com",
        success_url="https://example.com/ok",
        fail_url="https://example.com/fail",
        notification_url="https://example.com/webhook",
        metadata={"plan_id": "plan-abc"},
    )

    assert result.success is True
    assert "JsonData" in handler.last["body"]


async def test_cp_http_create_checkout_api_failure(monkeypatch):
    _cp_config(monkeypatch)
    handler = _json_handler({"Success": False, "Message": "Invalid currency"})
    provider = CloudPaymentsProvider(transport=httpx.MockTransport(handler))

    result = await provider.create_checkout(
        amount=10000,
        currency="XYZ",
        order_id="order-3",
        description="Test",
        customer_email="test@example.com",
        success_url="https://example.com/ok",
        fail_url="https://example.com/fail",
        notification_url="https://example.com/webhook",
    )

    assert result.success is False
    assert result.error == "Invalid currency"


async def test_cp_http_create_checkout_http_error(monkeypatch):
    _cp_config(monkeypatch)
    provider = CloudPaymentsProvider(
        transport=httpx.MockTransport(_raising_handler(httpx.ConnectError("Connection failed")))
    )

    result = await provider.create_checkout(
        amount=10000,
        currency="RUB",
        order_id="order-4",
        description="Test",
        customer_email="test@example.com",
        success_url="https://example.com/ok",
        fail_url="https://example.com/fail",
        notification_url="https://example.com/webhook",
    )

    assert result.success is False
    assert "Connection failed" in result.error


async def test_cp_http_charge_token_success(monkeypatch):
    _cp_config(monkeypatch)
    handler = _json_handler({"Success": True, "Model": {"TransactionId": 67890}})
    provider = CloudPaymentsProvider(transport=httpx.MockTransport(handler))

    result = await provider.charge_token(
        token="ct_tok_123",
        amount=10000,
        currency="RUB",
        order_id="renewal-1",
        description="Renewal",
        customer_email="user@example.com",
    )

    assert result.success is True
    assert result.provider_transaction_id == "67890"

    assert handler.last["request"].url.path == "/payments/tokens/charge"
    body = handler.last["body"]
    assert body["Token"] == "ct_tok_123"
    assert body["Amount"] == 100.00


async def test_cp_http_charge_token_failure(monkeypatch):
    _cp_config(monkeypatch)
    handler = _json_handler({"Success": False, "Message": "Insufficient funds"})
    provider = CloudPaymentsProvider(transport=httpx.MockTransport(handler))

    result = await provider.charge_token(
        token="ct_tok_123",
        amount=10000,
        currency="RUB",
        order_id="renewal-2",
        description="Renewal",
        customer_email="user@example.com",
    )

    assert result.success is False
    assert result.error == "Insufficient funds"


async def test_cp_http_charge_token_http_error(monkeypatch):
    _cp_config(monkeypatch)
    provider = CloudPaymentsProvider(transport=httpx.MockTransport(_raising_handler(httpx.ConnectError("Timeout"))))

    result = await provider.charge_token(
        token="ct_tok_123",
        amount=10000,
        currency="RUB",
        order_id="renewal-3",
        description="Renewal",
        customer_email="user@example.com",
    )

    assert result.success is False
    assert "Timeout" in result.error


async def test_cp_http_refund_success(monkeypatch):
    _cp_config(monkeypatch)
    handler = _json_handler({"Success": True})
    provider = CloudPaymentsProvider(transport=httpx.MockTransport(handler))

    result = await provider.refund(provider_transaction_id="12345", amount=5000)

    assert result.success is True
    assert handler.last["request"].url.path == "/payments/refund"
    body = handler.last["body"]
    assert body["TransactionId"] == 12345
    assert body["Amount"] == 50.00


async def test_cp_http_refund_failure(monkeypatch):
    _cp_config(monkeypatch)
    handler = _json_handler({"Success": False, "Message": "Transaction not found"})
    provider = CloudPaymentsProvider(transport=httpx.MockTransport(handler))

    result = await provider.refund(provider_transaction_id="99999", amount=5000)

    assert result.success is False
    assert result.error == "Transaction not found"


async def test_cp_http_refund_http_error(monkeypatch):
    _cp_config(monkeypatch)
    provider = CloudPaymentsProvider(
        transport=httpx.MockTransport(_raising_handler(httpx.ConnectError("Connection failed")))
    )

    result = await provider.refund(provider_transaction_id="12345", amount=5000)

    assert result.success is False


async def test_bp_http_create_checkout_success(monkeypatch):
    _bp_config(monkeypatch)
    handler = _json_handler(
        {
            "checkout": {
                "token": "bp_tok_abc123",
                "redirect_url": "https://checkout.bepaid.by/widget/bp_tok_abc123",
            },
        }
    )
    provider = BePaidProvider(transport=httpx.MockTransport(handler))

    result = await provider.create_checkout(
        amount=5000,
        currency="BYN",
        order_id="order-1",
        description="Test payment",
        customer_email="test@example.com",
        success_url="https://example.com/success",
        fail_url="https://example.com/fail",
        notification_url="https://example.com/webhook",
    )

    assert result.success is True
    assert result.checkout_token == "bp_tok_abc123"
    assert result.redirect_url == "https://checkout.bepaid.by/widget/bp_tok_abc123"

    request = handler.last["request"]
    # bePaid requires Basic auth + X-API-Version header on the wire.
    assert request.headers["authorization"].startswith("Basic ")
    assert request.headers["x-api-version"] == "2"

    body = handler.last["body"]
    assert body["checkout"]["order"]["amount"] == 5000
    assert body["checkout"]["order"]["currency"] == "BYN"
    assert body["checkout"]["customer"]["email"] == "test@example.com"
    assert body["checkout"]["settings"]["notification_url"] == "https://example.com/webhook"


async def test_bp_http_create_checkout_with_metadata(monkeypatch):
    _bp_config(monkeypatch)
    handler = _json_handler({"checkout": {"token": "bp_tok_meta"}})
    provider = BePaidProvider(transport=httpx.MockTransport(handler))

    result = await provider.create_checkout(
        amount=5000,
        currency="BYN",
        order_id="order-meta",
        description="Test",
        customer_email="test@example.com",
        success_url="https://example.com/ok",
        fail_url="https://example.com/fail",
        notification_url="https://example.com/webhook",
        metadata={"plan_id": "plan-abc", "workspace_id": "ws-1"},
    )

    assert result.success is True
    assert "additional_data" in handler.last["body"]["checkout"]["order"]


async def test_bp_http_create_checkout_api_failure(monkeypatch):
    _bp_config(monkeypatch)
    handler = _json_handler({"checkout": {"message": "Invalid currency"}})
    provider = BePaidProvider(transport=httpx.MockTransport(handler))

    result = await provider.create_checkout(
        amount=5000,
        currency="XYZ",
        order_id="order-2",
        description="Test",
        customer_email="test@example.com",
        success_url="https://example.com/ok",
        fail_url="https://example.com/fail",
        notification_url="https://example.com/webhook",
    )

    assert result.success is False
    assert result.error == "Invalid currency"


async def test_bp_http_create_checkout_http_error(monkeypatch):
    _bp_config(monkeypatch)
    provider = BePaidProvider(transport=httpx.MockTransport(_raising_handler(httpx.ConnectError("Connection failed"))))

    result = await provider.create_checkout(
        amount=5000,
        currency="BYN",
        order_id="order-3",
        description="Test",
        customer_email="test@example.com",
        success_url="https://example.com/ok",
        fail_url="https://example.com/fail",
        notification_url="https://example.com/webhook",
    )

    assert result.success is False


async def test_bp_http_charge_token_success(monkeypatch):
    _bp_config(monkeypatch)
    handler = _json_handler({"transaction": {"uid": "bp-txn-123", "status": "successful"}})
    provider = BePaidProvider(transport=httpx.MockTransport(handler))

    result = await provider.charge_token(
        token="bpt_recurring_xyz",
        amount=5000,
        currency="BYN",
        order_id="renewal-1",
        description="Renewal",
        customer_email="user@example.com",
    )

    assert result.success is True
    assert result.provider_transaction_id == "bp-txn-123"

    request = handler.last["request"]
    # Gateway uses API version 3 on the wire.
    assert request.headers["x-api-version"] == "3"
    body = handler.last["body"]
    assert body["request"]["credit_card"]["token"] == "bpt_recurring_xyz"
    assert body["request"]["amount"] == 5000


async def test_bp_http_charge_token_failure(monkeypatch):
    _bp_config(monkeypatch)
    handler = _json_handler({"transaction": {"uid": "bp-txn-fail", "status": "failed", "message": "Card declined"}})
    provider = BePaidProvider(transport=httpx.MockTransport(handler))

    result = await provider.charge_token(
        token="bpt_recurring_xyz",
        amount=5000,
        currency="BYN",
        order_id="renewal-2",
        description="Renewal",
        customer_email="user@example.com",
    )

    assert result.success is False
    assert result.error == "Card declined"


async def test_bp_http_charge_token_http_error(monkeypatch):
    _bp_config(monkeypatch)
    provider = BePaidProvider(transport=httpx.MockTransport(_raising_handler(httpx.ConnectError("Gateway timeout"))))

    result = await provider.charge_token(
        token="bpt_recurring_xyz",
        amount=5000,
        currency="BYN",
        order_id="renewal-3",
        description="Renewal",
        customer_email="user@example.com",
    )

    assert result.success is False


async def test_bp_http_refund_success(monkeypatch):
    _bp_config(monkeypatch)
    handler = _json_handler({"transaction": {"uid": "bp-refund-1", "status": "successful"}})
    provider = BePaidProvider(transport=httpx.MockTransport(handler))

    result = await provider.refund(provider_transaction_id="bp-txn-original", amount=3000)

    assert result.success is True
    body = handler.last["body"]
    assert body["request"]["parent_uid"] == "bp-txn-original"
    assert body["request"]["amount"] == 3000


async def test_bp_http_refund_failure(monkeypatch):
    _bp_config(monkeypatch)
    handler = _json_handler(
        {"transaction": {"uid": "bp-refund-fail", "status": "failed", "message": "Already refunded"}}
    )
    provider = BePaidProvider(transport=httpx.MockTransport(handler))

    result = await provider.refund(provider_transaction_id="bp-txn-original", amount=3000)

    assert result.success is False
    assert result.error == "Already refunded"


async def test_bp_http_refund_http_error(monkeypatch):
    _bp_config(monkeypatch)
    provider = BePaidProvider(transport=httpx.MockTransport(_raising_handler(httpx.ConnectError("Connection failed"))))

    result = await provider.refund(provider_transaction_id="bp-txn-original", amount=3000)

    assert result.success is False
