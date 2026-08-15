import pytest
from sqlalchemy import select

from src.config import CONFIG
from src.enums.billing import (
    BalanceReasonEnum,
    BillingIntervalEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.infrastructure.payments.base import WebhookEvent, WebhookEventType
from src.models.billing import Subscription
from src.services.ledger import apply_balance_delta
from src.services.payment import PaymentService
from src.services.subscription_renewal import _billing_link, process_subscription_renewal
from src.services.subscription_state import ALLOWED_TRANSITIONS, IllegalTransition, transition
from src.utils.time_utils import utcnow


@pytest.mark.parametrize(
    ("start", "target"),
    sorted(
        ((s, t) for s, targets in ALLOWED_TRANSITIONS.items() for t in targets), key=lambda p: (p[0].value, p[1].value)
    ),
    ids=lambda v: v.value if hasattr(v, "value") else str(v),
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
    assert _billing_link() == f"{CONFIG.PUBLIC_BASE_URL}/dashboard/settings?tab=billing"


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
async def test_a_lapsed_customer_can_still_start_a_checkout(db_session, create_subscription, test_user, lapsed):
    sub = await create_subscription(status=lapsed)

    with pytest.raises(ValueError) as refused:
        await PaymentService(db_session).create_checkout(
            workspace_id=sub.workspace_id,
            plan_id=sub.plan_id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email=test_user.user.email,
            success_url="https://alloya.ru/ok",
            fail_url="https://alloya.ru/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )

    assert "активная подписка" not in str(refused.value)


async def test_an_active_subscription_is_sent_to_change_plan_instead(db_session, create_subscription, test_user):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)

    with pytest.raises(ValueError, match="активная подписка"):
        await PaymentService(db_session).create_checkout(
            workspace_id=sub.workspace_id,
            plan_id=sub.plan_id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email=test_user.user.email,
            success_url="https://alloya.ru/ok",
            fail_url="https://alloya.ru/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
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
