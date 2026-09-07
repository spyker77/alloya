import hashlib
import hmac
from base64 import b64encode
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit
from uuid import uuid4

import orjson
import pytest
from sqlalchemy.exc import IntegrityError

from src.api.payment_webhook import router
from src.enums.billing import BillingIntervalEnum, LegalEntityProfileStatusEnum, PaymentProviderEnum, PaymentStatusEnum
from src.enums.common import CurrencyEnum
from src.infrastructure.payments.base import PAYMENT_WEBHOOK_PATHS, WebhookEvent, WebhookEventType, payment_webhook_url
from src.infrastructure.payments.factory import create_payment_provider
from src.main import app
from src.services.payment import PaymentService


def test_every_payment_provider_has_a_webhook_path():
    assert set(PAYMENT_WEBHOOK_PATHS) == set(PaymentProviderEnum)


@pytest.mark.parametrize(
    "provider,expected_path",
    [
        (PaymentProviderEnum.CLOUDPAYMENTS, "/api/webhook/payment/cloudpayments"),
        (PaymentProviderEnum.BEPAID, "/api/webhook/payment/bepaid"),
        (PaymentProviderEnum.TBANK_BUSINESS, "/api/webhook/payment/tbank"),
        (PaymentProviderEnum.TOCHKA_BUSINESS, "/api/webhook/payment/tochka"),
    ],
)
async def test_generated_webhook_url_resolves_and_dispatches_to_its_provider(
    root_test_client,
    db_session,
    create_payment,
    monkeypatch,
    provider,
    expected_path,
):
    monkeypatch.setattr("src.infrastructure.payments.base.CONFIG.DOMAIN", "payments.example.test")
    url = urlsplit(payment_webhook_url(provider))
    assert (url.scheme, url.netloc, url.path) == ("https", "payments.example.test", expected_path)
    matches = [route for route in router.routes if route.path == url.path.removeprefix("/api")]
    assert len(matches) == 1
    assert matches[0].methods == {"POST"}
    assert str(app.url_path_for(matches[0].name)) == url.path

    payment = await create_payment(payment_provider=provider, provider_transaction_id=f"route-{provider.value}")
    event = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_FAILED,
        provider_transaction_id=payment.provider_transaction_id,
        amount=payment.amount,
        currency=payment.currency.value,
    )
    adapter = create_payment_provider(provider)
    verify = AsyncMock(return_value=event)
    factory = Mock(return_value=adapter)
    monkeypatch.setattr(adapter, "verify_webhook", verify)
    monkeypatch.setattr("src.api.payment_webhook.create_payment_provider", factory)
    for _ in range(2):
        response = await root_test_client.post(url.path, content=b"provider-payload")
        assert response.status_code == 200
        if provider == PaymentProviderEnum.CLOUDPAYMENTS:
            assert response.json() == {"code": 0}
        else:
            assert response.text == ""
    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.FAILED
    assert factory.call_count == verify.await_count == 2
    assert all(call.args == (provider,) for call in factory.call_args_list)
    assert all(call.args[0] == b"provider-payload" for call in verify.await_args_list)


@pytest.mark.parametrize("provider", list(PaymentProviderEnum))
async def test_unexpected_integrity_error_is_retryable_not_acknowledged_as_duplicate(
    root_test_client,
    monkeypatch,
    provider,
):
    event = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id="integrity-failure",
        amount=100_000,
        currency="RUB",
    )
    adapter = create_payment_provider(provider)
    monkeypatch.setattr(adapter, "verify_webhook", AsyncMock(return_value=event))
    monkeypatch.setattr("src.api.payment_webhook.create_payment_provider", Mock(return_value=adapter))
    settle = AsyncMock(side_effect=IntegrityError("INSERT financial_row", {}, ValueError("unexpected_constraint")))
    monkeypatch.setattr(PaymentService, "process_payment_webhook", settle)

    response = await root_test_client.post(urlsplit(payment_webhook_url(provider)).path, content=b"provider-payload")

    assert response.status_code == 500
    assert response.json()["error"]["message"] == "processing_error"
    assert "unexpected_constraint" not in response.text
    settle.assert_awaited_once_with(event, provider)


