from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from src.enums.billing import (
    BillingIntervalEnum,
    InvoiceStatusEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import CurrencyEnum
from src.enums.conversion import ConversionGoalEnum
from src.enums.notification import NotificationEventEnum
from src.infrastructure.payments.base import ChargeResult, CheckoutResult, WebhookEvent
from src.models.billing import Invoice, Payment, PaymentMethod, Subscription
from src.models.conversion_event import ConversionEvent
from src.models.workspace import Workspace
from src.services.billing import can_workspace_make_calls
from src.services.invoice import InvoiceService
from src.services.payment import PaymentService
from src.services.subscription_renewal import (
    _billing_link,
    _build_cancellation_payload,
    _build_dunning_payload,
    process_subscription_renewal,
)
from src.taskiq.tasks.billing import (
    check_subscription_renewals_task,
    process_subscription_renewal_task,
    retry_past_due_subscriptions_task,
)
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.currency import format_amount
from src.utils.time_utils import utcnow


async def test_bepaid_webhook_creates_subscription_via_payment_fields(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
):
    service = PaymentService(db_session)
    payment = await create_payment(
        provider_transaction_id="bp-txn-sub-1",
        payment_provider=PaymentProviderEnum.BEPAID,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    # BePaid webhook: metadata only has tracking_id, NO plan_id.
    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="bp-txn-sub-1",
        amount=990_000,
        currency="RUB",
        metadata={"tracking_id": str(payment.id)},
        token="tok_bepaid_recurring",
        card_last_four="5555",
        card_brand="Mastercard",
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.BEPAID)

    assert payment.status == PaymentStatusEnum.SUCCEEDED
    sub = await service.get_subscription(test_user.workspace_id)
    assert sub is not None
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.plan_id == test_billing_plan.id


async def test_bepaid_webhook_saves_payment_method(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
):
    service = PaymentService(db_session)
    payment = await create_payment(
        provider_transaction_id="bp-txn-pm-1",
        payment_provider=PaymentProviderEnum.BEPAID,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="bp-txn-pm-1",
        amount=990_000,
        currency="RUB",
        metadata={"tracking_id": str(payment.id)},
        token="tok_bepaid_card",
        card_last_four="9876",
        card_brand="Mastercard",
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.BEPAID)

    methods = await service.list_payment_methods(test_user.workspace_id)
    assert len(methods) == 1
    assert (
        service.crypto.decrypt_string(methods[0].provider_token_encrypted, methods[0].encryption_key_version)
        == "tok_bepaid_card"
    )
    assert methods[0].card_last_four == "9876"
    assert methods[0].payment_provider == PaymentProviderEnum.BEPAID


async def test_payment_without_plan_context_leaves_trial_subscription_untouched(
    db_session,
    test_user,
    create_payment,
):
    service = PaymentService(db_session)
    payment = await create_payment(provider_transaction_id="txn-no-plan-ctx")

    # Snapshot the trial sub created by signup.
    trial_before = await service.get_subscription(test_user.workspace_id)
    assert trial_before is not None
    assert trial_before.status == SubscriptionStatusEnum.TRIALING

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-no-plan-ctx",
        amount=990_000,
        currency="RUB",
        metadata={},
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    assert payment.status == PaymentStatusEnum.SUCCEEDED
    sub_after = await service.get_subscription(test_user.workspace_id)
    assert sub_after is not None
    assert sub_after.id == trial_before.id
    assert sub_after.status == SubscriptionStatusEnum.TRIALING


async def test_checkout_stores_plan_context_on_payment(
    db_session,
    test_user,
    test_billing_plan,
):
    service = PaymentService(db_session)
    mock_result = AsyncMock()
    mock_result.success = True
    mock_result.checkout_token = "tok_ctx"
    mock_result.redirect_url = "https://pay.example.com/tok_ctx"
    mock_result.provider_payment_id = "prov_1"
    mock_provider = AsyncMock()
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.payment.create_payment_provider", return_value=mock_provider),
        patch("src.services.payment.CONFIG") as mock_config,
    ):
        mock_config.DOMAIN = "api.alloya.ru"
        result = await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=test_billing_plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="test@example.com",
            success_url="https://app.alloya.ru/ok",
            fail_url="https://app.alloya.ru/fail",
            billing_interval=BillingIntervalEnum.YEARLY,
        )

    # Verify the payment record has plan context.
    db_result = await db_session.execute(select(Payment).where(Payment.id == result.payment_id))
    payment = db_result.scalar_one()
    assert payment.plan_id == test_billing_plan.id
    assert payment.billing_interval == BillingIntervalEnum.YEARLY


async def test_bepaid_yearly_webhook_creates_correct_subscription(
    db_session,
    test_user,
    create_billing_plan,
    create_payment,
):
    plan = await create_billing_plan(slug="bp-yearly", yearly_price=9_900_000)
    payment = await create_payment(
        provider_transaction_id="bp-txn-yearly",
        payment_provider=PaymentProviderEnum.BEPAID,
        amount=9_900_000,
        plan_id=plan.id,
        billing_interval=BillingIntervalEnum.YEARLY,
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="bp-txn-yearly",
        amount=9_900_000,
        currency="RUB",
        metadata={"tracking_id": str(payment.id)},
    )

    service = PaymentService(db_session)
    await service.process_payment_webhook(event, PaymentProviderEnum.BEPAID)

    sub = await service.get_subscription(test_user.workspace_id)
    assert sub is not None
    assert sub.billing_interval == BillingIntervalEnum.YEARLY


async def test_monthly_to_yearly_charges_full_yearly_price(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(
        slug="interval-switch",
        monthly_price=100_000,
        yearly_price=1_000_000,
    )
    now = utcnow()
    sub = await create_subscription(
        plan=plan,
        billing_interval=BillingIntervalEnum.MONTHLY,
        current_period_start=now - timedelta(days=15),
        current_period_end=now + timedelta(days=15),
    )
    await create_payment_method()

    mock_charge = ChargeResult(success=True, provider_transaction_id="txn-interval-1")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_charge)

    service = PaymentService(db_session)
    with patch("src.services.payment.create_payment_provider", return_value=mock_provider):
        result = await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=plan.id,
            billing_interval=BillingIntervalEnum.YEARLY,
        )

    assert result.amount_charged > 0
    assert result.amount_charged > 500_000  # must be large, not micro-prorated

    # Subscription should have a new yearly period starting now.
    refreshed = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated_sub = refreshed.scalar_one()
    assert updated_sub.billing_interval == BillingIntervalEnum.YEARLY
    period_length = (updated_sub.current_period_end - updated_sub.current_period_start).days
    assert period_length >= 360  # ~1 year


