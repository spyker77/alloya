import inspect
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx2
import orjson
import pytest
from sqlalchemy import select

from src.config import CONFIG
from src.enums.billing import (
    BalanceReasonEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.notification import NotificationEventEnum
from src.infrastructure.payments.base import WebhookEvent, WebhookEventType
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider
from src.models.billing import Subscription
from src.services import subscription_cancel
from src.services.billing import CallUsage, can_workspace_make_calls, capture_call_billing, settle_call_usage
from src.services.ledger import apply_balance_delta
from src.services.payment import PaymentService
from src.services.payment_errors import ActiveSubscriptionExists
from src.services.subscription_cancel import cancel_subscription, suspend_subscription
from src.services.subscription_renewal import process_subscription_renewal
from src.services.subscription_state import ALLOWED_TRANSITIONS, IllegalTransition, transition
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.time_utils import utcnow


@pytest.mark.parametrize(
    ("start", "target"),
    sorted(
        ((s, t) for s, targets in ALLOWED_TRANSITIONS.items() for t in targets), key=lambda p: (p[0].value, p[1].value)
    ),
    ids=lambda v: v.value if hasattr(v, "value") else str(v),
)
@pytest.mark.breaks_money_specification(
    "drives the raw transition matrix, not a lifecycle: no caller stamps a retry here"
)
async def test_every_declared_transition_is_permitted(create_subscription, start, target):
    sub = await create_subscription(status=start)

    assert transition(sub, target, "matrix") is True
    assert sub.status == target


async def test_an_undeclared_transition_is_refused(create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.TRIALING)

    with pytest.raises(IllegalTransition):
        transition(sub, SubscriptionStatusEnum.PAST_DUE, "matrix")


async def test_restating_the_current_status_is_a_harmless_noop(create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)

    assert transition(sub, SubscriptionStatusEnum.ACTIVE, "matrix") is False


async def test_an_abandoned_upgrade_does_not_suspend_a_paid_customer(
    db_session,
    test_user,
    create_subscription,
    create_payment,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    payment = await create_payment(
        provider_transaction_id="txn-abandoned-upgrade",
        amount=100_000,
        plan_id=sub.plan_id,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        status=PaymentStatusEnum.PENDING,
    )
    await db_session.flush()

    await PaymentService(db_session).process_payment_webhook(
        _failed_event(payment.provider_transaction_id),
        PaymentProviderEnum.CLOUDPAYMENTS,
    )

    updated = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert updated.status == SubscriptionStatusEnum.ACTIVE


def test_the_dunning_email_links_to_a_page_that_exists():
    assert f"{CONFIG.PUBLIC_BASE_URL}/dashboard/settings?tab=billing" == CONFIG.BILLING_URL


def _failed_event(transaction_id: str):
    return WebhookEvent(
        event_type=WebhookEventType.PAYMENT_FAILED,
        provider_transaction_id=transaction_id,
        amount=100_000,
        currency="RUB",
        metadata={"error": "card declined"},
    )


@pytest.mark.parametrize(
    "lapsed",
    [SubscriptionStatusEnum.PAST_DUE, SubscriptionStatusEnum.CANCELLED],
    ids=lambda s: s.value,
)
async def test_a_lapsed_customer_can_still_start_a_checkout(
    db_session,
    create_subscription,
    test_user,
    lapsed,
    monkeypatch,
):
    sub = await create_subscription(status=lapsed, current_period_end=utcnow() - timedelta(days=3))
    orders = []

    def cloudpayments(request: httpx2.Request) -> httpx2.Response:
        orders.append(orjson.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "Success": True,
                "Model": {"Id": "cp-order-1", "Url": "https://orders.cloudpayments.ru/d/cp-order-1"},
            },
        )

    monkeypatch.setattr(
        "src.services.payment_purchase.create_card_provider",
        lambda _: CloudPaymentsProvider(transport=httpx2.MockTransport(cloudpayments)),
    )

    checkout = await PaymentService(db_session).create_checkout(
        workspace_id=sub.workspace_id,
        plan_id=sub.plan_id,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        customer_email=test_user.user.email,
        success_url="https://alloya.ru/ok",
        fail_url="https://alloya.ru/fail",
    )

    assert checkout.redirect_url == "https://orders.cloudpayments.ru/d/cp-order-1"
    assert [order["InvoiceId"] for order in orders] == [str(checkout.payment_id)]


async def test_an_active_subscription_is_sent_to_change_plan_instead(db_session, create_subscription, test_user):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)

    with pytest.raises(ActiveSubscriptionExists):
        await PaymentService(db_session).create_checkout(
            workspace_id=sub.workspace_id,
            plan_id=sub.plan_id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email=test_user.user.email,
            success_url="https://alloya.ru/ok",
            fail_url="https://alloya.ru/fail",
        )


