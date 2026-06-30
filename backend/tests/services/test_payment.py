from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.enums.billing import BillingIntervalEnum, PaymentProviderEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.common import TaskSkipReasonEnum
from src.infrastructure.payments.base import ChargeResult, CheckoutResult, WebhookEvent, WebhookEventType
from src.infrastructure.payments.bepaid import BePaidProvider
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider
from src.models.billing import PaymentMethod, Subscription
from src.services.payment import PaymentService
from src.services.subscription_renewal import process_subscription_renewal
from src.utils.time_utils import utcnow


async def test_plans_list_active(db_session, create_billing_plan):
    service = PaymentService(db_session)
    plan1 = await create_billing_plan(slug="plan-a", sort_order=2)
    plan2 = await create_billing_plan(slug="plan-b", sort_order=1)
    await create_billing_plan(slug="plan-c", is_active=False)

    plans = await service.list_active_plans()
    slugs = [p.slug for p in plans]
    assert plan2.slug in slugs
    assert plan1.slug in slugs
    # Inactive plan excluded.
    assert not any(p.slug.startswith("plan-c") for p in plans if not p.is_active)


async def test_plans_get_by_id(db_session, test_billing_plan):
    service = PaymentService(db_session)
    plan = await service.get_plan_by_id(test_billing_plan.id)
    assert plan is not None
    assert plan.name == "Sprout"


async def test_plans_get_by_id_not_found(db_session):
    service = PaymentService(db_session)
    plan = await service.get_plan_by_id(uuid4())
    assert plan is None


async def test_plans_get_by_slug(db_session, test_billing_plan):
    service = PaymentService(db_session)
    plan = await service.get_plan_by_slug(test_billing_plan.slug)
    assert plan is not None
    assert plan.id == test_billing_plan.id


async def test_subscription_get(db_session, create_subscription):
    service = PaymentService(db_session)
    sub = await create_subscription()
    fetched = await service.get_subscription(sub.workspace_id)
    assert fetched is not None
    assert fetched.id == sub.id
    assert fetched.plan is not None


async def test_subscription_get_not_found(db_session):
    service = PaymentService(db_session)
    result = await service.get_subscription(uuid4())
    assert result is None


async def test_subscription_cancel_at_period_end(db_session, create_subscription):
    service = PaymentService(db_session)
    sub = await create_subscription()
    cancelled = await service.cancel_subscription(sub.workspace_id)
    assert cancelled is not None
    assert cancelled.cancel_at_period_end is True
    assert cancelled.cancelled_at is not None
    # Status stays ACTIVE until the renewal cron flips it at current_period_end.
    assert cancelled.status == SubscriptionStatusEnum.ACTIVE


async def test_subscription_cancel_no_subscription(db_session):
    service = PaymentService(db_session)
    result = await service.cancel_subscription(uuid4())
    assert result is None


async def test_payments_list(db_session, create_payment, test_user):
    service = PaymentService(db_session)
    await create_payment(description="Payment 1")
    await create_payment(description="Payment 2")

    payments = await service.list_payments(test_user.workspace_id)
    assert len(payments) >= 2


async def test_payments_list_empty(db_session):
    service = PaymentService(db_session)
    payments = await service.list_payments(uuid4())
    assert payments == []


async def test_webhook_saves_payment_method_with_encrypted_token(
    db_session, test_user, test_billing_plan, create_payment
):
    service = PaymentService(db_session)
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        provider_transaction_id="txn-save-1",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-save-1",
        amount=test_billing_plan.monthly_price,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
        token="tok_abc",
        card_last_four="4242",
        card_brand="Visa",
    )
    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    methods = await service.list_payment_methods(test_user.workspace_id)
    assert len(methods) == 1
    assert methods[0].is_default is True
    assert methods[0].card_last_four == "4242"
    assert (
        service.crypto.decrypt_string(methods[0].provider_token_encrypted, methods[0].encryption_key_version)
        == "tok_abc"
    )


