from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
import time_machine
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from src.enums.billing import (
    InvoiceStatusEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import CurrencyEnum
from src.enums.conversion import ConversionGoalEnum
from src.enums.notification import NotificationEventEnum
from src.infrastructure.payments.base import CardProvider, CheckoutResult, WebhookEvent
from src.models.billing import Invoice, Payment, Subscription
from src.models.conversion_event import ConversionEvent
from src.models.workspace import Workspace
from src.services.billing import can_workspace_make_calls, resolve_entitlement
from src.services.invoice import InvoiceService
from src.services.payment import PaymentService
from src.services.payment_errors import (
    ActiveSubscriptionExists,
    ActiveSubscriptionNotFound,
    InsufficientPlanChangeBalance,
    PlanChangeTargetUnavailable,
    SamePlanSelected,
)
from src.services.payment_plan_change import compute_plan_change_quote
from src.services.subscription_renewal import process_subscription_renewal
from src.services.usage_cycle import bundle_seconds_used, debit_minor
from src.taskiq.tasks.billing import (
    check_subscription_renewals_task,
    process_subscription_renewal_task,
    retry_past_due_subscriptions_task,
)
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.billing_dates import add_months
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
    mock_provider = AsyncMock(spec=CardProvider)
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.payment_purchase.create_card_provider", return_value=mock_provider),
        patch("src.services.payment_purchase.CONFIG") as mock_config,
    ):
        mock_config.DOMAIN = "api.alloya.ru"
        result = await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=test_billing_plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="test@example.com",
            success_url="https://app.alloya.ru/ok",
            fail_url="https://app.alloya.ru/fail",
        )

    # Verify the payment record has plan context.
    db_result = await db_session.execute(select(Payment).where(Payment.id == result.payment_id))
    payment = db_result.scalar_one()
    assert payment.plan_id == test_billing_plan.id


async def test_bepaid_webhook_creates_correct_subscription(
    db_session,
    test_user,
    create_billing_plan,
    create_payment,
):
    plan = await create_billing_plan(slug="bp-monthly")
    payment = await create_payment(
        provider_transaction_id="bp-txn-monthly",
        payment_provider=PaymentProviderEnum.BEPAID,
        amount=9_900_000,
        plan_id=plan.id,
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="bp-txn-monthly",
        amount=9_900_000,
        currency="RUB",
        metadata={"tracking_id": str(payment.id)},
    )

    service = PaymentService(db_session)
    await service.process_payment_webhook(event, PaymentProviderEnum.BEPAID)

    sub = await service.get_subscription(test_user.workspace_id)
    assert sub is not None


async def test_downgrade_does_not_emit_paid_conversion(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    workspace = await db_session.get(Workspace, test_user.workspace_id)
    workspace.attribution = {"ym_client_id": "111"}
    await db_session.flush()

    plan = await create_billing_plan(slug="downgrade-noconv", monthly_price=200_000)
    cheaper = await create_billing_plan(slug="downgrade-noconv-cheap", monthly_price=100_000)
    now = utcnow()
    await create_subscription(
        plan=plan,
        current_period_start=now - timedelta(days=5),
        current_period_end=now + timedelta(days=25),
    )

    result = await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper.id,
    )
    assert result.scheduled_change is not None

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


async def test_uncharged_renewal_does_not_consume_the_credit_balance(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="credit-not-eaten", monthly_price=100_000)
    sub = await create_subscription(plan=plan, credit_balance=30_000, current_period_end=utcnow() - timedelta(days=2))

    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock):
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "past_due"  # 30 000 of 100 000 — partial credit cannot cover it
    await db_session.refresh(sub)
    assert sub.credit_balance == 30_000


async def test_renewal_leaves_a_paid_through_card_subscription_active(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="paid-through-untouched", monthly_price=100_000)
    sub = await create_subscription(plan=plan, current_period_end=utcnow() + timedelta(hours=12))

    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "skipped"
    assert result["reason"] == "no_token_within_grace"
    mock_kiq.assert_not_awaited()

    await db_session.refresh(sub)
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert await can_workspace_make_calls(db_session, test_user.workspace_id) == (True, "")