async def test_change_plan_debounces_concurrent_charge(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    # Double-click must not double-charge: an in-flight PENDING plan-change charge blocks the second attempt.
    cheap = await create_billing_plan(slug=f"cheap-{uuid4().hex[:8]}", monthly_price=100_000)
    pricey = await create_billing_plan(slug=f"pricey-{uuid4().hex[:8]}", monthly_price=900_000)
    now = utcnow()
    sub = await create_subscription(
        plan=cheap,
        billing_interval=BillingIntervalEnum.MONTHLY,
        current_period_start=now - timedelta(days=5),
        current_period_end=now + timedelta(days=25),
    )
    await create_payment_method()

    # Simulate the first click's in-flight PENDING charge (committed before the slow provider call).
    db_session.add(
        Payment(
            workspace_id=test_user.workspace_id,
            subscription_id=sub.id,
            amount=500_000,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.PENDING,
            payment_provider=sub.payment_provider,
            description="Plan change: in flight",
        )
    )
    await db_session.commit()

    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock()
    service = PaymentService(db_session)
    with (
        patch("src.services.payment.create_payment_provider", return_value=mock_provider),
        pytest.raises(ValueError, match="уже выполняется"),
    ):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=pricey.id,
            billing_interval=BillingIntervalEnum.MONTHLY,
        )

    mock_provider.charge_token.assert_not_called()


async def test_yearly_to_monthly_credits_remaining(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(
        slug="interval-down",
        monthly_price=100_000,
        yearly_price=1_000_000,
    )
    now = utcnow()
    # 11 months remaining on yearly plan.
    await create_subscription(
        plan=plan,
        billing_interval=BillingIntervalEnum.YEARLY,
        current_period_start=now - timedelta(days=30),
        current_period_end=now + timedelta(days=335),
    )
    await create_payment_method()

    service = PaymentService(db_session)
    result = await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    assert result.amount_charged == 0  # downgrade -- no charge
    assert result.credit_applied > 500_000  # large credit


async def test_downgrade_does_not_emit_paid_conversion(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    workspace = await db_session.get(Workspace, test_user.workspace_id)
    workspace.attribution = {"ym_client_id": "111"}
    await db_session.flush()

    plan = await create_billing_plan(slug="downgrade-noconv", monthly_price=100_000, yearly_price=1_000_000)
    now = utcnow()
    await create_subscription(
        plan=plan,
        billing_interval=BillingIntervalEnum.YEARLY,
        current_period_start=now - timedelta(days=30),
        current_period_end=now + timedelta(days=335),
    )
    await create_payment_method()

    result = await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    assert result.credit_applied > 0

    paid_conversions = (
        await db_session.execute(
            select(func.count())
            .select_from(ConversionEvent)
            .where(
                ConversionEvent.workspace_id == test_user.workspace_id,
                ConversionEvent.goal == ConversionGoalEnum.PAID_SUBSCRIPTION,
            )
        )
    ).scalar()
    assert paid_conversions == 0


async def test_same_interval_uses_original_proration(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    old_plan = await create_billing_plan(slug="same-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="same-new", monthly_price=200_000)
    now = utcnow()
    sub = await create_subscription(
        plan=old_plan,
        billing_interval=BillingIntervalEnum.MONTHLY,
        current_period_start=now - timedelta(days=15),
        current_period_end=now + timedelta(days=15),
    )
    await create_payment_method()

    mock_charge = ChargeResult(success=True, provider_transaction_id="txn-same-1")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_charge)

    service = PaymentService(db_session)
    with patch("src.services.payment.create_payment_provider", return_value=mock_provider):
        result = await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=new_plan.id,
            billing_interval=BillingIntervalEnum.MONTHLY,
        )

    assert result.amount_charged > 0
    assert result.amount_charged < 200_000  # Should be prorated, not full

    # Period should NOT be reset for same-interval changes.
    refreshed = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated_sub = refreshed.scalar_one()
    period_length = (updated_sub.current_period_end - updated_sub.current_period_start).days
    assert period_length <= 31  # Still a monthly period


async def test_change_plan_commits_pending_payment_before_charge(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    old_plan = await create_billing_plan(slug="lock-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="lock-new", monthly_price=300_000)
    now = utcnow()
    await create_subscription(
        plan=old_plan,
        billing_interval=BillingIntervalEnum.MONTHLY,
        current_period_start=now - timedelta(days=15),
        current_period_end=now + timedelta(days=15),
    )
    await create_payment_method()

    pending_seen_at_charge: list[int] = []

    async def _charge(**kwargs):
        rows = await db_session.execute(
            select(Payment).where(
                Payment.workspace_id == test_user.workspace_id,
                Payment.status == PaymentStatusEnum.PENDING,
            )
        )
        pending_seen_at_charge.extend(p.amount for p in rows.scalars().all())
        return ChargeResult(success=True, provider_transaction_id="txn-lock-1")

    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(side_effect=_charge)

    service = PaymentService(db_session)
    with patch("src.services.payment.create_payment_provider", return_value=mock_provider):
        result = await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=new_plan.id,
            billing_interval=BillingIntervalEnum.MONTHLY,
        )

    assert result.amount_charged > 0
    assert result.amount_charged in pending_seen_at_charge  # PENDING row was already committed at charge time
    final = await db_session.execute(select(Payment).where(Payment.workspace_id == test_user.workspace_id))
    assert PaymentStatusEnum.SUCCEEDED in [p.status for p in final.scalars().all()]


async def test_first_failure_sets_retry_schedule(
    db_session,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="retry-1")
    sub = await create_subscription(plan=plan)
    await create_payment_method()

    mock_result = ChargeResult(success=False, error="Insufficient funds")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider):
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "failed"
    assert result["retry_count"] == 1

    refreshed = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated = refreshed.scalar_one()
    assert updated.status == SubscriptionStatusEnum.PAST_DUE
    assert updated.retry_count == 1
    assert updated.next_retry_at is not None
    # First retry in ~1 day.
    delta = updated.next_retry_at - utcnow()
    assert timedelta(hours=20) < delta < timedelta(hours=28)


async def test_second_failure_increases_backoff(
    db_session,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="retry-2")
    sub = await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.PAST_DUE,
        retry_count=1,
        next_retry_at=utcnow() - timedelta(hours=1),
    )
    await create_payment_method()

    mock_result = ChargeResult(success=False, error="Card declined")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider):
        result = await process_subscription_renewal(str(sub.id))

    assert result["retry_count"] == 2

    refreshed = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated = refreshed.scalar_one()
    # Second retry in ~3 days.
    delta = updated.next_retry_at - utcnow()
    assert timedelta(days=2) < delta < timedelta(days=4)


