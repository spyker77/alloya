import httpx2
import orjson
import pytest

from src.infrastructure.payments.base import WebhookEventType
from src.infrastructure.payments.bepaid import BePaidProvider


def _bp_config(monkeypatch) -> None:
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.ENVIRONMENT", "test")


def _raising_handler(exc: Exception):
    def handler(_request: httpx2.Request) -> httpx2.Response:
        raise exc

    return handler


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
        account_id="ws-test-1",
    )

    assert result.success is True
    assert result.checkout_token == "bp_tok_abc123"
    assert result.redirect_url == "https://checkout.bepaid.by/widget/bp_tok_abc123"

    request = handler.last["request"]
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
        account_id="ws-test-1",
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
        account_id="ws-test-1",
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
        account_id="ws-test-1",
    )

    assert result.success is False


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


async def test_bp_get_status_incomplete_preserves_unresolved_evidence(monkeypatch, mock_json_handler):
    _bp_config(monkeypatch)
    handler = mock_json_handler(
        {
            "transaction": {
                "uid": "bp-3",
                "tracking_id": "pay-3",
                "status": "incomplete",
                "type": "payment",
                "amount": 1000,
                "currency": "BYN",
            }
        }
    )
    provider = BePaidProvider(transport=httpx2.MockTransport(handler))
    event = await provider.get_status("pay-3")
    assert event.event_type == WebhookEventType.PAYMENT_UNRESOLVED
    assert event.provider_transaction_id == "bp-3"
    assert event.metadata == {"tracking_id": "pay-3"}
    assert (event.amount, event.currency) == (1000, "BYN")


async def test_bp_get_status_no_transaction_returns_none(monkeypatch, mock_json_handler):
    _bp_config(monkeypatch)
    handler = mock_json_handler({})
    provider = BePaidProvider(transport=httpx2.MockTransport(handler))
    assert await provider.get_status("pay-4") is None


async def test_bp_get_status_http_error_is_not_a_missing_transaction(monkeypatch):
    _bp_config(monkeypatch)
    provider = BePaidProvider(transport=httpx2.MockTransport(_raising_handler(httpx2.ConnectError("down"))))
    with pytest.raises(httpx2.HTTPError):
        await provider.get_status("pay-5")