async def test_webhook_save_replaces_existing_default(
    db_session, test_user, test_billing_plan, create_payment_method, create_payment
):
    service = PaymentService(db_session)
    old_method = await create_payment_method()
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        provider_transaction_id="txn-save-2",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-save-2",
        amount=test_billing_plan.monthly_price,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
        token="tok_new",
        card_last_four="1111",
    )
    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    refreshed = (await db_session.execute(select(PaymentMethod).where(PaymentMethod.id == old_method.id))).scalar_one()
    assert refreshed.is_default is False
    defaults = [m for m in await service.list_payment_methods(test_user.workspace_id) if m.is_default]
    assert len(defaults) == 1
    assert defaults[0].card_last_four == "1111"


async def test_payment_methods_list(db_session, create_payment_method, test_user):
    service = PaymentService(db_session)
    await create_payment_method(card_last_four="1111")
    await create_payment_method(card_last_four="2222", is_default=False)

    methods = await service.list_payment_methods(test_user.workspace_id)
    assert len(methods) >= 2


async def test_payment_methods_delete(db_session, create_payment_method, test_user):
    service = PaymentService(db_session)
    method = await create_payment_method()
    result = await service.delete_payment_method(test_user.workspace_id, method.id)
    assert result is True


async def test_payment_methods_delete_not_found(db_session, test_user):
    service = PaymentService(db_session)
    result = await service.delete_payment_method(test_user.workspace_id, uuid4())
    assert result is False


async def test_payment_methods_delete_wrong_workspace(db_session, create_payment_method):
    service = PaymentService(db_session)
    method = await create_payment_method()
    result = await service.delete_payment_method(uuid4(), method.id)
    assert result is False


async def test_payment_methods_get_default(db_session, create_payment_method, test_user):
    service = PaymentService(db_session)
    await create_payment_method()
    method = await service.get_default_payment_method(test_user.workspace_id, PaymentProviderEnum.CLOUDPAYMENTS)
    assert method is not None
    assert method.is_default is True


async def test_payment_methods_get_default_not_found(db_session, test_user):
    service = PaymentService(db_session)
    method = await service.get_default_payment_method(test_user.workspace_id, PaymentProviderEnum.BEPAID)
    assert method is None