async def test_max_retries_auto_cancels(
    db_session,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="retry-max")
    sub = await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.PAST_DUE,
        retry_count=4,  # Already exhausted all 4 retries
        next_retry_at=utcnow() - timedelta(hours=1),
    )
    await create_payment_method()

    mock_result = ChargeResult(success=False, error="Still declined")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider):
        await process_subscription_renewal(str(sub.id))

    refreshed = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated = refreshed.scalar_one()
    assert updated.status == SubscriptionStatusEnum.CANCELLED
    assert updated.cancelled_at is not None
    assert updated.next_retry_at is None


async def test_successful_retry_resets_dunning_state(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="retry-ok")
    sub = await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.PAST_DUE,
        retry_count=2,
        next_retry_at=utcnow() - timedelta(hours=1),
    )
    await create_payment_method()

    mock_result = ChargeResult(success=True, provider_transaction_id="txn-retry-ok")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider):
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "renewed"


async def test_past_due_subscription_is_retried(
    db_session,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="retry-past-due")
    sub = await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.PAST_DUE,
        retry_count=1,
        next_retry_at=utcnow() - timedelta(hours=1),
    )
    await create_payment_method()

    mock_result = ChargeResult(success=True, provider_transaction_id="txn-pd-retry")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider):
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "renewed"


# Dunning notifications — guard against silent dunning or wrong-state notifies.
async def test_first_failure_dispatches_past_due_notification(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="dunning-first", monthly_price=150_000)
    sub = await create_subscription(plan=plan)
    await create_payment_method()

    mock_result = ChargeResult(success=False, error="Insufficient funds")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider),
        patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as mock_kiq,
    ):
        await process_subscription_renewal(str(sub.id))

    # Exactly one dispatch, to the workspace owner, for BILLING_PAST_DUE.
    assert mock_kiq.await_count == 1
    call_kwargs = mock_kiq.await_args.kwargs
    assert call_kwargs["user_id"] == str(test_user.user.id)
    assert call_kwargs["event"] == NotificationEventEnum.BILLING_PAST_DUE.value
    # Subject references the dunning event.
    assert "не прошёл" in call_kwargs["subject"].lower() or "не прошел" in call_kwargs["subject"].lower()
    # Body mentions the amount, plan name, next retry, and attempts remaining.
    body = call_kwargs["body_text"]
    assert "1500" in body  # 150_000 kopecks rendered as 1500 ₽
    assert plan.name in body
    assert "Insufficient funds" in body  # error surfaced to customer
    # retry_count becomes 1 → 3 retries remain (schedule has 4 slots).
    assert "Осталось попыток: 3" in body
    # Link points at the customer billing page under CONFIG.PUBLIC_BASE_URL.
    assert call_kwargs["link"] is not None
    assert "/dashboard/billing" in call_kwargs["link"]


async def test_second_failure_notification_shows_fewer_attempts_remaining(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="dunning-second")
    sub = await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.PAST_DUE,
        retry_count=1,
        next_retry_at=utcnow() - timedelta(hours=1),
    )
    await create_payment_method()

    mock_result = ChargeResult(success=False, error="Card declined")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider),
        patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as mock_kiq,
    ):
        await process_subscription_renewal(str(sub.id))

    assert mock_kiq.await_count == 1
    body = mock_kiq.await_args.kwargs["body_text"]
    # retry_count becomes 2 → 2 retries remain.
    assert "Осталось попыток: 2" in body


async def test_max_retries_dispatches_cancellation_notification(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="dunning-cancel")
    sub = await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.PAST_DUE,
        retry_count=4,  # already exhausted all 4 retries
        next_retry_at=utcnow() - timedelta(hours=1),
    )
    await create_payment_method()

    mock_result = ChargeResult(success=False, error="Still declined")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider),
        patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as mock_kiq,
    ):
        await process_subscription_renewal(str(sub.id))

    assert mock_kiq.await_count == 1
    call_kwargs = mock_kiq.await_args.kwargs
    assert call_kwargs["user_id"] == str(test_user.user.id)
    assert call_kwargs["event"] == NotificationEventEnum.BILLING_CANCELLED.value
    # Cancellation body references the plan and the total attempts.
    body = call_kwargs["body_text"]
    assert plan.name in body
    assert "5" in body  # retry_count=4 → increment → 5 failed attempts


async def test_no_payment_method_dispatches_past_due_notification(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    # Subscription with a provider set but no saved payment method —
    # the renewal task should transition to PAST_DUE AND notify the owner.
    plan = await create_billing_plan(slug="dunning-no-pm")
    sub = await create_subscription(plan=plan)
    # Deliberately do NOT create a payment method.

    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "past_due"
    assert result["reason"] == "no_payment_method"
    assert mock_kiq.await_count == 1
    call_kwargs = mock_kiq.await_args.kwargs
    assert call_kwargs["user_id"] == str(test_user.user.id)
    assert call_kwargs["event"] == NotificationEventEnum.BILLING_PAST_DUE.value
    assert "платёжный метод" in call_kwargs["body_text"].lower() or "платежный" in call_kwargs["body_text"].lower()


async def test_successful_renewal_does_not_dispatch_dunning_notification(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="dunning-noop")
    sub = await create_subscription(plan=plan)
    await create_payment_method()

    mock_result = ChargeResult(success=True, provider_transaction_id="txn-dn-noop")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider),
        patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as mock_kiq,
    ):
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "renewed"
    # Happy path: no dunning messages.
    mock_kiq.assert_not_awaited()