async def test_cloudpayments_valid_webhook_returns_code_0(
    test_client,
    monkeypatch,
    create_billing_plan,
    create_payment,
):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_PUBLIC_ID", "pk_test")

    # Create a plan so the webhook handler can activate a subscription.
    plan = await create_billing_plan(
        name="CP Webhook Plan",
        slug=f"cp-wh-{uuid4().hex[:8]}",
        tier="sprout",
        monthly_price=990_000,
    )

    # Create a pending payment that the webhook will mark as succeeded.
    payment = await create_payment(
        amount=990_000,
        status=PaymentStatusEnum.PENDING,
        provider_transaction_id="cp-txn-wh-1",
        description="Test CP webhook",
    )

    body = orjson.dumps(
        {
            "TransactionId": "cp-txn-wh-1",
            "Amount": 9900.00,
            "Currency": "RUB",
            "Status": "Completed",
            "InvoiceId": str(payment.id),
            "JsonData": orjson.dumps({"plan_id": str(plan.id), "payment_id": str(payment.id)}).decode(),
        }
    )
    digest = hmac.new(b"test-secret", body, hashlib.sha256).digest()
    headers = {"Content-HMAC": b64encode(digest).decode(), "Content-Type": "application/json"}

    response = await test_client.post("/webhook/payment/cloudpayments", content=body, headers=headers)

    assert response.status_code == 200
    assert response.json() == {"code": 0}


async def test_cloudpayments_invalid_hmac_returns_400(test_client, monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    body = orjson.dumps({"TransactionId": 1, "Status": "Completed", "Amount": 10})
    response = await test_client.post(
        "/webhook/payment/cloudpayments",
        content=body,
        headers={"Content-HMAC": "invalid-hmac", "Content-Type": "application/json"},
    )

    assert response.status_code == 400


async def test_cloudpayments_missing_hmac_returns_400(test_client, monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")

    body = orjson.dumps({"TransactionId": 1, "Status": "Completed", "Amount": 10})
    response = await test_client.post(
        "/webhook/payment/cloudpayments",
        content=body,
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400


async def test_bepaid_valid_webhook_returns_200(test_client, monkeypatch, create_payment, basic_auth_header):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-wh-test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-wh-test")

    payment = await create_payment(
        amount=5000,
        currency=CurrencyEnum.BYN,
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.BEPAID,
        provider_transaction_id="bp-txn-wh-1",
        description="Test bePaid webhook",
    )

    body = orjson.dumps(
        {
            "transaction": {
                "uid": "bp-txn-wh-1",
                "status": "successful",
                "type": "payment",
                "amount": 5000,
                "currency": "BYN",
                "tracking_id": str(payment.id),
            },
        }
    )

    response = await test_client.post(
        "/webhook/payment/bepaid",
        content=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": basic_auth_header("shop-wh-test", "secret-wh-test")["Authorization"],
        },
    )

    assert response.status_code == 200
    # bePaid expects empty 200, not JSON.
    assert response.text == ""


async def test_bepaid_invalid_credentials_returns_400(test_client, monkeypatch, basic_auth_header):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-wh-test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-wh-test")

    body = orjson.dumps(
        {
            "transaction": {
                "uid": "bp-txn-bad",
                "status": "successful",
                "type": "payment",
            },
        }
    )

    response = await test_client.post(
        "/webhook/payment/bepaid",
        content=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": basic_auth_header("wrong-shop", "wrong-secret")["Authorization"],
        },
    )

    assert response.status_code == 400


async def test_bepaid_missing_auth_header_returns_400(test_client, monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-wh-test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-wh-test")

    body = orjson.dumps({"transaction": {"uid": "bp-txn-no-auth", "status": "successful", "type": "payment"}})

    response = await test_client.post(
        "/webhook/payment/bepaid",
        content=body,
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400


async def test_bepaid_malformed_json_returns_400(test_client, monkeypatch, basic_auth_header):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-wh-test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-wh-test")

    response = await test_client.post(
        "/webhook/payment/bepaid",
        content=b"not-valid-json",
        headers={
            "Content-Type": "application/json",
            "Authorization": basic_auth_header("shop-wh-test", "secret-wh-test")["Authorization"],
        },
    )

    assert response.status_code == 400


async def test_tbank_valid_webhook_marks_payment_succeeded(
    test_client,
    db_session,
    test_user,
    monkeypatch,
    create_billing_plan,
    create_payment,
    create_legal_entity_profile,
    tbank_config,
    basic_auth_header,
    patch_wire_provider,
):
    tbank_config()
    # Wire defense-in-depth: handler calls get_status to confirm with the bank.
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"status": "PAID"})

    plan = await create_billing_plan(
        name="TBK Plan",
        slug=f"tbk-{uuid4().hex[:8]}",
        tier="sprout",
        monthly_price=990_000,
    )

    t_bank_invoice_id = "3fa85f64-5717-4562-b3fc-2c963f66afa6"
    customer_facing_invoice_number = "100500"  # shown on PDF, stored on profile

    payment = await create_payment(
        amount=990_000,
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        provider_transaction_id=t_bank_invoice_id,  # UUID, NOT the invoice number
        plan_id=plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        description="Test T-Bank webhook",
        provider_data={"invoice_number": customer_facing_invoice_number},
    )

    profile = await create_legal_entity_profile(
        status=LegalEntityProfileStatusEnum.INVOICED,
        invoice_number=customer_facing_invoice_number,
        invoiced_via=PaymentProviderEnum.TBANK_BUSINESS,
    )

    # Real T-API InvoicePaidEvent payload — exactly two fields per the schema.
    body = orjson.dumps({"invoiceId": t_bank_invoice_id, "status": "PAID"})

    response = await test_client.post(
        "/webhook/payment/tbank",
        content=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": basic_auth_header("wh_user", "wh_pass")["Authorization"],
        },
    )

    assert response.status_code == 200

    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.paid_at is not None

    await db_session.refresh(profile)
    assert profile.status == LegalEntityProfileStatusEnum.PAID


