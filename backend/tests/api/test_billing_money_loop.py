import hashlib
import hmac
from base64 import b64encode
from datetime import timedelta
from unittest.mock import patch
from uuid import UUID

import httpx2
import orjson
import pytest
import time_machine
from sqlalchemy import select, update

from src.enums.billing import (
    BalanceReasonEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider
from src.models.balance_entry import BalanceEntry
from src.models.billing import Invoice, Payment, Subscription
from src.services.subscription_renewal import process_subscription_renewal
from src.utils.time_utils import utcnow

SECRET = "money-loop-secret"
CHECKOUT_ID = "cp-order-1"
ISSUED_TOKEN = "cp-token-money-loop"
RENEWAL_TRANSACTION_ID = "770001"


class FakeCloudPayments:
    def __init__(self, decline: bool = False) -> None:
        self.decline = decline
        self.orders: list[dict] = []
        self.charges: list[dict] = []
        self.charge_headers: list[dict] = []

    def transport(self) -> httpx2.MockTransport:
        def handler(request: httpx2.Request) -> httpx2.Response:
            body = orjson.loads(request.content) if request.content else {}
            path = request.url.path
            if path == "/orders/create":
                self.orders.append(body)
                return httpx2.Response(
                    200,
                    json={
                        "Success": True,
                        "Model": {"Id": CHECKOUT_ID, "Url": f"https://pay.cp.invalid/{CHECKOUT_ID}"},
                    },
                )
            if path == "/payments/tokens/charge":
                self.charges.append(body)
                self.charge_headers.append(dict(request.headers))
                if self.decline:
                    return httpx2.Response(
                        200,
                        json={
                            "Success": False,
                            "Model": {
                                "TransactionId": int(RENEWAL_TRANSACTION_ID),
                                "Status": "Declined",
                                "CardHolderMessage": "Недостаточно средств",
                            },
                        },
                    )
                return httpx2.Response(
                    200,
                    json={
                        "Success": True,
                        "Model": {"TransactionId": int(RENEWAL_TRANSACTION_ID), "Status": "Completed"},
                    },
                )
            return httpx2.Response(404, json={"Success": False, "Message": f"unexpected path {path}"})

        return httpx2.MockTransport(handler)

    def provider(self) -> CloudPaymentsProvider:
        return CloudPaymentsProvider(transport=self.transport())


def _configure_cloudpayments(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", SECRET)
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_PUBLIC_ID", "pub-id")


def pay_notification(payment_id: str, amount_kopecks: int, token: str | None = ISSUED_TOKEN) -> bytes:
    body: dict = {
        "TransactionId": 660001,
        "Amount": amount_kopecks / 100,
        "Currency": "RUB",
        "InvoiceId": payment_id,
        "AccountId": "workspace",
        "Status": "Completed",
        "CardLastFour": "4242",
        "CardType": "MIR",
        "CardExpDate": "12/30",
    }
    if token is not None:
        body["Token"] = token
    return orjson.dumps(body)


def hmac_header(body: bytes) -> dict[str, str]:
    return {"Content-HMAC": b64encode(hmac.new(SECRET.encode(), body, hashlib.sha256).digest()).decode()}


async def subscribe_over_http(test_client, auth_headers, plan, fake: FakeCloudPayments) -> str:
    with patch("src.services.payment_purchase.create_card_provider", return_value=fake.provider()):
        response = await test_client.post(
            "/billing/subscribe",
            json={
                "plan_id": str(plan.id),
                "payment_provider": "cloudpayments",
                "success_url": "https://app.alloya.ru/ok",
                "fail_url": "https://app.alloya.ru/fail",
            },
            headers=auth_headers,
        )
    assert response.status_code == 201
    return response.json()["payment_id"]


async def deliver_pay_webhook(test_client, payment_id: str, amount_kopecks: int, token: str | None = ISSUED_TOKEN):
    body = pay_notification(payment_id, amount_kopecks, token)
    return await test_client.post(
        "/webhook/payment/cloudpayments",
        content=body,
        headers={**hmac_header(body), "Content-Type": "application/json"},
    )


async def load_subscription(db_session, workspace_id) -> Subscription:
    subscription = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == workspace_id))
    ).scalar_one()
    await db_session.refresh(subscription)
    return subscription


