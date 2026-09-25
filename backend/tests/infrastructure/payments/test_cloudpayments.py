import hashlib
import hmac
from base64 import b64encode

import httpx2
import orjson
import pytest

from src.infrastructure.payments.base import WebhookEventType
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider


def _make_signed_headers(body: bytes, api_secret: str) -> dict[str, str]:
    digest = hmac.new(api_secret.encode(), body, hashlib.sha256).digest()
    return {"Content-HMAC": b64encode(digest).decode()}


def _cp_config(monkeypatch) -> None:
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_PUBLIC_ID", "pk_test")
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "sk_test")


def _raising_handler(exc: Exception):
    def handler(_request: httpx2.Request) -> httpx2.Response:
        raise exc

    return handler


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
    assert event.amount == 15000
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
        account_id="ws-test-1",
    )

    assert result.success is True
    assert result.checkout_token == "inv-123"
    assert result.redirect_url == "https://pay.cloudpayments.ru/inv-123"
    assert result.provider_payment_id == "inv-123"

    request = handler.last["request"]
    assert request.url.path == "/orders/create"
    assert request.headers["authorization"].startswith("Basic ")

    body = handler.last["body"]
    assert body["Amount"] == 100.00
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
        account_id="ws-test-1",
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
        account_id="ws-test-1",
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
        account_id="ws-test-1",
    )

    assert result.success is False
    assert "Connection failed" in result.error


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
    assert event.amount == 15000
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


async def test_cp_get_status_authorized_returns_unsettled_event(monkeypatch, mock_json_handler):
    _cp_config(monkeypatch)
    handler = mock_json_handler(
        {
            "Success": True,
            "Model": {"TransactionId": 7, "Amount": 10.0, "Currency": "RUB", "Status": "Authorized"},
        }
    )
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))
    event = await provider.get_status("order-4")
    assert event is not None
    assert event.event_type == WebhookEventType.PAYMENT_AUTHORIZED


async def test_cp_get_status_http_error_is_not_a_missing_transaction(monkeypatch):
    _cp_config(monkeypatch)
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(_raising_handler(httpx2.ConnectError("down"))))
    with pytest.raises(httpx2.HTTPError):
        await provider.get_status("order-5")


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

    assert event.metadata["payment_id"] == "pay-3"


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

    assert event.event_type == WebhookEventType.PAYMENT_FAILED
    assert event.metadata.get("declined") is not True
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
