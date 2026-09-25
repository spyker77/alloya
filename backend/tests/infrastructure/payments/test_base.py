from src.infrastructure.payments.base import WebhookEvent, parse_int_or_none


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
    assert parse_int_or_none("abc") is None
    assert parse_int_or_none([]) is None