async def test_renewal_marks_past_due_once_the_period_lapses_past_grace(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="lapsed-past-grace", monthly_price=100_000)
    sub = await create_subscription(plan=plan, current_period_end=utcnow() - timedelta(days=2))

    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock):
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "past_due"
    await db_session.refresh(sub)
    assert sub.status == SubscriptionStatusEnum.PAST_DUE


# Dunning notifications — guard against silent dunning or wrong-state notifies.
async def test_no_payment_method_dispatches_past_due_notification(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="dunning-no-pm")
    sub = await create_subscription(plan=plan, current_period_end=utcnow() - timedelta(days=2))

    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "past_due"
    assert result["reason"] == "no_payment_method"
    assert mock_kiq.await_count == 1
    call_kwargs = mock_kiq.await_args.kwargs
    assert call_kwargs["user_id"] == str(test_user.user.id)
    assert call_kwargs["event"] == NotificationEventEnum.BILLING_PAST_DUE.value
    assert "оплатите продление" in call_kwargs["body_text"].lower()


async def test_successful_renewal_does_not_dispatch_dunning_notification(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="dunning-noop", monthly_price=100_000)
    sub = await create_subscription(plan=plan, credit_balance=150_000, current_period_end=utcnow() + timedelta(hours=1))

    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "renewed"
    assert mock_kiq.await_count == 1
    assert mock_kiq.await_args.kwargs["event"] == NotificationEventEnum.BILLING_RENEWED.value


async def test_dunning_notification_enqueue_failure_does_not_rollback_billing(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="dunning-broker-down")
    sub = await create_subscription(plan=plan, current_period_end=utcnow() - timedelta(days=2))

    broken_kiq = AsyncMock(side_effect=RuntimeError("broker down"))

    with patch.object(dispatch_notification_task, "kiq", broken_kiq):
        result = await process_subscription_renewal(str(sub.id))

    # Broker blew up, but the renewal still reported the outcome cleanly.
    assert result["status"] == "past_due"
    assert result["reason"] == "no_payment_method"

    refreshed = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated = refreshed.scalar_one()
    # State transition persisted despite the notification failure.
    assert updated.status == SubscriptionStatusEnum.PAST_DUE


async def test_dunning_notification_skipped_when_no_active_owner(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="dunning-no-owner")
    sub = await create_subscription(plan=plan, current_period_end=utcnow() - timedelta(days=2))
    test_user.user.is_active = False
    await db_session.flush()

    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "past_due"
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
        current_period_end=utcnow() - timedelta(days=1),
    )
    await create_payment(
        provider_transaction_id="txn-wh-reset",
        plan_id=test_billing_plan.id,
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


async def test_paid_subscription_allows_calls(db_session, test_user, create_subscription):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    allowed, reason = await can_workspace_make_calls(db_session, test_user.workspace_id)
    assert allowed is True
    assert reason == ""


@pytest.mark.breaks_money_specification(
    "admission is asserted for a past-due row built without the retry production always stamps"
)
async def test_past_due_without_balance_cannot_call(db_session, test_user, create_subscription):
    expired_at = utcnow() - timedelta(days=2)
    await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        credit_balance=0,
        current_period_start=expired_at - timedelta(days=30),
        current_period_end=expired_at,
        next_retry_at=None,
    )

    allowed, reason = await can_workspace_make_calls(db_session, test_user.workspace_id)

    assert allowed is False
    assert "не поступила" in reason.lower()


async def test_fresh_signup_gets_trialing_subscription_and_can_call(db_session, test_user):
    allowed, _ = await can_workspace_make_calls(db_session, test_user.workspace_id)
    assert allowed is True


async def test_workspace_with_no_subscription_blocked(test_user, db_session):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()
    allowed, reason = await can_workspace_make_calls(db_session, test_user.workspace_id)
    assert allowed is False
    assert "нет активной подписки" in reason.lower()