async def test_successful_retry_does_not_dispatch_dunning_notification(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="dunning-retry-ok")
    sub = await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.PAST_DUE,
        retry_count=2,
        next_retry_at=utcnow() - timedelta(hours=1),
    )
    await create_payment_method()

    mock_result = ChargeResult(success=True, provider_transaction_id="txn-dn-retry-ok")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider),
        patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as mock_kiq,
    ):
        await process_subscription_renewal(str(sub.id))

    mock_kiq.assert_not_awaited()


async def test_dunning_notification_enqueue_failure_does_not_rollback_billing(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="dunning-broker-down")
    sub = await create_subscription(plan=plan)
    await create_payment_method()

    mock_result = ChargeResult(success=False, error="Insufficient funds")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    broken_kiq = AsyncMock(side_effect=RuntimeError("broker down"))

    with (
        patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider),
        patch.object(dispatch_notification_task, "kiq", broken_kiq),
    ):
        result = await process_subscription_renewal(str(sub.id))

    # Broker blew up, but the renewal still reported the failure cleanly.
    assert result["status"] == "failed"
    assert result["retry_count"] == 1

    refreshed = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated = refreshed.scalar_one()
    # State transition persisted despite the notification failure.
    assert updated.status == SubscriptionStatusEnum.PAST_DUE
    assert updated.retry_count == 1
    assert updated.next_retry_at is not None


async def test_dunning_notification_skipped_when_no_active_owner(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="dunning-no-owner")
    sub = await create_subscription(plan=plan)
    await create_payment_method()
    test_user.user.is_active = False
    await db_session.flush()

    mock_result = ChargeResult(success=False, error="Insufficient funds")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider),
        patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as mock_kiq,
    ):
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "failed"
    mock_kiq.assert_not_awaited()
    # Billing state was still updated — dunning is orthogonal to money.
    refreshed = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    assert refreshed.scalar_one().status == SubscriptionStatusEnum.PAST_DUE


async def test_webhook_success_resets_retry_state(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
    create_subscription,
):
    service = PaymentService(db_session)
    await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        retry_count=3,
        next_retry_at=utcnow() + timedelta(days=5),
    )
    await create_payment(
        provider_transaction_id="txn-wh-reset",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-wh-reset",
        amount=990_000,
        currency="RUB",
        metadata={},
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    refreshed = await db_session.execute(
        select(Subscription).where(Subscription.workspace_id == test_user.workspace_id)
    )
    updated = refreshed.scalar_one()
    assert updated.status == SubscriptionStatusEnum.ACTIVE
    assert updated.retry_count == 0
    assert updated.next_retry_at is None


@pytest.mark.parametrize(
    "status",
    [SubscriptionStatusEnum.ACTIVE, SubscriptionStatusEnum.PAST_DUE],
)
async def test_paid_subscription_allows_calls(test_user, create_subscription, status):
    await create_subscription(status=status)
    allowed, reason = await can_workspace_make_calls(test_user.workspace_id)
    assert allowed is True
    assert reason == ""


async def test_fresh_signup_gets_trialing_subscription_and_can_call(test_user):
    allowed, reason = await can_workspace_make_calls(test_user.workspace_id)
    assert allowed is True, reason


async def test_workspace_with_no_subscription_blocked(test_user, db_session):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()
    allowed, reason = await can_workspace_make_calls(test_user.workspace_id)
    assert allowed is False
    assert "subscribe" in reason.lower()


async def test_db_error_blocks_call(test_user):
    with patch("src.services.billing.db_context", side_effect=RuntimeError("db down")):
        allowed, reason = await can_workspace_make_calls(test_user.workspace_id)
    assert allowed is False
    assert "unavailable" in reason.lower()


# Edge cases and integration scenarios
async def test_checkout_with_existing_subscription_rejected(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="double-checkout")
    await create_subscription(plan=plan)
    service = PaymentService(db_session)

    with pytest.raises(ValueError, match="уже есть активная подписка"):
        await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="test@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_create_checkout_locks_workspace_before_duplicate_check(
    db_session,
    test_user,
    test_billing_plan,
):
    service = PaymentService(db_session)
    captured_sql: list[str] = []
    original_execute = db_session.execute

    async def _spy(clause, *args, **kwargs):
        # ``str(clause)`` renders the compiled SQL with the default dialect,
        # which includes ``FOR UPDATE`` when ``with_for_update()`` was applied.
        captured_sql.append(str(clause))
        return await original_execute(clause, *args, **kwargs)

    db_session.execute = _spy

    mock_result = CheckoutResult(
        success=True,
        checkout_token="tok_test",
        redirect_url="https://pay.example.com/tok_test",
        provider_payment_id="prov_test",
    )
    mock_provider = AsyncMock()
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.payment.create_payment_provider", return_value=mock_provider),
        patch("src.services.payment.CONFIG") as mock_config,
    ):
        mock_config.DOMAIN = "api.alloya.ru"
        await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=test_billing_plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="test@example.com",
            success_url="https://app.alloya.ru/ok",
            fail_url="https://app.alloya.ru/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )

    ws_lock_idx = next(
        (i for i, s in enumerate(captured_sql) if "workspaces" in s and "FOR UPDATE" in s),
        None,
    )
    sub_read_idx = next(
        (i for i, s in enumerate(captured_sql) if "FROM subscriptions" in s),
        None,
    )
    assert ws_lock_idx is not None, (
        "create_checkout must issue SELECT ... FOR UPDATE on workspaces to serialize "
        "concurrent checkout attempts for the same workspace"
    )
    assert sub_read_idx is not None, "create_checkout must read subscriptions for the duplicate check"
    assert ws_lock_idx < sub_read_idx, (
        f"workspace lock (stmt {ws_lock_idx}) must be acquired BEFORE the duplicate-subscription "
        f"check (stmt {sub_read_idx}); otherwise the race isn't closed"
    )