@pytest.mark.parametrize(
    "initial_status",
    [SubscriptionStatusEnum.TRIALING, SubscriptionStatusEnum.PAST_DUE, SubscriptionStatusEnum.CANCELLED],
)
async def test_the_whole_money_loop_from_checkout_to_autorenewal(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    monkeypatch,
    initial_status,
):
    _configure_cloudpayments(monkeypatch)
    plan = await create_billing_plan(slug="money-loop", monthly_price=2_990_000, included_minutes=1000)
    fake = FakeCloudPayments()

    if initial_status is not SubscriptionStatusEnum.TRIALING:
        await create_subscription(
            plan=plan,
            status=initial_status,
            current_period_end=utcnow() - timedelta(days=3),
        )
    before = await load_subscription(db_session, test_user.workspace_id)
    subscription_id = before.id
    assert before.status is initial_status
    overview = await test_client.get("/billing/overview", headers=auth_headers)
    assert overview.status_code == 200
    assert overview.json()["can_subscribe"] is True

    payment_id = await subscribe_over_http(test_client, auth_headers, plan, fake)
    assert fake.orders[0]["AccountId"] == str(test_user.workspace_id)
    assert fake.orders[0]["Amount"] == 29_900.0

    webhook = await deliver_pay_webhook(test_client, payment_id, plan.monthly_price)
    assert webhook.status_code == 200

    subscription = await load_subscription(db_session, test_user.workspace_id)
    assert subscription.id == subscription_id
    assert subscription.status == SubscriptionStatusEnum.ACTIVE
    assert subscription.provider_token == ISSUED_TOKEN

    subscription.credit_balance = 500_000
    await db_session.commit()
    period_end = subscription.current_period_end

    with (
        time_machine.travel(period_end + timedelta(minutes=1), tick=False),
        patch("src.services.subscription_renewal.create_card_provider", return_value=fake.provider()),
    ):
        result = await process_subscription_renewal(str(subscription.id))

    assert result["status"] == "renewed"

    charge = fake.charges[0]
    assert charge["Token"] == ISSUED_TOKEN
    assert charge["Amount"] == (plan.monthly_price - 500_000) / 100
    assert charge["TrInitiatorCode"] == 0
    assert charge["PaymentScheduled"] == 1
    assert charge["AccountId"] == str(test_user.workspace_id)
    assert fake.charge_headers[0]["x-request-id"] == charge["InvoiceId"]

    renewed = await load_subscription(db_session, test_user.workspace_id)
    assert renewed.status == SubscriptionStatusEnum.ACTIVE
    assert renewed.current_period_end > utcnow()
    assert renewed.credit_balance == 0

    renewal_payment = (
        await db_session.execute(
            select(Payment).where(
                Payment.subscription_id == renewed.id,
                Payment.status == PaymentStatusEnum.SUCCEEDED,
                Payment.provider_transaction_id == RENEWAL_TRANSACTION_ID,
            )
        )
    ).scalar_one()
    assert renewal_payment.amount == plan.monthly_price - 500_000

    debits = (
        (
            await db_session.execute(
                select(BalanceEntry).where(
                    BalanceEntry.subscription_id == renewed.id,
                    BalanceEntry.reason == BalanceReasonEnum.RENEWAL_CHARGE,
                )
            )
        )
        .scalars()
        .all()
    )
    assert [entry.delta_minor for entry in debits] == [-500_000]

    invoices = (await db_session.execute(select(Invoice).where(Invoice.subscription_id == renewed.id))).scalars().all()
    by_payment = {invoice.payment_id: invoice for invoice in invoices}

    assert len(invoices) == 2
    assert by_payment[renewal_payment.id].credit_applied == 500_000
    assert by_payment[UUID(payment_id)].credit_applied == 0


