import hashlib
import hmac
from base64 import b64encode

import httpx2
import orjson
import pytest

from src.enums.billing import PaymentProviderEnum
from src.infrastructure.payments.base import WebhookEvent, WebhookEventType, parse_int_or_none
from src.infrastructure.payments.bepaid import BePaidProvider
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider
from src.infrastructure.payments.factory import create_payment_provider


def _make_signed_headers(body: bytes, api_secret: str) -> dict[str, str]:
    digest = hmac.new(api_secret.encode(), body, hashlib.sha256).digest()
    return {"Content-HMAC": b64encode(digest).decode()}


def _cp_config(monkeypatch) -> None:
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_PUBLIC_ID", "pk_test")
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "sk_test")


def _bp_config(monkeypatch) -> None:
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.ENVIRONMENT", "test")


def _raising_handler(exc: Exception):
    def handler(_request: httpx2.Request) -> httpx2.Response:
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


async def test_cp_webhook_verify_valid(monkeypatch):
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
            "CardExpDate": "12/27",
            "Token": "ct_recurring_abc",
            "Data": '{"workspace_id":"ws-1","plan_id":"plan-1","payment_id":"pay-1"}',
        }
    )
    headers = _make_signed_headers(body, "test-secret")
    event = await provider.verify_webhook(body, headers)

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


async def test_cp_webhook_verify_invalid_hmac(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = orjson.dumps({"TransactionId": 1, "Status": "Completed", "Amount": 10})
    headers = {"Content-HMAC": "invalid-hmac-value"}

    event = await provider.verify_webhook(body, headers)
    assert event is None


async def test_cp_webhook_verify_missing_hmac_header(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = orjson.dumps({"TransactionId": 1})

    event = await provider.verify_webhook(body, {})
    assert event is None


async def test_cp_webhook_verify_invalid_json(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = b"not-json"
    headers = _make_signed_headers(body, "test-secret")

    event = await provider.verify_webhook(body, headers)
    assert event is None


async def test_cp_webhook_parse_declined_status(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = orjson.dumps({"TransactionId": 999, "Amount": 50.00, "Currency": "EUR", "Status": "Declined"})
    headers = _make_signed_headers(body, "test-secret")

    event = await provider.verify_webhook(body, headers)
    assert event is not None
    assert event.event_type == "payment.failed"
    assert event.amount == 5000


async def test_cp_webhook_parse_authorized_status(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = orjson.dumps({"TransactionId": 555, "Amount": 99.99, "Currency": "USD", "Status": "Authorized"})
    headers = _make_signed_headers(body, "test-secret")

    event = await provider.verify_webhook(body, headers)
    assert event is not None
    assert event.event_type == "payment.authorized"
    assert event.amount == 9999


async def test_cp_webhook_parses_the_pass_through_field_the_vendor_actually_sends(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = orjson.dumps(
        {
            "TransactionId": 1,
            "Amount": 10,
            "Currency": "RUB",
            "Status": "Completed",
            "Data": {"key": "value"},
        }
    )
    headers = _make_signed_headers(body, "test-secret")

    event = await provider.verify_webhook(body, headers)
    assert event is not None
    assert event.metadata == {"key": "value"}


async def test_cp_webhook_parse_missing_optional_fields(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    provider = CloudPaymentsProvider()
    body = orjson.dumps({"TransactionId": 1, "Amount": 0, "Currency": "RUB", "Status": "Completed"})
    headers = _make_signed_headers(body, "test-secret")

    event = await provider.verify_webhook(body, headers)
    assert event is not None
    assert event.card_last_four is None
    assert event.token is None
    assert event.metadata == {}


async def test_bp_webhook_verify_valid(monkeypatch, basic_auth_header):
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

    event = await provider.verify_webhook(body, basic_auth_header("shop-123", "secret-abc"))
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


async def test_bp_webhook_verify_wrong_credentials(monkeypatch, basic_auth_header):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-123")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-abc")

    provider = BePaidProvider()
    body = orjson.dumps({"transaction": {"status": "successful", "type": "payment"}})

    event = await provider.verify_webhook(body, basic_auth_header("wrong-shop", "wrong-secret"))
    assert event is None


async def test_bp_webhook_verify_missing_auth_header(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-123")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-abc")

    provider = BePaidProvider()
    body = orjson.dumps({"transaction": {"status": "successful", "type": "payment"}})

    event = await provider.verify_webhook(body, {})
    assert event is None


async def test_bp_webhook_verify_invalid_json(monkeypatch, basic_auth_header):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-123")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-abc")

    provider = BePaidProvider()
    event = await provider.verify_webhook(b"not-json", basic_auth_header("shop-123", "secret-abc"))
    assert event is None


async def test_bp_webhook_parse_failed_payment(monkeypatch, basic_auth_header):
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

    event = await provider.verify_webhook(body, basic_auth_header("shop-123", "secret-abc"))
    assert event is not None
    assert event.event_type == "payment.failed"


async def test_bp_webhook_parse_missing_card_info(monkeypatch, basic_auth_header):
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

    event = await provider.verify_webhook(body, basic_auth_header("shop-123", "secret-abc"))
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


def test_parse_int_or_none():
    assert parse_int_or_none(42) == 42
    assert parse_int_or_none("12") == 12
    assert parse_int_or_none(0) == 0
    assert parse_int_or_none(None) is None
    assert parse_int_or_none("abc") is None  # ValueError
    assert parse_int_or_none([]) is None  # TypeError


async def test_cp_http_create_checkout_success(monkeypatch, mock_json_handler):
    _cp_config(monkeypatch)
    handler = mock_json_handler(
        {"Success": True, "Model": {"Id": "inv-123", "Url": "https://pay.cloudpayments.ru/inv-123"}}
    )
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))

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


async def test_cp_http_create_checkout_with_metadata(monkeypatch, mock_json_handler):
    _cp_config(monkeypatch)
    handler = mock_json_handler({"Success": True, "Model": {"Id": "inv-456"}})
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))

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


async def test_cp_http_create_checkout_api_failure(monkeypatch, mock_json_handler):
    _cp_config(monkeypatch)
    handler = mock_json_handler({"Success": False, "Message": "Invalid currency"})
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))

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
        transport=httpx2.MockTransport(_raising_handler(httpx2.ConnectError("Connection failed")))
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