async def test_db_error_is_not_a_billing_denial(db_session, test_user):
    with (
        patch.object(db_session, "execute", side_effect=RuntimeError("db down")),
        pytest.raises(RuntimeError, match="db down"),
    ):
        await can_workspace_make_calls(db_session, test_user.workspace_id)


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

    with pytest.raises(ActiveSubscriptionExists):
        await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="test@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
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
    mock_provider = AsyncMock(spec=CardProvider)
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.payment_purchase.create_card_provider", return_value=mock_provider),
        patch("src.services.payment_purchase.CONFIG") as mock_config,
    ):
        mock_config.DOMAIN = "api.alloya.ru"
        await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=test_billing_plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="test@example.com",
            success_url="https://app.alloya.ru/ok",
            fail_url="https://app.alloya.ru/fail",
        )

    ws_lock_idx = next(
        (i for i, s in enumerate(captured_sql) if "workspaces" in s and "FOR UPDATE" in s),
        None,
    )
    sub_read_idx = next(
        (i for i, s in enumerate(captured_sql) if "FROM subscriptions" in s),
        None,
    )
    assert ws_lock_idx is not None
    assert sub_read_idx is not None
    assert ws_lock_idx < sub_read_idx


async def test_change_plan_clears_scheduled_cancel(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="cancel-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="cancel-new", monthly_price=200_000)
    now = utcnow()
    sub = await create_subscription(
        plan=old_plan,
        current_period_start=now - timedelta(days=15),
        current_period_end=now + timedelta(days=15),
        cancel_at_period_end=True,
        cancelled_at=now,
    )
    sub.credit_balance = 10_000_000
    await db_session.flush()

    service = PaymentService(db_session)
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=new_plan.id,
    )

    updated = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert updated.cancel_at_period_end is False
    assert updated.cancelled_at is None


async def test_change_plan_same_plan_same_interval_rejected(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="same-plan")
    await create_subscription(plan=plan)

    service = PaymentService(db_session)
    with pytest.raises(SamePlanSelected):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=plan.id,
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

    with pytest.raises(ActiveSubscriptionNotFound):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=plan.id,
        )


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
    # Credit more than covers the renewal.
    sub.credit_balance = 150_000
    await db_session.flush()

    result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "renewed"
    assert result["payment_id"] is None

    sub2 = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert sub2.status == SubscriptionStatusEnum.ACTIVE
    assert sub2.current_period_end > original_period_end
    assert sub2.credit_balance == 50_000