async def test_webhook_payment_succeeded_activates_subscription(
    db_session,
    create_payment,
    test_user,
    test_billing_plan,
):
    service = PaymentService(db_session)
    payment = await create_payment(
        provider_transaction_id="txn-succeed-1",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-succeed-1",
        amount=990_000,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
        token="tok_recurring",
        card_last_four="4242",
        card_brand="Visa",
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    # Payment should be marked as succeeded.
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.paid_at is not None

    # Subscription should be created.
    sub = await service.get_subscription(test_user.workspace_id)
    assert sub is not None
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.plan_id == test_billing_plan.id

    # Payment method should be saved.
    methods = await service.list_payment_methods(test_user.workspace_id)
    assert len(methods) == 1
    assert (
        service.crypto.decrypt_string(methods[0].provider_token_encrypted, methods[0].encryption_key_version)
        == "tok_recurring"
    )
    assert methods[0].card_last_four == "4242"


async def test_webhook_succeeded_creates_subscription_when_none_exists(
    db_session,
    create_payment,
    test_user,
    test_billing_plan,
):
    service = PaymentService(db_session)
    existing = await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    for sub in existing.scalars().all():
        await db_session.delete(sub)
    await db_session.flush()

    payment = await create_payment(
        provider_transaction_id="txn-newsub-1",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-newsub-1",
        amount=990_000,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    sub = await service.get_subscription(test_user.workspace_id)
    assert sub is not None
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.plan_id == test_billing_plan.id
    assert sub.billing_anchor_day == sub.current_period_start.day
    assert sub.current_period_end > sub.current_period_start
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.subscription_id == sub.id


async def test_webhook_wire_succeeded_but_bank_reports_failed_is_not_credited(
    db_session,
    create_payment,
    create_subscription,
    test_user,
    monkeypatch,
):
    await create_subscription(credit_balance=0)
    payment = await create_payment(
        provider_transaction_id="wire-txn-mismatch",
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        amount=500_000,
    )

    class _BankReportsFailed:
        async def get_status(self, provider_transaction_id):
            return WebhookEvent(
                event_type="payment.failed",
                provider_transaction_id=provider_transaction_id,
                amount=500_000,
                currency="RUB",
            )

    monkeypatch.setattr("src.services.payment.create_payment_provider", lambda provider: _BankReportsFailed())

    service = PaymentService(db_session)
    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="wire-txn-mismatch",
        amount=500_000,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
    )
    await service.process_payment_webhook(event, PaymentProviderEnum.TOCHKA_BUSINESS)

    assert payment.status == PaymentStatusEnum.FAILED
    assert (payment.provider_data or {}).get("error") == "wire_status_mismatch"
    refreshed = await service.get_subscription(test_user.workspace_id)
    assert refreshed.credit_balance == 0


async def test_webhook_payment_failed_marks_past_due(db_session, create_payment, create_subscription):
    service = PaymentService(db_session)
    sub = await create_subscription()
    payment = await create_payment(provider_transaction_id="txn-fail-1", plan_id=sub.plan_id)

    event = WebhookEvent(
        event_type="payment.failed",
        provider_transaction_id="txn-fail-1",
        amount=990_000,
        currency="RUB",
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    assert payment.status == PaymentStatusEnum.FAILED
    refreshed = await service.get_subscription(sub.workspace_id)
    assert refreshed.status == SubscriptionStatusEnum.PAST_DUE


async def test_webhook_topup_failure_does_not_suspend_subscription(db_session, create_payment, create_subscription):
    service = PaymentService(db_session)
    sub = await create_subscription()
    payment = await create_payment(provider_transaction_id="txn-topup-fail", plan_id=None)

    event = WebhookEvent(
        event_type="payment.failed",
        provider_transaction_id="txn-topup-fail",
        amount=50_000,
        currency="RUB",
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    assert payment.status == PaymentStatusEnum.FAILED
    refreshed = await service.get_subscription(sub.workspace_id)
    assert refreshed.status == SubscriptionStatusEnum.ACTIVE  # untouched by an unrelated top-up failure


async def test_reactivation_resets_period_debit_minor(db_session, test_user, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.PAST_DUE, period_debit_minor=80_000)
    service = PaymentService(db_session)
    result = await service._activate_or_create_subscription(
        workspace_id=test_user.workspace_id,
        plan_id=sub.plan_id,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    assert result.status == SubscriptionStatusEnum.ACTIVE
    assert result.period_debit_minor == 0


async def test_wire_underpayment_credits_paid_not_invoiced(db_session, create_payment, create_subscription):
    sub = await create_subscription(credit_balance=0)
    await create_payment(
        provider_transaction_id="txn-wire-short",
        amount=100_000,
        plan_id=None,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
    )
    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-wire-short",
        amount=40_000,
        currency="RUB",
    )
    service = PaymentService(db_session)
    await service.process_payment_webhook(event, PaymentProviderEnum.TBANK_BUSINESS, skip_cross_check=True)
    refreshed = await service.get_subscription(sub.workspace_id)
    assert refreshed.credit_balance == 40_000  # paid 40k, not the invoiced 100k


async def test_tbank_invoice_success_credits_full_amount(db_session, create_payment, create_subscription):
    sub = await create_subscription(credit_balance=0)
    await create_payment(
        provider_transaction_id="txn-tbank-paid",
        amount=100_000,
        plan_id=None,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
    )
    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-tbank-paid",
        amount=0,
        currency="RUB",
    )
    service = PaymentService(db_session)
    await service.process_payment_webhook(event, PaymentProviderEnum.TBANK_BUSINESS, skip_cross_check=True)
    refreshed = await service.get_subscription(sub.workspace_id)
    assert refreshed.credit_balance == 100_000  # full invoiced amount, not 0


async def test_refund_webhook_claws_back_and_is_idempotent(db_session, create_payment, create_subscription):
    sub = await create_subscription(credit_balance=100_000)
    await create_payment(
        provider_transaction_id="txn-orig-refund",
        amount=100_000,
        plan_id=None,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        status=PaymentStatusEnum.SUCCEEDED,
    )
    event = WebhookEvent(
        event_type=WebhookEventType.REFUND,
        provider_transaction_id="txn-orig-refund",
        amount=50_000,
        currency="RUB",
        metadata={"refund_id": "refund-xyz"},
    )
    service = PaymentService(db_session)
    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)
    first = await service.get_subscription(sub.workspace_id)
    assert first.credit_balance == 50_000  # clawed back 50k once

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)  # duplicate webhook
    second = await service.get_subscription(sub.workspace_id)
    assert second.credit_balance == 50_000  # NOT clawed twice