async def test_tbank_webhook_with_wrong_basic_auth_returns_400(
    test_client,
    monkeypatch,
    tbank_config,
    basic_auth_header,
):
    tbank_config()

    body = orjson.dumps({"invoiceId": "3fa85f64-5717-4562-b3fc-2c963f66afa6", "status": "PAID"})

    response = await test_client.post(
        "/webhook/payment/tbank",
        content=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": basic_auth_header("wrong-user", "wrong-secret")["Authorization"],
        },
    )

    assert response.status_code == 400


async def test_tbank_webhook_missing_auth_returns_400(test_client, monkeypatch, tbank_config):
    tbank_config()

    body = orjson.dumps({"invoiceId": "3fa85f64-5717-4562-b3fc-2c963f66afa6", "status": "PAID"})

    response = await test_client.post(
        "/webhook/payment/tbank",
        content=body,
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400


async def test_tbank_webhook_malformed_json_returns_400(test_client, monkeypatch, tbank_config, basic_auth_header):
    tbank_config()

    response = await test_client.post(
        "/webhook/payment/tbank",
        content=b"not-valid-json",
        headers={
            "Content-Type": "application/json",
            "Authorization": basic_auth_header("wh_user", "wh_pass")["Authorization"],
        },
    )

    assert response.status_code == 400


async def test_tbank_webhook_for_unknown_invoice_returns_200(test_client, monkeypatch, tbank_config, basic_auth_header):
    tbank_config()

    body = orjson.dumps(
        {
            "invoiceId": "00000000-0000-0000-0000-000000000000",
            "status": "PAID",
        }
    )

    response = await test_client.post(
        "/webhook/payment/tbank",
        content=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": basic_auth_header("wh_user", "wh_pass")["Authorization"],
        },
    )

    assert response.status_code == 200