async def test_change_plan_rate_limiter_ignores_renewal_invoices(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="rate-limit-ok")
    sub = await create_subscription(plan=plan)
    await create_payment_method()

    # Create 3 recent renewal invoices (should NOT trigger rate limit).
    for i in range(3):
        inv = Invoice(
            number=f"INV-202601-{9990 + i:04d}",
            period_start=utcnow(),
            period_end=utcnow() + timedelta(days=30),
            line_items=[{"type": "subscription", "description": "Renewal", "amount": 990_000, "quantity": 1}],
            subtotal=990_000,
            credit_applied=0,
            total=990_000,
            currency=CurrencyEnum.RUB,
            status="finalized",
            issued_at=utcnow(),
            workspace_id=test_user.workspace_id,
            subscription_id=sub.id,
        )
        db_session.add(inv)
    await db_session.flush()

    new_plan = await create_billing_plan(slug="rate-target", monthly_price=200_000)
    mock_charge = ChargeResult(success=True, provider_transaction_id="txn-rl-1")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_charge)

    service = PaymentService(db_session)
    with patch("src.services.payment.create_payment_provider", return_value=mock_provider):
        # Should NOT raise "Too many billing changes" despite 3 recent invoices.
        result = await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=new_plan.id,
            billing_interval=BillingIntervalEnum.MONTHLY,
        )

    # The point of this test is that `change_plan` didn't raise
    # "Too many billing changes".  Verify the plan actually changed.
    assert result.subscription.plan_id == new_plan.id


async def test_interval_change_charge_failure_preserves_subscription(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(
        slug="interval-fail",
        monthly_price=100_000,
        yearly_price=1_000_000,
    )
    now = utcnow()
    original_start = now - timedelta(days=15)
    original_end = now + timedelta(days=15)
    sub = await create_subscription(
        plan=plan,
        billing_interval=BillingIntervalEnum.MONTHLY,
        current_period_start=original_start,
        current_period_end=original_end,
    )
    await create_payment_method()

    mock_charge = ChargeResult(success=False, error="Card declined")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_charge)

    service = PaymentService(db_session)
    with (
        pytest.raises(ValueError, match="Ошибка оплаты"),
        patch("src.services.payment.create_payment_provider", return_value=mock_provider),
    ):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=plan.id,
            billing_interval=BillingIntervalEnum.YEARLY,
        )

    # The subscription's billing period and interval should be unchanged.
    refreshed = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated = refreshed.scalar_one()
    assert updated.billing_interval == BillingIntervalEnum.MONTHLY, "Interval must stay MONTHLY after failed charge"
    assert updated.current_period_start == original_start, "Period start must not be corrupted"
    assert updated.current_period_end == original_end, "Period end must not be corrupted"
    assert updated.plan_id == plan.id, "Plan must not change after failed charge"


async def test_change_plan_same_plan_same_interval_rejected(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="same-plan")
    await create_subscription(plan=plan, billing_interval=BillingIntervalEnum.MONTHLY)

    service = PaymentService(db_session)
    with pytest.raises(ValueError, match="Вы уже на этом плане"):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=plan.id,
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_change_plan_no_subscription_rejected(
    db_session,
    test_user,
    create_billing_plan,
):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()
    plan = await create_billing_plan(slug="no-sub-plan")
    service = PaymentService(db_session)

    with pytest.raises(ValueError, match="Активная подписка не найдена"):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=plan.id,
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_renewal_with_credit_balance_reduces_charge(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    now = utcnow()
    plan = await create_billing_plan(slug="credit-renew", monthly_price=100_000)
    sub = await create_subscription(
        plan=plan,
        current_period_start=now - timedelta(days=29),
        current_period_end=now + timedelta(hours=1),
    )
    await create_payment_method()

    # Give the subscription 30_000 kopecks credit.
    sub.credit_balance = 30_000
    await db_session.flush()

    mock_charge = ChargeResult(success=True, provider_transaction_id="txn-cred-1")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_charge)

    with patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider):
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "renewed"
    # Charge should be 100_000 - 30_000 = 70_000.
    call_kwargs = mock_provider.charge_token.call_args.kwargs
    assert call_kwargs["amount"] == 70_000

    # Credit balance should be deducted — reload the subscription row.
    sub2 = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    assert sub2.scalar_one().credit_balance == 0


async def test_renewal_fully_covered_by_credit_skips_charge(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    now = utcnow()
    plan = await create_billing_plan(slug="full-credit-renew", monthly_price=100_000)
    sub = await create_subscription(
        plan=plan,
        current_period_start=now - timedelta(days=29),
        current_period_end=now + timedelta(hours=1),
    )
    original_period_end = sub.current_period_end
    # Credit more than covers the renewal — no card charge needed.
    sub.credit_balance = 150_000
    await db_session.flush()

    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock()
    with patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider):
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "renewed"
    assert result["payment_id"] is None
    mock_provider.charge_token.assert_not_called()

    sub2 = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert sub2.status == SubscriptionStatusEnum.ACTIVE
    assert sub2.current_period_end > original_period_end
    assert sub2.credit_balance == 50_000


async def test_renewal_with_overage_charges_correct_total(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
    create_call,
):
    now = utcnow()
    plan = await create_billing_plan(
        slug="overage-test",
        monthly_price=100_000,
        included_minutes=10,  # 10 min = 600s
        price_per_extra_minute=1_000,  # 10 RUB/min
    )
    sub = await create_subscription(
        plan=plan,
        current_period_start=now - timedelta(days=29),
        current_period_end=now + timedelta(hours=1),
    )
    await create_payment_method()

    # Use 15 minutes = 900s (5 min overage).
    await create_call(duration=900, created_at=now - timedelta(days=1))

    mock_charge = ChargeResult(success=True, provider_transaction_id="txn-ovg-1")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_charge)

    with patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider):
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "renewed"

    call_kwargs = mock_provider.charge_token.call_args.kwargs
    assert call_kwargs["amount"] == 100_000