def test_bepaid_refund_webhook_maps_to_parent_payment():
    event = BePaidProvider._parse_webhook_data(
        {
            "status": "successful",
            "type": "refund",
            "uid": "refund-uid",
            "parent_uid": "orig-uid",
            "amount": 50_000,
            "currency": "RUB",
        }
    )
    assert event.event_type == WebhookEventType.REFUND
    assert event.provider_transaction_id == "orig-uid"  # the ORIGINAL payment, not the refund's own uid
    assert event.metadata["refund_id"] == "refund-uid"
    assert event.amount == 50_000


def test_cloudpayments_refund_webhook_maps_to_original_payment():
    event = CloudPaymentsProvider._parse_webhook_data(
        {
            "PaymentTransactionId": 111,
            "TransactionId": 222,
            "Amount": 500.0,
            "Currency": "RUB",
        }
    )
    assert event.event_type == WebhookEventType.REFUND
    assert event.provider_transaction_id == "111"  # the ORIGINAL payment
    assert event.metadata["refund_id"] == "222"
    assert event.amount == 50_000


async def test_webhook_refund_succeeded_is_logged_but_not_auto_processed(db_session, create_payment):
    service = PaymentService(db_session)
    payment = await create_payment(status=PaymentStatusEnum.SUCCEEDED, provider_transaction_id="txn-refund-1")

    event = WebhookEvent(
        event_type="refund.succeeded",
        provider_transaction_id="txn-refund-1",
        amount=990_000,
        currency="RUB",
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)
    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.SUCCEEDED  # unchanged


async def test_webhook_unknown_event_type_ignored(db_session):
    service = PaymentService(db_session)
    event = WebhookEvent(
        event_type="some.unknown.event",
        provider_transaction_id="txn-unknown",
        amount=100,
        currency="EUR",
    )
    # Should not raise.
    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)


@pytest.mark.parametrize(
    "event_type",
    ["payment.succeeded", "payment.failed", "refund.succeeded"],
)
async def test_webhook_payment_not_found_is_noop(db_session, event_type):
    service = PaymentService(db_session)
    event = WebhookEvent(
        event_type=event_type,
        provider_transaction_id="nonexistent-txn",
        amount=100,
        currency="EUR",
    )
    # Should not raise -- just logs a warning.
    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)


async def test_checkout_success(db_session, test_user, test_billing_plan):
    service = PaymentService(db_session)
    mock_result = CheckoutResult(
        success=True,
        checkout_token="tok_test_123",
        redirect_url="https://pay.example.com/tok_test_123",
        provider_payment_id="prov_pay_1",
    )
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
            success_url="https://app.alloya.ru/billing/success",
            fail_url="https://app.alloya.ru/billing/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )

    assert result.checkout_token == "tok_test_123"
    assert result.redirect_url == "https://pay.example.com/tok_test_123"
    assert result.payment_id is not None

    # Verify the provider was called with correct arguments.
    mock_provider.create_checkout.assert_called_once()
    call_kwargs = mock_provider.create_checkout.call_args.kwargs
    assert call_kwargs["amount"] == test_billing_plan.monthly_price
    assert call_kwargs["currency"] == test_billing_plan.currency.value
    assert call_kwargs["customer_email"] == "test@example.com"
    assert "api.alloya.ru" in call_kwargs["notification_url"]


