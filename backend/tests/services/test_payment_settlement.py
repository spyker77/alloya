from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from src.enums.billing import (
    BillingIntervalEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.notification import NotificationEventEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.payments.base import WebhookEvent, WebhookEventType
from src.infrastructure.payments.bepaid import BePaidProvider
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider
from src.models.billing import PaymentRefund, Subscription
from src.services.payment import PaymentService
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.time_utils import utcnow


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
        def polls_channel(self, channel):
            return True

        async def get_sbp_status(self, qrc_id):
            return None

        async def get_invoice_status(self, document_id):
            return WebhookEvent(
                event_type="payment.failed",
                provider_transaction_id=document_id,
                amount=500_000,
                currency="RUB",
            )

    monkeypatch.setattr("src.services.payment_settlement.create_wire_provider", lambda provider: _BankReportsFailed())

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
    sub = await create_subscription(current_period_end=utcnow() - timedelta(days=2))
    payment = await create_payment(provider_transaction_id="txn-fail-1", plan_id=sub.plan_id, subscription_id=sub.id)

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


async def test_webhook_payment_failed_tells_the_customer_once(db_session, create_payment, create_subscription):
    service = PaymentService(db_session)
    sub = await create_subscription(current_period_end=utcnow() - timedelta(days=2))
    first = await create_payment(provider_transaction_id="txn-notice-1", plan_id=sub.plan_id, subscription_id=sub.id)
    second = await create_payment(provider_transaction_id="txn-notice-2", plan_id=sub.plan_id, subscription_id=sub.id)

    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as kiq:
        await service.process_payment_webhook(
            WebhookEvent(
                event_type="payment.failed",
                provider_transaction_id="txn-notice-1",
                amount=990_000,
                currency="RUB",
            ),
            PaymentProviderEnum.CLOUDPAYMENTS,
        )
        notices = [c for c in kiq.await_args_list if c.kwargs["event"] == NotificationEventEnum.BILLING_PAST_DUE.value]

    assert first.status == PaymentStatusEnum.FAILED
    assert len(notices) == 1

    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as kiq:
        await service.process_payment_webhook(
            WebhookEvent(
                event_type="payment.failed",
                provider_transaction_id="txn-notice-2",
                amount=990_000,
                currency="RUB",
            ),
            PaymentProviderEnum.CLOUDPAYMENTS,
        )
        repeats = [c for c in kiq.await_args_list if c.kwargs["event"] == NotificationEventEnum.BILLING_PAST_DUE.value]

    assert second.status == PaymentStatusEnum.FAILED
    assert repeats == []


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


async def test_reactivation_resets_cycle_debit_minor(db_session, test_user, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.PAST_DUE, cycle_debit_minor=80_000)
    service = PaymentService(db_session)
    result = await service._activate_or_create_subscription(
        workspace_id=test_user.workspace_id,
        plan_id=sub.plan_id,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    assert result.status == SubscriptionStatusEnum.ACTIVE
    assert result.cycle_debit_minor == 0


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


async def test_full_plan_refund_cancels_the_subscription(
    db_session,
    create_payment,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await create_payment(
        provider_transaction_id="txn-plan-refund",
        amount=100_000,
        plan_id=sub.plan_id,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        status=PaymentStatusEnum.SUCCEEDED,
    )
    phone = await create_phone_number(
        phone_number="+74950000301",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="exolve-refund-1",
    )
    service = PaymentService(db_session)

    await service.record_refund("txn-plan-refund", 100_000)

    updated = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert updated.status == SubscriptionStatusEnum.CANCELLED
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.POOLED


async def test_partial_plan_refund_leaves_access_for_a_human(
    db_session,
    create_payment,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await create_payment(
        provider_transaction_id="txn-plan-partial",
        amount=100_000,
        plan_id=sub.plan_id,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        status=PaymentStatusEnum.SUCCEEDED,
    )
    phone = await create_phone_number(
        phone_number="+74950000302",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="exolve-refund-2",
    )
    service = PaymentService(db_session)

    await service.record_refund("txn-plan-partial", 40_000)

    updated = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert updated.status == SubscriptionStatusEnum.ACTIVE
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.ACTIVE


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
    event = CloudPaymentsProvider._parse_notification(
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


async def test_a_real_notification_credits_the_payment_though_its_transaction_id_differs(
    db_session,
    create_payment,
    test_user,
    test_billing_plan,
):
    service = PaymentService(db_session)
    payment = await create_payment(
        provider_transaction_id="gASGZVgUN21hcpPF",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    event = CloudPaymentsProvider._parse_notification(
        {
            "TransactionId": 55512345,
            "Amount": 9900.0,
            "Currency": "RUB",
            "Status": "Completed",
            "InvoiceId": str(payment.id),
            "Data": {"workspace_id": str(test_user.workspace_id), "payment_id": str(payment.id)},
        }
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.SUCCEEDED


async def test_a_refund_finds_its_payment_though_the_transaction_ids_never_matched(
    db_session,
    create_payment,
    test_user,
    test_billing_plan,
):
    service = PaymentService(db_session)
    payment = await create_payment(
        provider_transaction_id="gASGZVgUN21hcpPF",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        status=PaymentStatusEnum.SUCCEEDED,
    )

    event = CloudPaymentsProvider._parse_notification(
        {
            "TransactionId": 777,
            "PaymentTransactionId": 55512345,
            "Amount": 9900.0,
            "Currency": "RUB",
            "InvoiceId": str(payment.id),
        }
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    await db_session.refresh(payment)
    assert payment.refunded_amount == 990_000


async def test_a_refund_recorded_before_the_ledger_migration_is_not_applied_twice(
    db_session,
    create_payment,
    create_subscription,
):
    sub = await create_subscription(credit_balance=100_000)
    payment = await create_payment(
        provider_transaction_id="txn-legacy-refund",
        amount=100_000,
        plan_id=None,
        status=PaymentStatusEnum.SUCCEEDED,
        refunded_amount=40_000,
    )
    db_session.add(PaymentRefund(payment_id=payment.id, amount_minor=40_000, provider_refund_id="refund-legacy-1"))
    await db_session.commit()

    service = PaymentService(db_session)
    await service._apply_refund(payment, 40_000, "refund-legacy-1")

    await db_session.refresh(payment)
    await db_session.refresh(sub)
    assert payment.refunded_amount == 40_000
    assert sub.credit_balance == 100_000
