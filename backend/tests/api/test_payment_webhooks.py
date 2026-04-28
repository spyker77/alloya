import base64
import hashlib
import hmac
from base64 import b64encode
from uuid import uuid4

import orjson

from src.enums.billing import PaymentProviderEnum, PaymentStatusEnum
from src.enums.common import CurrencyEnum


def _basic_auth_header(shop_id: str, secret: str) -> str:
    creds = base64.b64encode(f"{shop_id}:{secret}".encode()).decode()
    return f"Basic {creds}"


async def test_cloudpayments_valid_webhook_returns_code_0(
    test_client,
    db_session,
    test_user,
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


async def test_bepaid_valid_webhook_returns_200(test_client, db_session, test_user, monkeypatch, create_payment):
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
            "Authorization": _basic_auth_header("shop-wh-test", "secret-wh-test"),
        },
    )

    assert response.status_code == 200
    # bePaid expects empty 200, not JSON.
    assert response.text == ""


async def test_bepaid_invalid_credentials_returns_400(test_client, monkeypatch):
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
            "Authorization": _basic_auth_header("wrong-shop", "wrong-secret"),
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


async def test_bepaid_malformed_json_returns_400(test_client, monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "shop-wh-test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "secret-wh-test")

    response = await test_client.post(
        "/webhook/payment/bepaid",
        content=b"not-valid-json",
        headers={
            "Content-Type": "application/json",
            "Authorization": _basic_auth_header("shop-wh-test", "secret-wh-test"),
        },
    )

    assert response.status_code == 400