async def test_checkout_plan_not_found(db_session, test_user):
    service = PaymentService(db_session)
    with pytest.raises(ValueError, match="План не найден"):
        await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=uuid4(),
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="test@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_checkout_inactive_plan(db_session, test_user, create_billing_plan):
    service = PaymentService(db_session)
    inactive_plan = await create_billing_plan(slug="inactive-checkout", is_active=False)

    with pytest.raises(ValueError, match="недоступен"):
        await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=inactive_plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="test@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_checkout_free_plan(db_session, test_user, create_billing_plan):
    service = PaymentService(db_session)
    free_plan = await create_billing_plan(slug="free-checkout", monthly_price=0)

    with pytest.raises(ValueError, match="Нельзя оформить оплату бесплатного плана"):
        await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=free_plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="test@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_checkout_provider_failure(db_session, test_user, test_billing_plan):
    service = PaymentService(db_session)
    mock_result = CheckoutResult(success=False, error="Provider unavailable")
    mock_provider = AsyncMock()
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.payment.create_payment_provider", return_value=mock_provider),
        patch("src.services.payment.CONFIG") as mock_config,
    ):
        mock_config.DOMAIN = "api.alloya.ru"
        with pytest.raises(ValueError, match="Provider unavailable"):
            await service.create_checkout(
                workspace_id=test_user.workspace_id,
                plan_id=test_billing_plan.id,
                payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
                customer_email="test@example.com",
                success_url="https://example.com/ok",
                fail_url="https://example.com/fail",
                billing_interval=BillingIntervalEnum.MONTHLY,
            )


async def test_checkout_debounce_returns_existing_widget_on_double_click(db_session, test_user, test_billing_plan):
    service = PaymentService(db_session)
    mock_result = CheckoutResult(
        success=True,
        checkout_token="tok_debounce",
        redirect_url="https://pay.example.com/tok_debounce",
        provider_payment_id="prov_debounce",
    )
    mock_provider = AsyncMock()
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    kwargs = {
        "workspace_id": test_user.workspace_id,
        "plan_id": test_billing_plan.id,
        "payment_provider": PaymentProviderEnum.CLOUDPAYMENTS,
        "customer_email": "test@example.com",
        "success_url": "https://app.alloya.ru/ok",
        "fail_url": "https://app.alloya.ru/fail",
        "billing_interval": BillingIntervalEnum.MONTHLY,
    }

    with (
        patch("src.services.payment.create_payment_provider", return_value=mock_provider),
        patch("src.services.payment.CONFIG") as mock_config,
    ):
        mock_config.DOMAIN = "api.alloya.ru"
        first = await service.create_checkout(**kwargs)
        second = await service.create_checkout(**kwargs)

    # Second click within the debounce window must not hit the provider again.
    mock_provider.create_checkout.assert_called_once()
    assert first.payment_id == second.payment_id
    assert second.checkout_token == "tok_debounce"
    assert second.redirect_url == "https://pay.example.com/tok_debounce"


async def test_idempotency_duplicate_succeeded_webhook_skipped(
    db_session,
    create_payment,
    test_user,
    test_billing_plan,
):
    service = PaymentService(db_session)
    payment = await create_payment(
        status=PaymentStatusEnum.SUCCEEDED,
        provider_transaction_id="txn-already-done",
        paid_at=utcnow(),
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-already-done",
        amount=990_000,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
        token="tok_should_not_save",
    )

    # Process -- should be a no-op due to idempotency guard.
    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    # Signup provisions a TRIALING sub; an idempotent duplicate webhook
    # must NOT mutate it (no activation, no plan change).
    sub = await service.get_subscription(test_user.workspace_id)
    assert sub is not None
    assert sub.status == SubscriptionStatusEnum.TRIALING
    assert sub.plan.slug == "trial"

    # No payment method should be saved.
    methods = await service.list_payment_methods(test_user.workspace_id)
    assert len(methods) == 0


async def test_idempotency_payment_found_by_metadata_payment_id(db_session, create_payment, test_billing_plan):
    service = PaymentService(db_session)
    payment = await create_payment(
        provider_transaction_id=None,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="new-txn-id",
        amount=990_000,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.provider_transaction_id == "new-txn-id"


async def test_renewal_success(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="renewal-ok")
    sub = await create_subscription(plan=plan)
    await create_payment_method()

    mock_result = ChargeResult(success=True, provider_transaction_id="txn-renewed-123")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider):
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "renewed"
    assert "payment_id" in result

    # Verify the provider was called correctly.
    mock_provider.charge_token.assert_called_once()
    call_kwargs = mock_provider.charge_token.call_args.kwargs
    assert call_kwargs["amount"] == plan.monthly_price
    assert call_kwargs["currency"] == plan.currency.value
    assert call_kwargs["customer_email"] == test_user.user.email