async def test_tbank_webhook_preserves_pdf_url_in_provider_data(
    test_client,
    db_session,
    monkeypatch,
    create_billing_plan,
    create_payment,
    tbank_config,
    basic_auth_header,
    patch_wire_provider,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"status": "PAID"})

    plan = await create_billing_plan(
        name="PDF Preservation Plan",
        slug=f"pdf-{uuid4().hex[:8]}",
        tier="sprout",
        monthly_price=990_000,
    )

    t_bank_invoice_id = "55555555-5555-5555-5555-555555555555"
    payment = await create_payment(
        amount=990_000,
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        provider_transaction_id=t_bank_invoice_id,
        plan_id=plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_data={
            "invoice_number": "1700000000000",
            "pdf_url": "https://business.tbank.ru/sme/invoices/abc.pdf",
            "incoming_invoice_url": "https://business.tbank.ru/sme/invoices/incoming/abc",
        },
    )

    body = orjson.dumps({"invoiceId": t_bank_invoice_id, "status": "PAID"})
    response = await test_client.post(
        "/webhook/payment/tbank",
        content=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": basic_auth_header("wh_user", "wh_pass")["Authorization"],
        },
    )
    assert response.status_code == 200

    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    # pdf_url and other invoice metadata preserved despite the webhook merging
    # event.metadata in.
    assert payment.provider_data is not None
    assert payment.provider_data["pdf_url"] == "https://business.tbank.ru/sme/invoices/abc.pdf"
    assert payment.provider_data["invoice_number"] == "1700000000000"
    assert payment.provider_data["incoming_invoice_url"] == "https://business.tbank.ru/sme/invoices/incoming/abc"
    # Plus the webhook event added its own metadata.
    assert payment.provider_data["invoice_id"] == t_bank_invoice_id
    assert payment.provider_data["status"] == "PAID"


async def test_tbank_webhook_duplicate_event_idempotent(
    test_client,
    db_session,
    monkeypatch,
    create_billing_plan,
    create_payment,
    tbank_config,
    basic_auth_header,
    patch_wire_provider,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"status": "PAID"})

    plan = await create_billing_plan(
        name="Idempotent Plan",
        slug=f"idem-{uuid4().hex[:8]}",
        tier="sprout",
        monthly_price=990_000,
    )

    t_bank_invoice_id = "11111111-1111-1111-1111-111111111111"
    payment = await create_payment(
        amount=990_000,
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        provider_transaction_id=t_bank_invoice_id,
        plan_id=plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    body = orjson.dumps({"invoiceId": t_bank_invoice_id, "status": "PAID"})
    headers = {
        "Content-Type": "application/json",
        "Authorization": basic_auth_header("wh_user", "wh_pass")["Authorization"],
    }

    # First delivery
    r1 = await test_client.post("/webhook/payment/tbank", content=body, headers=headers)
    assert r1.status_code == 200

    await db_session.refresh(payment)
    first_paid_at = payment.paid_at
    assert payment.status == PaymentStatusEnum.SUCCEEDED

    # Replay — handler short-circuits on already-succeeded check, no second commit.
    r2 = await test_client.post("/webhook/payment/tbank", content=body, headers=headers)
    assert r2.status_code == 200

    await db_session.refresh(payment)
    # paid_at should be unchanged — proof we didn't double-process.
    assert payment.paid_at == first_paid_at


async def test_replayed_webhook_cannot_credit_a_different_payment(
    test_client,
    monkeypatch,
    db_session,
    create_billing_plan,
    create_payment,
):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test-secret")
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_PUBLIC_ID", "pk_test")

    plan = await create_billing_plan(name="Replay Plan", slug=f"replay-{uuid4().hex[:8]}", monthly_price=990_000)
    paid = await create_payment(
        amount=990_000,
        status=PaymentStatusEnum.SUCCEEDED,
        provider_transaction_id="cp-replay-txn-1",
        description="Original, already succeeded",
    )
    victim = await create_payment(
        amount=990_000,
        status=PaymentStatusEnum.PENDING,
        provider_transaction_id=None,
        description="Unrelated pending payment",
    )

    body = orjson.dumps(
        {
            "TransactionId": "cp-replay-txn-1",
            "Amount": 9900.00,
            "Currency": "RUB",
            "Status": "Completed",
            "InvoiceId": str(victim.id),  # metadata redirected at the victim
            "JsonData": orjson.dumps({"plan_id": str(plan.id), "payment_id": str(victim.id)}).decode(),
        }
    )
    digest = hmac.new(b"test-secret", body, hashlib.sha256).digest()
    headers = {"Content-HMAC": b64encode(digest).decode(), "Content-Type": "application/json"}

    response = await test_client.post("/webhook/payment/cloudpayments", content=body, headers=headers)
    assert response.status_code == 200

    await db_session.refresh(victim)
    await db_session.refresh(paid)
    assert victim.status == PaymentStatusEnum.PENDING  # never credited by someone else's transaction
    assert paid.status == PaymentStatusEnum.SUCCEEDED