async def test_a_wire_renewal_covered_by_credit_restores_service(db_session, create_subscription):
    sub = await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        current_period_end=utcnow(),
    )
    await apply_balance_delta(db_session, sub, 10_000_000, BalanceReasonEnum.TOPUP)
    await db_session.commit()

    result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "wire_renewed_via_credit"
    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert refreshed.status == SubscriptionStatusEnum.ACTIVE


async def test_cancelling_notifies_the_owner_that_service_has_ended(create_subscription, db_session):
    subscription = await create_subscription()

    with patch("src.taskiq.tasks.notification.dispatch_notification_task.kiq", new_callable=AsyncMock) as notify:
        await cancel_subscription(db_session, subscription, "test")

    assert subscription.status == SubscriptionStatusEnum.CANCELLED
    assert subscription.cancelled_at is not None
    notify.assert_awaited_once()
    assert notify.await_args.kwargs["event"] == NotificationEventEnum.BILLING_CANCELLED.value


async def test_cancelling_twice_notifies_once(create_subscription, db_session):
    subscription = await create_subscription()

    with patch("src.taskiq.tasks.notification.dispatch_notification_task.kiq", new_callable=AsyncMock) as notify:
        await cancel_subscription(db_session, subscription, "first")
        await cancel_subscription(db_session, subscription, "retried task")

    assert notify.await_count == 1


async def test_a_broker_outage_never_blocks_the_cancellation(create_subscription, db_session):
    subscription = await create_subscription()

    with patch(
        "src.taskiq.tasks.notification.dispatch_notification_task.kiq",
        new_callable=AsyncMock,
        side_effect=RuntimeError("broker down"),
    ):
        await cancel_subscription(db_session, subscription, "broker outage")

    assert subscription.status == SubscriptionStatusEnum.CANCELLED
    assert subscription.cancelled_at is not None


def test_every_cancellation_writes_through_the_chokepoint():
    src = Path(inspect.getfile(subscription_cancel)).parent
    offenders = []
    for path in sorted(src.glob("*.py")):
        if path.name == "subscription_cancel.py":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "transition(" in line and "CANCELLED" in line:
                offenders.append(f"{path.name}:{number} {line.strip()}")

    assert offenders == []


async def test_a_call_delivered_before_cancellation_is_still_billed(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_call,
):
    sub = await create_subscription(credit_balance=5_000_000, cycle_bundle_seconds_used=60_000)
    call = await create_call(started_at=utcnow())
    await capture_call_billing(db_session, call)
    transition(sub, SubscriptionStatusEnum.CANCELLED, "cancelled after call started")
    await db_session.commit()

    charged = await settle_call_usage(CallUsage(workspace_id=test_user.workspace_id, call_id=call.id, seconds=600))

    assert charged > 0


async def test_a_suspended_customer_is_refused_even_with_money_on_the_wallet(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
):
    subscription = await create_subscription(
        status=SubscriptionStatusEnum.ACTIVE,
        credit_balance=500_000,
        current_period_end=utcnow() - timedelta(days=10),
    )
    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock):
        await suspend_subscription(db_session, subscription, "renewal exhausted retries")

    allowed, reason = await can_workspace_make_calls(db_session, test_user.workspace_id)

    assert allowed is False
    assert reason != ""