async def test_renewal_subscription_not_found():
    result = await process_subscription_renewal(str(uuid4()))
    assert result["status"] == "not_found"


async def test_renewal_not_active(create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.CANCELLED)
    result = await process_subscription_renewal(str(sub.id))
    assert result["status"] == "skipped"
    assert result["reason"] == "cancelled"


async def test_renewal_cancel_at_period_end(db_session, create_subscription):
    sub = await create_subscription(cancel_at_period_end=True)
    result = await process_subscription_renewal(str(sub.id))
    assert result["status"] == "cancelled"

    # Verify subscription status changed in DB.
    db_result = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated = db_result.scalar_one()
    assert updated.status == SubscriptionStatusEnum.CANCELLED


async def test_renewal_no_payment_method(db_session, create_subscription):
    sub = await create_subscription()
    result = await process_subscription_renewal(str(sub.id))
    assert result["status"] == "past_due"
    assert result["reason"] == "no_payment_method"

    # Verify subscription marked as past_due.
    db_result = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated = db_result.scalar_one()
    assert updated.status == SubscriptionStatusEnum.PAST_DUE


async def test_renewal_charge_failure(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan(slug="renewal-fail")
    sub = await create_subscription(plan=plan)
    await create_payment_method()

    mock_result = ChargeResult(success=False, error="Insufficient funds")
    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(return_value=mock_result)

    with patch("src.services.subscription_renewal.create_payment_provider", return_value=mock_provider):
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "failed"
    assert result["error"] == "Insufficient funds"

    # Subscription should be past_due.
    db_result = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated = db_result.scalar_one()
    assert updated.status == SubscriptionStatusEnum.PAST_DUE


async def test_renewal_idempotency_skips_duplicate(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment,
    create_payment_method,
):
    plan = await create_billing_plan(slug="renewal-idem")
    sub = await create_subscription(plan=plan)
    await create_payment_method()

    # Pre-create a successful payment in the current billing period.
    await create_payment(
        status=PaymentStatusEnum.SUCCEEDED,
        subscription_id=sub.id,
        created_at=sub.current_period_start + timedelta(seconds=1),
    )

    result = await process_subscription_renewal(str(sub.id))
    assert result["status"] == "skipped"
    assert result["reason"] == TaskSkipReasonEnum.ALREADY_PROCESSED


async def test_get_payment_by_id(db_session, create_payment):
    service = PaymentService(db_session)
    payment = await create_payment()
    found = await service.get_payment_by_id(payment.id)
    assert found is not None
    assert found.id == payment.id


async def test_get_payment_by_id_not_found(db_session):
    service = PaymentService(db_session)
    result = await service.get_payment_by_id(uuid4())
    assert result is None


async def test_webhook_updates_existing_subscription(
    db_session,
    create_payment,
    create_subscription,
    create_billing_plan,
    test_user,
):
    service = PaymentService(db_session)
    old_plan = await create_billing_plan(slug="old-plan-upd")
    new_plan = await create_billing_plan(slug="new-plan-upd", monthly_price=2_990_000)
    await create_subscription(plan=old_plan)
    payment = await create_payment(
        provider_transaction_id="txn-update-sub",
        amount=2_990_000,
        plan_id=new_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-update-sub",
        amount=2_990_000,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    refreshed_sub = await service.get_subscription(test_user.workspace_id)
    assert refreshed_sub.plan_id == new_plan.id
    assert refreshed_sub.status == SubscriptionStatusEnum.ACTIVE


async def test_find_payment_by_invalid_tracking_id(db_session):
    service = PaymentService(db_session)
    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="",
        amount=100,
        currency="EUR",
        metadata={"payment_id": "garbage-not-uuid"},
    )
    # Should not raise -- just returns None for the payment.
    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)