async def test_bp_http_create_checkout_success(monkeypatch, mock_json_handler):
    _bp_config(monkeypatch)
    handler = mock_json_handler(
        {
            "checkout": {
                "token": "bp_tok_abc123",
                "redirect_url": "https://checkout.bepaid.by/widget/bp_tok_abc123",
            },
        }
    )
    provider = BePaidProvider(transport=httpx2.MockTransport(handler))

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


async def test_bp_http_create_checkout_with_metadata(monkeypatch, mock_json_handler):
    _bp_config(monkeypatch)
    handler = mock_json_handler({"checkout": {"token": "bp_tok_meta"}})
    provider = BePaidProvider(transport=httpx2.MockTransport(handler))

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


async def test_bp_http_create_checkout_api_failure(monkeypatch, mock_json_handler):
    _bp_config(monkeypatch)
    handler = mock_json_handler({"checkout": {"message": "Invalid currency"}})
    provider = BePaidProvider(transport=httpx2.MockTransport(handler))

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
    provider = BePaidProvider(
        transport=httpx2.MockTransport(_raising_handler(httpx2.ConnectError("Connection failed")))
    )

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


async def test_cp_get_status_completed_returns_succeeded(monkeypatch, mock_json_handler):
    _cp_config(monkeypatch)
    handler = mock_json_handler(
        {
            "Success": True,
            "Model": {"TransactionId": 4242, "Amount": 150.0, "Currency": "RUB", "Status": "Completed"},
        }
    )
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_status("order-1")

    assert event is not None
    assert event.event_type == "payment.succeeded"
    assert event.amount == 15000  # 150.00 * 100
    assert handler.last["request"].url.path == "/payments/find"
    assert handler.last["body"]["InvoiceId"] == "order-1"


async def test_cp_get_status_declined_returns_failed(monkeypatch, mock_json_handler):
    _cp_config(monkeypatch)
    handler = mock_json_handler(
        {
            "Success": True,
            "Model": {"TransactionId": 9, "Amount": 50.0, "Currency": "RUB", "Status": "Declined"},
        }
    )
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_status("order-2")
    assert event is not None
    assert event.event_type == "payment.failed"


async def test_cp_get_status_pending_returns_none(monkeypatch, mock_json_handler):
    _cp_config(monkeypatch)
    handler = mock_json_handler({"Success": False, "Model": None})
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))
    assert await provider.get_status("order-3") is None