async def test_a_replayed_pay_webhook_never_activates_or_advances_twice(
    test_client, auth_headers, db_session, test_user, create_billing_plan, monkeypatch
):
    _configure_cloudpayments(monkeypatch)
    plan = await create_billing_plan(slug="money-loop-replay", monthly_price=990_000)
    fake = FakeCloudPayments()

    payment_id = await subscribe_over_http(test_client, auth_headers, plan, fake)
    first = await deliver_pay_webhook(test_client, payment_id, plan.monthly_price)
    assert first.status_code == 200

    subscription = await load_subscription(db_session, test_user.workspace_id)
    assert subscription.status == SubscriptionStatusEnum.ACTIVE
    period_end_after_first = subscription.current_period_end
    invoices_after_first = (
        (await db_session.execute(select(Invoice).where(Invoice.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )

    second = await deliver_pay_webhook(test_client, payment_id, plan.monthly_price)
    assert second.status_code == 200

    subscription = await load_subscription(db_session, test_user.workspace_id)
    assert subscription.current_period_end == period_end_after_first
    invoices = (
        (await db_session.execute(select(Invoice).where(Invoice.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert len(invoices) == len(invoices_after_first)

    payments = (
        (await db_session.execute(select(Payment).where(Payment.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert [p.status for p in payments] == [PaymentStatusEnum.SUCCEEDED]

    entries = (
        (await db_session.execute(select(BalanceEntry).where(BalanceEntry.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert entries == []


async def test_a_forged_webhook_signature_changes_nothing(
    test_client, auth_headers, db_session, test_user, create_billing_plan, monkeypatch
):
    _configure_cloudpayments(monkeypatch)
    plan = await create_billing_plan(slug="money-loop-forged", monthly_price=990_000)
    fake = FakeCloudPayments()
    payment_id = await subscribe_over_http(test_client, auth_headers, plan, fake)

    body = pay_notification(payment_id, plan.monthly_price)
    response = await test_client.post(
        "/webhook/payment/cloudpayments",
        content=body,
        headers={"Content-HMAC": "not-the-right-signature", "Content-Type": "application/json"},
    )

    assert response.status_code == 400
    payment = (await db_session.execute(select(Payment).where(Payment.id == payment_id))).scalar_one()
    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.PENDING

    subscription = await load_subscription(db_session, test_user.workspace_id)
    assert subscription.provider_token is None


async def test_a_declined_renewal_charge_refunds_the_reserved_credit(
    test_client, auth_headers, db_session, test_user, create_billing_plan, monkeypatch
):
    _configure_cloudpayments(monkeypatch)
    plan = await create_billing_plan(slug="money-loop-decline", monthly_price=2_990_000)
    fake = FakeCloudPayments()
    payment_id = await subscribe_over_http(test_client, auth_headers, plan, fake)
    await deliver_pay_webhook(test_client, payment_id, plan.monthly_price)

    subscription = await load_subscription(db_session, test_user.workspace_id)
    subscription.credit_balance = 500_000
    month_ago = utcnow() - timedelta(days=30)
    subscription.current_period_start = month_ago
    subscription.current_period_end = utcnow() - timedelta(days=3)
    await db_session.execute(update(Payment).where(Payment.id == UUID(payment_id)).values(created_at=month_ago))
    await db_session.commit()

    declining = FakeCloudPayments(decline=True)
    with patch("src.services.subscription_renewal.create_card_provider", return_value=declining.provider()):
        result = await process_subscription_renewal(str(subscription.id))

    assert result["status"] == "past_due"

    after = await load_subscription(db_session, test_user.workspace_id)
    assert after.status == SubscriptionStatusEnum.PAST_DUE
    assert after.credit_balance == 500_000
    assert after.next_retry_at is not None

    entries = (
        (
            await db_session.execute(
                select(BalanceEntry)
                .where(
                    BalanceEntry.subscription_id == after.id,
                    BalanceEntry.reason.in_(
                        [BalanceReasonEnum.RENEWAL_CHARGE, BalanceReasonEnum.RENEWAL_CHARGE_REFUND]
                    ),
                )
                .order_by(BalanceEntry.created_at)
            )
        )
        .scalars()
        .all()
    )
    assert [(e.reason, e.delta_minor) for e in entries] == [
        (BalanceReasonEnum.RENEWAL_CHARGE, -500_000),
        (BalanceReasonEnum.RENEWAL_CHARGE_REFUND, 500_000),
    ]