@pytest.mark.parametrize(
    "amount,currency",
    [
        (100, "RUB"),  # wrong amount
        (990_000, "USD"),  # wrong currency
    ],
    ids=["amount_mismatch", "currency_mismatch"],
)
async def test_mismatch_rejects_webhook(db_session, create_payment, amount, currency):
    service = PaymentService(db_session)
    payment = await create_payment(provider_transaction_id="txn-mismatch")

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-mismatch",
        amount=amount,
        currency=currency,
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)
    # Payment should be marked failed due to mismatch.
    assert payment.status == PaymentStatusEnum.FAILED


async def test_plan_price_mismatch_rejects_subscription(db_session, create_payment, create_billing_plan, test_user):
    service = PaymentService(db_session)
    plan = await create_billing_plan(slug="expensive-plan", monthly_price=2_990_000)
    payment = await create_payment(
        provider_transaction_id="txn-price-mismatch",
        amount=990_000,  # charged 9,900 but plan costs 29,900
        plan_id=plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-price-mismatch",
        amount=990_000,
        currency="RUB",
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    # Validation-first: plan price mismatch causes early return — payment marked FAILED.
    assert payment.status == PaymentStatusEnum.FAILED
    # The pre-existing TRIALING sub must remain untouched — a price-mismatched
    # charge never activates a plan, and must not clobber the trial either.
    sub = await service.get_subscription(test_user.workspace_id)
    assert sub is not None
    assert sub.status == SubscriptionStatusEnum.TRIALING
    assert sub.plan.slug == "trial"


async def test_delete_only_default_method_with_active_sub_blocked(
    db_session,
    create_payment_method,
    create_subscription,
):
    service = PaymentService(db_session)
    await create_subscription()
    method = await create_payment_method()

    with pytest.raises(ValueError, match="Нельзя удалить"):
        await service.delete_payment_method(method.workspace_id, method.id)


async def test_delete_non_default_method_with_active_sub_allowed(
    db_session,
    create_payment_method,
    create_subscription,
    test_user,
):
    service = PaymentService(db_session)
    await create_subscription()
    await create_payment_method()  # Default
    non_default = await create_payment_method(is_default=False, card_last_four="9999")

    result = await service.delete_payment_method(test_user.workspace_id, non_default.id)
    assert result is True


async def test_delete_only_method_without_active_sub_allowed(db_session, create_payment_method, test_user):
    service = PaymentService(db_session)
    method = await create_payment_method()

    result = await service.delete_payment_method(test_user.workspace_id, method.id)
    assert result is True


async def test_set_default_promotes_target_and_demotes_others(db_session, create_payment_method, test_user):
    service = PaymentService(db_session)
    current_default = await create_payment_method(card_last_four="1111")
    new_target = await create_payment_method(card_last_four="2222", is_default=False)

    promoted = await service.set_default_payment_method(test_user.workspace_id, new_target.id)
    assert promoted.id == new_target.id
    assert promoted.is_default is True

    refreshed_old = (
        await db_session.execute(select(PaymentMethod).where(PaymentMethod.id == current_default.id))
    ).scalar_one()
    assert refreshed_old.is_default is False


async def test_set_default_is_idempotent_on_already_default(db_session, create_payment_method, test_user):
    service = PaymentService(db_session)
    method = await create_payment_method(card_last_four="1111")

    result = await service.set_default_payment_method(test_user.workspace_id, method.id)
    assert result.id == method.id
    assert result.is_default is True


async def test_set_default_rejects_method_from_other_workspace(db_session, create_payment_method):
    service = PaymentService(db_session)
    method = await create_payment_method(is_default=False)

    with pytest.raises(ValueError, match="не найден"):
        await service.set_default_payment_method(uuid4(), method.id)


async def test_set_default_per_provider_isolation(db_session, create_payment_method, test_user):
    service = PaymentService(db_session)
    cp_default = await create_payment_method(card_last_four="1111", payment_provider=PaymentProviderEnum.CLOUDPAYMENTS)
    bp_default = await create_payment_method(card_last_four="2222", payment_provider=PaymentProviderEnum.BEPAID)
    cp_new = await create_payment_method(
        card_last_four="3333", payment_provider=PaymentProviderEnum.CLOUDPAYMENTS, is_default=False
    )

    await service.set_default_payment_method(test_user.workspace_id, cp_new.id)

    refreshed_cp_old = (
        await db_session.execute(select(PaymentMethod).where(PaymentMethod.id == cp_default.id))
    ).scalar_one()
    refreshed_bp = (
        await db_session.execute(select(PaymentMethod).where(PaymentMethod.id == bp_default.id))
    ).scalar_one()
    assert refreshed_cp_old.is_default is False
    assert refreshed_bp.is_default is True


async def test_delete_default_auto_promotes_most_recent_successor(db_session, create_payment_method, test_user):
    service = PaymentService(db_session)
    now = utcnow()
    oldest = await create_payment_method(card_last_four="1111", is_default=False, created_at=now - timedelta(hours=3))
    middle = await create_payment_method(card_last_four="2222", is_default=False, created_at=now - timedelta(hours=2))
    newest_default = await create_payment_method(
        card_last_four="3333", is_default=True, created_at=now - timedelta(hours=1)
    )

    result = await service.delete_payment_method(test_user.workspace_id, newest_default.id)
    assert result is True

    refreshed_middle = (
        await db_session.execute(select(PaymentMethod).where(PaymentMethod.id == middle.id))
    ).scalar_one()
    refreshed_oldest = (
        await db_session.execute(select(PaymentMethod).where(PaymentMethod.id == oldest.id))
    ).scalar_one()
    assert refreshed_middle.is_default is True
    assert refreshed_oldest.is_default is False


async def test_delete_non_default_does_not_change_other_defaults(db_session, create_payment_method, test_user):
    service = PaymentService(db_session)
    current_default = await create_payment_method(card_last_four="1111")
    non_default = await create_payment_method(card_last_four="2222", is_default=False)

    await service.delete_payment_method(test_user.workspace_id, non_default.id)

    refreshed = (
        await db_session.execute(select(PaymentMethod).where(PaymentMethod.id == current_default.id))
    ).scalar_one()
    assert refreshed.is_default is True


@pytest.mark.parametrize(
    "initial_status",
    [SubscriptionStatusEnum.CANCELLED, SubscriptionStatusEnum.PAST_DUE],
    ids=["already_cancelled", "past_due"],
)
async def test_cancel_non_active_subscription_still_flips_cancel_at_period_end(
    db_session,
    create_subscription,
    initial_status,
):
    # Cancel always means "at period end" — the renewal cron handles the terminal flip.
    service = PaymentService(db_session)
    sub = await create_subscription(status=initial_status)
    result = await service.cancel_subscription(sub.workspace_id)
    assert result is not None
    assert result.cancel_at_period_end is True
    assert result.cancelled_at is not None


async def test_failed_webhook_for_already_failed_payment(db_session, create_payment):
    service = PaymentService(db_session)
    payment = await create_payment(status=PaymentStatusEnum.FAILED, provider_transaction_id="txn-already-failed")

    event = WebhookEvent(
        event_type="payment.failed",
        provider_transaction_id="txn-already-failed",
        amount=990_000,
        currency="RUB",
    )

    # Should not raise.
    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)
    assert payment.status == PaymentStatusEnum.FAILED


async def test_card_expiry_validation_in_webhook(
    db_session,
    create_payment,
    test_user,
    test_billing_plan,
):
    service = PaymentService(db_session)
    await create_payment(
        provider_transaction_id="txn-bad-expiry",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-bad-expiry",
        amount=990_000,
        currency="RUB",
        token="tok_bad_expiry",
        card_last_four="1234",
        card_brand="Visa",
        card_expiry_month=13,  # invalid month
        card_expiry_year=99,  # invalid year
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    methods = await service.list_payment_methods(test_user.workspace_id)
    assert len(methods) == 1
    assert methods[0].card_expiry_month is None  # cleaned
    assert methods[0].card_expiry_year is None  # cleaned