async def test_cp_get_status_authorized_returns_none(monkeypatch, mock_json_handler):
    # Authorized is a 3-DS hold still in flight — must not be replayed as terminal.
    _cp_config(monkeypatch)
    handler = mock_json_handler(
        {
            "Success": True,
            "Model": {"TransactionId": 7, "Amount": 10.0, "Currency": "RUB", "Status": "Authorized"},
        }
    )
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))
    assert await provider.get_status("order-4") is None


async def test_cp_get_status_http_error_returns_none(monkeypatch):
    _cp_config(monkeypatch)
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(_raising_handler(httpx2.ConnectError("down"))))
    assert await provider.get_status("order-5") is None


async def test_bp_get_status_transaction_dict_shape(monkeypatch, mock_json_handler):
    _bp_config(monkeypatch)
    handler = mock_json_handler(
        {
            "transaction": {
                "uid": "bp-1",
                "status": "successful",
                "type": "payment",
                "amount": 5000,
                "currency": "BYN",
            },
        }
    )
    provider = BePaidProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_status("pay-1")

    assert event is not None
    assert event.event_type == "payment.succeeded"
    assert event.provider_transaction_id == "bp-1"
    assert event.amount == 5000
    assert "tracking_id/pay-1" in handler.last["url"]


async def test_bp_get_status_transactions_list_shape(monkeypatch, mock_json_handler):
    # bePaid sometimes wraps the record in a `transactions` list — get_status must take [0].
    _bp_config(monkeypatch)
    handler = mock_json_handler(
        {
            "transactions": [
                {
                    "uid": "bp-2",
                    "status": "failed",
                    "type": "payment",
                    "amount": 3000,
                    "currency": "BYN",
                }
            ]
        }
    )
    provider = BePaidProvider(transport=httpx2.MockTransport(handler))

    event = await provider.get_status("pay-2")
    assert event is not None
    assert event.event_type == "payment.failed"
    assert event.provider_transaction_id == "bp-2"


async def test_bp_get_status_pending_returns_none(monkeypatch, mock_json_handler):
    _bp_config(monkeypatch)
    handler = mock_json_handler(
        {
            "transaction": {
                "uid": "bp-3",
                "status": "incomplete",
                "type": "payment",
                "amount": 1000,
                "currency": "BYN",
            }
        }
    )
    provider = BePaidProvider(transport=httpx2.MockTransport(handler))
    assert await provider.get_status("pay-3") is None


async def test_bp_get_status_no_transaction_returns_none(monkeypatch, mock_json_handler):
    _bp_config(monkeypatch)
    handler = mock_json_handler({})
    provider = BePaidProvider(transport=httpx2.MockTransport(handler))
    assert await provider.get_status("pay-4") is None


async def test_bp_get_status_http_error_returns_none(monkeypatch):
    _bp_config(monkeypatch)
    provider = BePaidProvider(transport=httpx2.MockTransport(_raising_handler(httpx2.ConnectError("down"))))
    assert await provider.get_status("pay-5") is None


async def test_cp_subscription_checkout_sends_account_id_and_behavior(monkeypatch, mock_json_handler):
    _cp_config(monkeypatch)
    handler = mock_json_handler(
        {
            "Success": True,
            "Model": {"Id": "ord-sub-1", "Url": "https://pay.cloudpayments.ru/ord-sub-1"},
        }
    )
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))

    result = await provider.create_subscription_checkout(
        amount=299_000,
        currency="RUB",
        order_id="order-sub-1",
        description="Tree plan",
        customer_email="test@example.com",
        account_id="ws-abc",
        interval="CreateMonthly",
        success_url="https://example.com/ok",
        fail_url="https://example.com/fail",
    )

    assert result.success is True and result.redirect_url == "https://pay.cloudpayments.ru/ord-sub-1"
    body = handler.last["body"]
    assert handler.last["request"].url.path == "/orders/create"
    assert body["AccountId"] == "ws-abc"
    assert body["SubscriptionBehavior"] == "CreateMonthly"
    assert body["Amount"] == 2990.00  # kopecks → rubles