async def test_renewal_no_overage_when_within_included(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
    create_call,
):
    now = utcnow()
    plan = await create_billing_plan(
        slug="no-ovg",
        monthly_price=100_000,
        included_minutes=100,
        price_per_extra_minute=1_000,
    )
    sub = await create_subscription(
        plan=plan,
        current_period_start=now - timedelta(days=29),
        current_period_end=now + timedelta(hours=1),
    )
    await create_payment_method()

    await create_call(duration=300, created_at=now - timedelta(days=1))  # 5 min, well within 100

    mock_charge = ChargeResult(success=True, provider_transaction_id="txn-no-ovg")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_charge)

    with patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider):
        await process_subscription_renewal(str(sub.id))

    call_kwargs = mock_provider.charge_token.call_args.kwargs
    assert call_kwargs["amount"] == 100_000  # Just the base price


async def test_change_plan_to_inactive_plan_rejected(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    active_plan = await create_billing_plan(slug="active-src")
    inactive_plan = await create_billing_plan(slug="inactive-tgt", is_active=False)
    await create_subscription(plan=active_plan)

    service = PaymentService(db_session)
    with pytest.raises(ValueError, match="План не найден или недоступен"):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=inactive_plan.id,
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_change_plan_rejects_trialing_subscription(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="up-trial-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="up-trial-new", monthly_price=200_000)
    await create_subscription(plan=old_plan, status=SubscriptionStatusEnum.TRIALING)

    service = PaymentService(db_session)
    with pytest.raises(ValueError, match="Активная подписка не найдена"):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=new_plan.id,
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_upgrade_without_payment_method_rejected(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="up-no-pm-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="up-no-pm-new", monthly_price=200_000)
    await create_subscription(plan=old_plan)
    # Deliberately no create_payment_method.

    service = PaymentService(db_session)
    with pytest.raises(ValueError, match="Нет способа оплаты"):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=new_plan.id,
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_webhook_replaces_existing_default_payment_method(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
    create_payment_method,
):
    service = PaymentService(db_session)
    # Create an existing default payment method.
    old_pm = await create_payment_method(
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        provider_token="tok_old",
        card_last_four="1111",
    )

    await create_payment(
        provider_transaction_id="txn-replace-pm",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-replace-pm",
        amount=990_000,
        currency="RUB",
        metadata={},
        token="tok_new_card",
        card_last_four="2222",
        card_brand="Visa",
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    methods = await service.list_payment_methods(test_user.workspace_id)
    defaults = [m for m in methods if m.is_default]
    assert len(defaults) == 1
    assert (
        service.crypto.decrypt_string(defaults[0].provider_token_encrypted, defaults[0].encryption_key_version)
        == "tok_new_card"
    )
    assert defaults[0].card_last_four == "2222"

    # Old method should no longer be default.
    old_result = await db_session.execute(select(PaymentMethod).where(PaymentMethod.id == old_pm.id))
    assert old_result.scalar_one().is_default is False


# Invoice service coverage
async def test_list_invoices_returns_newest_first(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="inv-list")
    sub = await create_subscription(plan=plan)

    # Create invoices with staggered timestamps.
    for i in range(3):
        inv = Invoice(
            number=f"INV-202604-{8000 + i:04d}",
            period_start=utcnow(),
            period_end=utcnow() + timedelta(days=30),
            line_items=[],
            subtotal=0,
            total=0,
            currency=CurrencyEnum.RUB,
            status="finalized",
            issued_at=utcnow(),
            workspace_id=test_user.workspace_id,
            subscription_id=sub.id,
        )
        db_session.add(inv)
    await db_session.flush()

    invoices = await InvoiceService(db_session).list_invoices(test_user.workspace_id, limit=50, offset=0)
    assert len(invoices) == 3
    # Newest first: created_at descending.
    assert invoices[0].created_at >= invoices[1].created_at >= invoices[2].created_at


async def test_list_invoices_respects_limit_and_offset(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="inv-page")
    sub = await create_subscription(plan=plan)

    for i in range(5):
        inv = Invoice(
            number=f"INV-202604-{7000 + i:04d}",
            period_start=utcnow(),
            period_end=utcnow() + timedelta(days=30),
            line_items=[],
            subtotal=0,
            total=0,
            currency=CurrencyEnum.RUB,
            status="finalized",
            issued_at=utcnow(),
            workspace_id=test_user.workspace_id,
            subscription_id=sub.id,
        )
        db_session.add(inv)
    await db_session.flush()

    page = await InvoiceService(db_session).list_invoices(test_user.workspace_id, limit=2, offset=1)
    assert len(page) == 2


async def test_get_invoice_by_id_found(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="inv-get")
    sub = await create_subscription(plan=plan)

    inv = Invoice(
        number="INV-202604-6001",
        period_start=utcnow(),
        period_end=utcnow() + timedelta(days=30),
        line_items=[],
        subtotal=0,
        total=0,
        currency=CurrencyEnum.RUB,
        status="finalized",
        issued_at=utcnow(),
        workspace_id=test_user.workspace_id,
        subscription_id=sub.id,
    )
    db_session.add(inv)
    await db_session.flush()

    result = await InvoiceService(db_session).get_invoice_by_id(inv.id, test_user.workspace_id)
    assert result is not None
    assert result.number == "INV-202604-6001"


async def test_get_invoice_by_id_wrong_workspace(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="inv-wrong-ws")
    sub = await create_subscription(plan=plan)

    inv = Invoice(
        number="INV-202604-6002",
        period_start=utcnow(),
        period_end=utcnow() + timedelta(days=30),
        line_items=[],
        subtotal=0,
        total=0,
        currency=CurrencyEnum.RUB,
        status="finalized",
        issued_at=utcnow(),
        workspace_id=test_user.workspace_id,
        subscription_id=sub.id,
    )
    db_session.add(inv)
    await db_session.flush()

    result = await InvoiceService(db_session).get_invoice_by_id(inv.id, uuid4())
    assert result is None


async def test_invoice_number_collision_retries(db_session, test_user, create_billing_plan, create_subscription):
    plan = await create_billing_plan(slug="inv-retry")
    sub = await create_subscription(plan=plan)
    now = utcnow()

    flush_count = 0
    _orig_flush = db_session.flush

    async def _flush_side_effect(*args, **kwargs):
        nonlocal flush_count
        flush_count += 1
        if flush_count == 1:
            raise IntegrityError(
                "INSERT INTO invoices",
                {},
                Exception('duplicate key value violates unique constraint "uq_invoices_number"'),
            )
        return await _orig_flush(*args, **kwargs)

    # Patch flush at the point where _create_invoice_with_retry calls it.
    with patch.object(db_session, "flush", side_effect=_flush_side_effect):
        invoice = await InvoiceService(db_session)._create_invoice_with_retry(
            period_start=now,
            period_end=now + timedelta(days=30),
            line_items=[],
            subtotal=0,
            credit_applied=0,
            total=0,
            currency=CurrencyEnum.RUB,
            status="finalized",
            issued_at=now,
            workspace_id=test_user.workspace_id,
            subscription_id=sub.id,
        )

    assert invoice is not None
    assert flush_count == 2  # First try collided, second succeeded


async def test_invoice_number_collision_exhausts_retries(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="inv-retry-max")
    sub = await create_subscription(plan=plan)
    now = utcnow()

    async def _always_collide(*args, **kwargs):
        raise IntegrityError(
            "INSERT INTO invoices",
            {},
            Exception('duplicate key value violates unique constraint "uq_invoices_number"'),
        )

    with (
        patch.object(db_session, "flush", side_effect=_always_collide),
        pytest.raises(RuntimeError, match="Failed to generate unique invoice number"),
    ):
        await InvoiceService(db_session)._create_invoice_with_retry(
            period_start=now,
            period_end=now + timedelta(days=30),
            line_items=[],
            subtotal=0,
            credit_applied=0,
            total=0,
            currency=CurrencyEnum.RUB,
            status="finalized",
            issued_at=now,
            workspace_id=test_user.workspace_id,
            subscription_id=sub.id,
        )


# Scheduled billing tasks — cron-driven renewal scanner & past-due retry
async def test_check_renewals_enqueues_due_subscriptions(db_session, create_subscription):
    sub = await create_subscription(
        current_period_end=utcnow() + timedelta(hours=12),
    )
    await db_session.commit()

    with patch.object(process_subscription_renewal_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await check_subscription_renewals_task()

    assert result["status"] == "success"
    assert result["enqueued"] >= 1
    mock_kiq.assert_any_call(str(sub.id))


async def test_check_renewals_ignores_future_subscriptions(db_session, create_subscription):
    await create_subscription(
        current_period_end=utcnow() + timedelta(hours=48),
    )
    await db_session.commit()

    with patch.object(process_subscription_renewal_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await check_subscription_renewals_task()

    assert result["status"] == "success"
    assert result["enqueued"] == 0
    mock_kiq.assert_not_called()


async def test_check_renewals_ignores_cancelled_subscriptions(db_session, create_subscription):
    await create_subscription(
        status=SubscriptionStatusEnum.CANCELLED,
        current_period_end=utcnow() + timedelta(hours=1),
    )
    await db_session.commit()

    with patch.object(process_subscription_renewal_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await check_subscription_renewals_task()

    assert result["status"] == "success"
    assert result["enqueued"] == 0
    mock_kiq.assert_not_called()


async def test_check_renewals_no_subscriptions_returns_zero(db_session):
    with patch.object(process_subscription_renewal_task, "kiq", new_callable=AsyncMock):
        result = await check_subscription_renewals_task()

    assert result["status"] == "success"
    assert result["enqueued"] == 0


async def test_retry_past_due_enqueues_due_retries(db_session, create_subscription):
    sub = await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        retry_count=1,
        next_retry_at=utcnow() - timedelta(hours=1),
    )
    await db_session.commit()

    with patch.object(process_subscription_renewal_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await retry_past_due_subscriptions_task()

    assert result["status"] == "success"
    assert result["enqueued"] >= 1
    mock_kiq.assert_any_call(str(sub.id))


async def test_retry_past_due_ignores_future_retry_at(db_session, create_subscription):
    await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        retry_count=1,
        next_retry_at=utcnow() + timedelta(days=2),
    )
    await db_session.commit()

    with patch.object(process_subscription_renewal_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await retry_past_due_subscriptions_task()

    assert result["status"] == "success"
    assert result["enqueued"] == 0
    mock_kiq.assert_not_called()


async def test_retry_past_due_ignores_active_subscriptions(db_session, create_subscription):
    await create_subscription(
        status=SubscriptionStatusEnum.ACTIVE,
        retry_count=0,
        next_retry_at=None,
    )
    await db_session.commit()

    with patch.object(process_subscription_renewal_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await retry_past_due_subscriptions_task()

    assert result["status"] == "success"
    assert result["enqueued"] == 0
    mock_kiq.assert_not_called()


async def test_retry_past_due_ignores_no_retry_at(db_session, create_subscription):
    await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        retry_count=4,
        next_retry_at=None,
    )
    await db_session.commit()

    with patch.object(process_subscription_renewal_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await retry_past_due_subscriptions_task()

    assert result["status"] == "success"
    assert result["enqueued"] == 0
    mock_kiq.assert_not_called()


async def test_retry_past_due_empty_returns_zero(db_session):
    with patch.object(process_subscription_renewal_task, "kiq", new_callable=AsyncMock):
        result = await retry_past_due_subscriptions_task()

    assert result["status"] == "success"
    assert result["enqueued"] == 0


# Dunning notification payload builders — pin customer-facing copy.
@pytest.mark.parametrize(
    "kopecks,expected",
    [
        (0, "0 ₽"),
        (100, "1 ₽"),
        (99, "0.99 ₽"),
        (150_000, "1500 ₽"),
        (150_050, "1500.50 ₽"),  # fractional — always 2 decimals
        (12_345, "123.45 ₽"),
    ],
    ids=[
        "zero",
        "one_ruble_whole",
        "fractional_under_ruble",
        "whole_thousands",
        "half_ruble",
        "arbitrary_fractional",
    ],
)
def test_format_rubles(kopecks, expected):
    assert format_amount(kopecks, CurrencyEnum.RUB) == expected


async def test_build_dunning_payload_renders_core_fields(create_billing_plan):
    plan = await create_billing_plan(slug="payload-dunning", name="Tree")
    next_retry = utcnow() + timedelta(days=1)

    subject, body = _build_dunning_payload(
        plan=plan,
        amount_minor=990_000,
        retry_count=1,
        next_retry_at=next_retry,
        error="Card expired",
    )

    assert "не прошёл" in subject.lower() or "не прошел" in subject.lower()
    assert "9900 ₽" in body
    assert "Tree" in body
    assert "Card expired" in body
    assert next_retry.strftime("%d.%m.%Y") in body
    # First failure → 3 remaining retries in the [1, 3, 5, 7] schedule.
    assert "Осталось попыток: 3" in body


async def test_build_dunning_payload_handles_none_error(create_billing_plan):
    # Some providers return an empty error message on failure; the body
    # should render cleanly without a dangling " ()" suffix.
    plan = await create_billing_plan(slug="payload-dunning-noerr", name="Sprout")
    _subject, body = _build_dunning_payload(
        plan=plan,
        amount_minor=100_000,
        retry_count=2,
        next_retry_at=utcnow() + timedelta(days=3),
        error=None,
    )

    assert "()" not in body
    assert "Sprout" in body
    assert "Осталось попыток: 2" in body


async def test_build_dunning_payload_clamps_attempts_remaining(create_billing_plan):
    # If somehow retry_count overshoots the schedule (defensive), the
    # rendered "attempts remaining" must not go negative.
    plan = await create_billing_plan(slug="payload-dunning-overflow", name="Oasis")
    _, body = _build_dunning_payload(
        plan=plan,
        amount_minor=500_000,
        retry_count=10,
        next_retry_at=None,
        error="Max retries",
    )

    assert "Осталось попыток: 0" in body
    # next_retry_at=None falls back to the placeholder dash.
    assert "—" in body


async def test_build_cancellation_payload_renders_terminal_message(create_billing_plan):
    plan = await create_billing_plan(slug="payload-cancel", name="Oasis")
    subject, body = _build_cancellation_payload(plan=plan, retry_count=5)

    assert "отменена" in subject.lower()
    assert "Oasis" in body
    assert "5" in body  # attempts count
    assert "платёжный" in body.lower() or "платежный" in body.lower()


def test_billing_link_uses_public_base_url(monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.PUBLIC_BASE_URL", "https://app.alloya.ru")
    assert _billing_link() == "https://app.alloya.ru/dashboard/billing"


def test_invoice_status_enum_excludes_draft():
    assert "draft" not in {member.value for member in InvoiceStatusEnum}
    assert not hasattr(InvoiceStatusEnum, "DRAFT")


def test_invoice_status_enum_keeps_finalized_and_voided():
    # Positive assertion so an accidental rename or removal of the two
    # supported statuses is caught at the same place as the DRAFT guard.
    assert {member.value for member in InvoiceStatusEnum} == {"finalized", "voided"}


async def test_renewal_invoice_is_always_finalized(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="inv-finalized")
    sub = await create_subscription(plan=plan)
    await create_payment_method()

    mock_result = ChargeResult(success=True, provider_transaction_id="txn-inv-fin")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider):
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "renewed"
    invoice_result = await db_session.execute(select(Invoice).where(Invoice.workspace_id == test_user.workspace_id))
    invoice = invoice_result.scalar_one()
    assert invoice.status == InvoiceStatusEnum.FINALIZED
    assert invoice.issued_at is not None


async def test_plan_change_invoice_is_always_finalized(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    # Mirror guard for the plan-change invoice creator.
    old_plan = await create_billing_plan(slug="inv-fin-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="inv-fin-new", monthly_price=200_000)
    now = utcnow()
    await create_subscription(
        plan=old_plan,
        current_period_start=now - timedelta(days=15),
        current_period_end=now + timedelta(days=15),
    )
    await create_payment_method()

    mock_result = ChargeResult(success=True, provider_transaction_id="txn-pc-fin")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    service = PaymentService(db_session)
    with patch("src.services.payment.create_payment_provider", return_value=mock_provider):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=new_plan.id,
            billing_interval=BillingIntervalEnum.MONTHLY,
        )

    invoice_result = await db_session.execute(select(Invoice).where(Invoice.workspace_id == test_user.workspace_id))
    invoice = invoice_result.scalar_one()
    assert invoice.status == InvoiceStatusEnum.FINALIZED


async def test_invoice_status_cannot_be_omitted_on_direct_construction():
    invoice = Invoice(
        number="INV-TEST-0001",
        period_start=utcnow(),
        period_end=utcnow() + timedelta(days=30),
        line_items=[],
        subtotal=0,
        credit_applied=0,
        total=0,
        currency=CurrencyEnum.RUB,
        issued_at=utcnow(),
        workspace_id=uuid4(),
        subscription_id=uuid4(),
    )
    # No default → attribute is unset (None) until the caller assigns.
    assert invoice.status is None


async def test_non_rub_renewal_end_to_end_credit_covered(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(
        name="KZT Plan",
        slug=f"kzt-{uuid4().hex[:8]}",
        currency=CurrencyEnum.KZT,
        monthly_price=4_500_000,
    )
    sub = await create_subscription(plan=plan, credit_balance=4_500_000)
    old_period_end = sub.current_period_end

    result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "renewed"
    assert result["payment_id"] is None  # credit-covered, no charge

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert refreshed.status == SubscriptionStatusEnum.ACTIVE
    assert refreshed.credit_balance == 0
    assert refreshed.current_period_start == old_period_end  # seamless rollover, no gap
    assert refreshed.current_period_end > old_period_end

    invoice = (await db_session.execute(select(Invoice).where(Invoice.number == result["invoice_number"]))).scalar_one()
    assert invoice.currency == CurrencyEnum.KZT
    assert invoice.subtotal == 4_500_000
    assert invoice.credit_applied == 4_500_000
    assert invoice.total == 0