async def test_renewal_skips_when_period_not_due(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    now = utcnow()
    plan = await create_billing_plan(slug="not-due-renew", monthly_price=100_000)
    far_end = now + timedelta(days=300)
    sub = await create_subscription(
        plan=plan,
        current_period_start=now,
        current_period_end=far_end,
    )
    sub.credit_balance = 150_000
    await db_session.flush()

    result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "skipped"
    assert result["reason"] == "not_due"
    sub2 = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert sub2.current_period_end == far_end
    assert sub2.credit_balance == 150_000


async def test_credit_covered_renewal_redelivery_does_not_double_charge(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    now = utcnow()
    plan = await create_billing_plan(slug="redeliver-renew", monthly_price=100_000)
    sub = await create_subscription(
        plan=plan,
        current_period_start=now - timedelta(days=29),
        current_period_end=now + timedelta(hours=1),
    )
    sub.credit_balance = 150_000
    await db_session.flush()

    first = await process_subscription_renewal(str(sub.id))
    assert first["status"] == "renewed"
    after_first = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert after_first.credit_balance == 50_000
    advanced_end = after_first.current_period_end

    second = await process_subscription_renewal(str(sub.id))
    assert second["status"] == "skipped"
    assert second["reason"] == "not_due"
    after_second = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert after_second.credit_balance == 50_000
    assert after_second.current_period_end == advanced_end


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
    with pytest.raises(PlanChangeTargetUnavailable):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=inactive_plan.id,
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
    with pytest.raises(ActiveSubscriptionNotFound):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=new_plan.id,
        )


async def test_paid_upgrade_debits_balance_and_keeps_period(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="up-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="up-new", monthly_price=200_000)
    now = utcnow()
    original_start = now - timedelta(days=15)
    original_end = now + timedelta(days=15)
    sub = await create_subscription(
        plan=old_plan,
        current_period_start=original_start,
        current_period_end=original_end,
    )
    sub.credit_balance = 10_000_000
    sub.cycle_debit_minor = 30_000
    await db_session.flush()

    service = PaymentService(db_session)
    result = await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=new_plan.id,
    )

    # Prorated over ~half the period: ~100_000 for the new tier minus ~50_000 credit for the old.
    assert 40_000 <= result.amount_charged <= 60_000
    assert 40_000 <= result.credit_applied <= 60_000

    refreshed = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated = refreshed.scalar_one()
    assert updated.plan_id == new_plan.id
    assert updated.credit_balance == 10_000_000 - result.amount_charged
    # Same-interval upgrade keeps the period and the spend odometer (an upgrade is not metered spend).
    assert updated.current_period_start == original_start
    assert updated.current_period_end == original_end
    assert updated.cycle_debit_minor == 30_000

    invoice = (await db_session.execute(select(Invoice).where(Invoice.subscription_id == sub.id))).scalar_one()
    assert invoice.total == 0
    assert invoice.credit_applied == result.credit_applied + result.amount_charged
    assert any(item["description"] == "Оплачено с баланса" for item in invoice.line_items)
    assert invoice.status == InvoiceStatusEnum.FINALIZED


async def test_compute_plan_change_quote_upgrade_math(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="q-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="q-new", monthly_price=200_000)
    now = utcnow()
    sub = await create_subscription(
        plan=old_plan,
        current_period_start=now + timedelta(hours=1),
        current_period_end=now + timedelta(hours=1) + timedelta(days=30),
    )
    sub.credit_balance = 50_000
    await db_session.flush()

    quote = compute_plan_change_quote(sub, old_plan, new_plan, utcnow())

    assert quote.credit_for_remaining == 100_000
    assert quote.new_prorated_cost == 200_000
    assert quote.net_charge == 100_000
    assert quote.net_credit == 0
    assert quote.requires_topup is True  # balance 50_000 < net_charge 100_000
    assert quote.shortfall == 50_000


@time_machine.travel(datetime(2026, 9, 8, 12, tzinfo=UTC), tick=False)
async def test_paid_upgrade_exact_balance_boundary(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="up-exact-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="up-exact-new", monthly_price=200_000)
    now = utcnow()
    sub = await create_subscription(
        plan=old_plan,
        current_period_start=now,
        current_period_end=now + timedelta(days=30),
    )
    sub.credit_balance = 100_000
    await db_session.flush()

    service = PaymentService(db_session)
    result = await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=new_plan.id,
    )

    assert result.amount_charged == 100_000
    assert result.credit_applied == 100_000
    refreshed = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    assert refreshed.scalar_one().credit_balance == 0


@time_machine.travel(datetime(2026, 9, 8, 12, tzinfo=UTC), tick=False)
async def test_paid_upgrade_one_kopeck_short_rejected(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="up-short-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="up-short-new", monthly_price=200_000)
    now = utcnow()
    sub = await create_subscription(
        plan=old_plan,
        current_period_start=now,
        current_period_end=now + timedelta(days=30),
    )
    sub.credit_balance = 99_999  # exactly one kopeck short of the 100_000 net charge
    await db_session.flush()

    service = PaymentService(db_session)
    with pytest.raises(InsufficientPlanChangeBalance):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=new_plan.id,
        )

    refreshed = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated = refreshed.scalar_one()
    assert updated.plan_id == old_plan.id
    assert updated.credit_balance == 99_999


async def test_paid_upgrade_zero_balance_rejected(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="up-zero-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="up-zero-new", monthly_price=200_000)
    await create_subscription(plan=old_plan)

    service = PaymentService(db_session)
    with pytest.raises(InsufficientPlanChangeBalance):
        await service.change_plan(
            workspace_id=test_user.workspace_id,
            new_plan_id=new_plan.id,
        )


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
                Exception('duplicate key value violates unique constraint "ix_invoices_number"'),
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
            Exception('duplicate key value violates unique constraint "ix_invoices_number"'),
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


@pytest.mark.breaks_money_specification(
    "the sweep's own contract is that it ignores a subscription with no retry stamped"
)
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


async def test_renewal_invoice_is_always_finalized(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="inv-finalized", monthly_price=100_000)
    sub = await create_subscription(plan=plan, credit_balance=100_000, current_period_end=utcnow() + timedelta(hours=1))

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
):
    # Mirror guard for the plan-change invoice creator.
    old_plan = await create_billing_plan(slug="inv-fin-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="inv-fin-new", monthly_price=200_000)
    now = utcnow()
    await create_subscription(
        plan=old_plan,
        current_period_start=now - timedelta(days=15),
        current_period_end=now + timedelta(days=15),
        credit_balance=100_000,
    )

    service = PaymentService(db_session)
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=new_plan.id,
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
    sub = await create_subscription(
        plan=plan,
        credit_balance=4_500_000,
        current_period_end=utcnow() + timedelta(hours=1),
    )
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


async def test_a_late_upgrade_grants_only_the_share_of_the_bundle_it_paid_for(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="prorate-old", monthly_price=100_000, included_minutes=500)
    new_plan = await create_billing_plan(slug="prorate-new", monthly_price=400_000, included_minutes=2000)
    now = utcnow()
    sub = await create_subscription(
        plan=old_plan,
        billing_anchor_day=(now - timedelta(days=27)).day,
        current_period_start=now - timedelta(days=27),
        current_period_end=now + timedelta(days=3),
        credit_balance=10_000_000,
    )
    await db_session.flush()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=new_plan.id,
    )

    updated = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    granted = new_plan.included_minutes * 60 - updated.cycle_bundle_seconds_used
    whole_month_delta = (new_plan.included_minutes - old_plan.included_minutes) * 60

    assert granted < whole_month_delta // 2


async def test_the_bundle_refills_at_the_boundary_the_renewal_bought_never_before_it(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan(slug="monthly-bundle", monthly_price=990_000, included_minutes=1000)
    boundary = utcnow() + timedelta(hours=1)
    sub = await create_subscription(
        plan=plan,
        billing_anchor_day=boundary.day,
        current_period_end=boundary,
        credit_balance=plan.monthly_price,
    )
    sub.cycle_bundle_seconds_used = plan.included_minutes * 60
    await db_session.commit()

    async def entitlement():
        loaded = (
            await db_session.execute(
                select(Subscription)
                .options(joinedload(Subscription.plan))
                .where(Subscription.id == sub.id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        return await resolve_entitlement(loaded)

    exhausted = await entitlement()
    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock):
        result = await process_subscription_renewal(str(sub.id))
    still_exhausted = await entitlement()
    await db_session.refresh(sub)

    assert exhausted.included_seconds_remaining == 0
    assert result["status"] == "renewed"
    assert still_exhausted.included_seconds_remaining == 0
    assert bundle_seconds_used(sub, boundary - timedelta(minutes=1)) == plan.included_minutes * 60
    assert bundle_seconds_used(sub, boundary + timedelta(minutes=1)) == 0


async def test_subscription_fixture_keeps_a_previous_month_cycle_live_on_the_first_day(
    create_subscription,
):
    first_of_next_month = add_months(1, datetime.now(UTC).replace(day=1, hour=12, minute=0, second=0, microsecond=0), 1)
    period_start = add_months(15, first_of_next_month, -1)
    with time_machine.travel(first_of_next_month, tick=False):
        sub = await create_subscription(
            current_period_start=period_start,
            current_period_end=add_months(15, period_start, 1),
        )
        sub.cycle_bundle_seconds_used = 123

    assert sub.billing_anchor_day == period_start.day
    assert sub.usage_cycle_start == period_start
    assert bundle_seconds_used(sub, first_of_next_month) == 123


async def test_prepaying_renewal_preserves_usage_until_the_actual_boundary(
    db_session,
    create_subscription,
    test_billing_plan,
):
    boundary = datetime(2027, 9, 7, tzinfo=UTC)
    now = boundary - timedelta(hours=12)
    with time_machine.travel(now, tick=False):
        sub = await create_subscription(
            billing_anchor_day=7,
            usage_anchor_day=7,
            current_period_start=add_months(7, boundary, -1),
            current_period_end=boundary,
            usage_cycle_start=add_months(7, boundary, -1),
            cycle_bundle_seconds_used=54_000,
            cycle_debit_minor=75_000,
            credit_balance=20_000_000,
        )
        original_cycle = sub.usage_cycle_start
        result = await process_subscription_renewal(str(sub.id))
        await db_session.refresh(sub)

        assert result["status"] == "renewed"
        assert sub.current_period_start == boundary
        assert sub.current_period_end > boundary
        assert sub.usage_cycle_start == original_cycle
        assert bundle_seconds_used(sub, now) == 54_000
        assert debit_minor(sub, now) == 75_000

    assert bundle_seconds_used(sub, boundary) == 0
    assert debit_minor(sub, boundary) == 0