async def test_cp_find_subscription_id_by_account(monkeypatch, mock_json_handler):
    _cp_config(monkeypatch)
    handler = mock_json_handler({"Success": True, "Model": [{"Id": "sc-777", "Status": "Active"}]})
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))

    sub_id = await provider.find_subscription_id("ws-abc")

    assert sub_id == "sc-777"
    assert handler.last["request"].url.path == "/subscriptions/find"
    assert handler.last["body"]["accountId"] == "ws-abc"


async def test_cp_find_subscription_id_returns_none_when_absent(monkeypatch, mock_json_handler):
    _cp_config(monkeypatch)
    handler = mock_json_handler({"Success": False, "Model": None})
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))

    assert await provider.find_subscription_id("ws-none") is None


async def test_cp_cancel_subscription(monkeypatch, mock_json_handler):
    _cp_config(monkeypatch)
    handler = mock_json_handler({"Success": True})
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))

    ok = await provider.cancel_subscription("sc-777")

    assert ok is True
    assert handler.last["request"].url.path == "/subscriptions/cancel"
    assert handler.last["body"]["Id"] == "sc-777"


async def test_cp_cancel_already_cancelled_subscription_is_false_not_error(monkeypatch, mock_json_handler):
    _cp_config(monkeypatch)
    handler = mock_json_handler({"Success": False, "Message": "Subscription not found"})
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))

    assert await provider.cancel_subscription("gone") is False


def test_a_notification_carries_our_payment_id_even_without_pass_through_data():
    event = CloudPaymentsProvider._parse_notification(
        {
            "TransactionId": 987,
            "Amount": 100.0,
            "Currency": "RUB",
            "Status": "Completed",
            "InvoiceId": "pay-uuid-7",
        }
    )

    assert event.metadata["payment_id"] == "pay-uuid-7"


def test_a_failed_notification_is_recognised_without_a_status_field():
    event = CloudPaymentsProvider._parse_notification(
        {
            "TransactionId": 5,
            "Amount": 100.0,
            "Currency": "RUB",
            "InvoiceId": "pay-9",
            "ReasonCode": 5051,
            "Reason": "Insufficient funds",
        }
    )

    assert event.event_type == WebhookEventType.PAYMENT_FAILED
    assert event.metadata["error"] == "Insufficient funds"


def test_the_find_endpoint_keeps_its_own_pass_through_field():
    event = CloudPaymentsProvider._parse_transaction_model(
        {
            "TransactionId": 3,
            "Amount": 10.0,
            "Currency": "RUB",
            "Status": "Completed",
            "JsonData": {"payment_id": "pay-3"},
        }
    )

    assert event.metadata["payment_id"] == "pay-3", "/payments/find echoes JsonData, notifications echo Data"


def test_card_expiry_is_read_from_the_field_the_vendor_actually_sends():
    event = CloudPaymentsProvider._parse_notification(
        {
            "TransactionId": 1,
            "Amount": 10.0,
            "Currency": "RUB",
            "Status": "Completed",
            "CardExpDate": "11/23",
        }
    )

    assert (event.card_expiry_month, event.card_expiry_year) == (11, 2023)


def test_a_cancelled_notification_never_credits_the_wallet():
    event = CloudPaymentsProvider._parse_notification(
        {
            "TransactionId": 6,
            "Amount": 4900.0,
            "Currency": "RUB",
            "InvoiceId": "pay-10",
            "Status": "Cancelled",
        }
    )

    assert event.event_type == "payment.cancelled"
    assert event.event_type != WebhookEventType.PAYMENT_SUCCEEDED


def test_a_notification_with_no_status_and_no_reason_is_left_for_the_reconciler():
    event = CloudPaymentsProvider._parse_notification(
        {
            "TransactionId": 7,
            "Amount": 4900.0,
            "Currency": "RUB",
            "InvoiceId": "pay-11",
        }
    )

    assert event.event_type == "payment.unknown"
    assert event.event_type != WebhookEventType.PAYMENT_SUCCEEDED


def test_reason_code_zero_is_not_treated_as_a_settled_success():
    event = CloudPaymentsProvider._parse_notification(
        {
            "TransactionId": 8,
            "Amount": 4900.0,
            "Currency": "RUB",
            "InvoiceId": "pay-12",
            "ReasonCode": 0,
        }
    )

    assert event.event_type == "payment.unknown"
    assert event.event_type != WebhookEventType.PAYMENT_SUCCEEDED
