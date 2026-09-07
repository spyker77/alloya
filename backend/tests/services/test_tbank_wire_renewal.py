import asyncio
from argparse import Namespace
from contextlib import asynccontextmanager
from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import time_machine
from scripts.activate_wire_payment import _run as record_wire_receipt
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from src.enums.billing import (
    BalanceReasonEnum,
    BillingIntervalEnum,
    EntitlementHoldReasonEnum,
    LegalEntityProfileStatusEnum,
    LegalFormEnum,
    PaymentChannelEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
    TaxIdKindEnum,
)
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.db import async_session_maker
from src.infrastructure.payments.base import WebhookEvent, WebhookEventType
from src.infrastructure.payments.tbank_business import TBankBusinessProvider
from src.models.balance_entry import BalanceEntry
from src.models.billing import BillingPlan, Invoice, LegalEntityProfile, Payment, PaymentReceipt, Subscription
from src.services import subscription_renewal
from src.services.billing import resolve_entitlement
from src.services.financial_lock import lock_workspace_subscription
from src.services.ledger import apply_balance_delta
from src.services.payment import PaymentService
from src.services.payment_errors import BillingPlanUnavailable, RenewalPaymentPending, TooManyPendingWirePayments
from src.services.payment_purchase import MAX_PENDING_WIRE_PAYMENTS
from src.services.payment_reconciler import PaymentReconciler, mark_payment_failed
from src.services.renewal_settlement import settle_renewal_from_credit
from src.services.subscription_renewal import (
    RETRY_DELAYS_DAYS,
    WIRE_RENEWAL_GRACE_DAYS,
    process_subscription_renewal,
    process_wire_renewal,
)
from src.services.subscription_state import note_unpaid_invoice, termination_at
from src.services.workspace import WorkspaceService
from src.utils.currency import format_amount
from src.utils.time_utils import utcnow


async def _seed_wire_subscription(
    db_session,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    period_end_in_past: bool = False,
) -> tuple[Subscription, LegalEntityProfile]:
    now = utcnow()
    period_start = now - timedelta(days=31 if period_end_in_past else 1)
    period_end = now - timedelta(days=1) if period_end_in_past else now + timedelta(days=30)

    sub = await create_subscription(
        plan=test_billing_plan,
        status=SubscriptionStatusEnum.ACTIVE,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        billing_anchor_day=now.day,
        billing_interval=BillingIntervalEnum.MONTHLY,
        current_period_start=period_start,
        current_period_end=period_end,
    )

    profile = await create_legal_entity_profile(
        entity_name="ООО Renewal Test",
        contact_email="bills@renewal.ru",
        status=LegalEntityProfileStatusEnum.PAID,
    )
    await db_session.commit()
    return sub, profile


async def test_wire_renewal_issues_new_invoice_and_marks_grace(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    captured = patch_wire_provider(
        PaymentProviderEnum.TBANK_BUSINESS,
        {"invoiceId": "tbk_renewal_uuid", "pdfUrl": "https://x/r.pdf"},
    )

    sub, _ = await _seed_wire_subscription(
        db_session,
        test_billing_plan,
        create_subscription,
        create_legal_entity_profile,
        period_end_in_past=True,
    )
    original_period_end = sub.current_period_end

    result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "wire_invoice_issued"
    assert result["payment_id"] is not None
    assert result["grace_until"] is not None
    assert len(captured["requests"]) == 1
    assert "/v1/invoice/send" in captured["requests"][0]["url"]

    await db_session.refresh(sub)
    # Subscription stays ACTIVE — wire payment hasn't arrived yet.
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    # Period did NOT advance — that happens on InvoicePaidEvent webhook.
    assert sub.current_period_end == original_period_end
    # Grace deadline is set in the future, ~14 days out.
    assert sub.next_retry_at is not None
    now = utcnow()
    assert (sub.next_retry_at - now) > timedelta(days=13)
    assert sub.dunning_attempts == 1


async def test_wire_renewal_without_profile_marks_past_due(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    captured = patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "wont-be-called"})

    now = utcnow()
    sub = await create_subscription(
        plan=test_billing_plan,
        status=SubscriptionStatusEnum.ACTIVE,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        billing_anchor_day=now.day,
        billing_interval=BillingIntervalEnum.MONTHLY,
        current_period_start=now - timedelta(days=31),
        current_period_end=now - timedelta(days=1),
    )
    await db_session.commit()

    result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "past_due"
    assert result["reason"] == "no_legal_profile"
    assert captured["requests"] == []

    await db_session.refresh(sub)
    assert sub.status == SubscriptionStatusEnum.PAST_DUE
    assert sub.dunning_attempts == 1
    assert sub.next_retry_at is not None
    assert sub.retry_count == 0


async def test_a_bank_api_failure_walks_the_provider_ladder_not_the_dunning_one(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"message": "validation error"}, status=422)

    sub, _ = await _seed_wire_subscription(
        db_session,
        test_billing_plan,
        create_subscription,
        create_legal_entity_profile,
        period_end_in_past=True,
    )
    assert sub.dunning_attempts == 0

    result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "failed"
    assert result["reason"] == "t_api_error"

    await db_session.refresh(sub)
    assert sub.retry_count == 1
    assert sub.dunning_attempts == 0
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.next_retry_at is not None


async def test_a_bank_api_that_keeps_failing_parks_the_subscription_for_ops_instead_of_cancelling(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"message": "validation error"}, status=422)

    sub, _ = await _seed_wire_subscription(
        db_session,
        test_billing_plan,
        create_subscription,
        create_legal_entity_profile,
        period_end_in_past=True,
    )
    sub.retry_count = len(RETRY_DELAYS_DAYS)
    await db_session.commit()

    result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "failed"
    await db_session.refresh(sub)
    assert sub.status == SubscriptionStatusEnum.PAST_DUE
    assert sub.cancelled_at is None
    assert sub.dunning_attempts == 0


async def test_wire_renewal_idempotent_against_double_invocation(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    captured = patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "tbk_idem_uuid"})

    sub, _ = await _seed_wire_subscription(
        db_session,
        test_billing_plan,
        create_subscription,
        create_legal_entity_profile,
        period_end_in_past=True,
    )

    r1 = await process_subscription_renewal(str(sub.id))
    r2 = await process_subscription_renewal(str(sub.id))

    assert r1["status"] == "wire_invoice_issued"
    # Second call: the existing-payment check at the top of the task catches the
    # PENDING wire payment and skips.
    assert r2["status"] == "skipped"
    # Only one T-API hit total.
    assert len(captured["requests"]) == 1


async def test_wire_renewal_full_credit_advances_period_without_t_api(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    captured = patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "wont-be-called"})

    sub, _ = await _seed_wire_subscription(
        db_session,
        test_billing_plan,
        create_subscription,
        create_legal_entity_profile,
        period_end_in_past=True,
    )
    # Top up credit_balance to cover the monthly plan price entirely.
    sub.credit_balance = test_billing_plan.monthly_price + 1000
    await db_session.commit()

    original_period_end = sub.current_period_end

    result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "wire_renewed_via_credit"
    assert result["credit_applied"] == test_billing_plan.monthly_price
    assert len(captured["requests"]) == 0

    await db_session.refresh(sub)
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    # Period DID advance — no payment needed.
    assert sub.current_period_end > original_period_end
    # Credit was debited.
    assert sub.credit_balance == 1000

    invoice = (
        await db_session.execute(select(Invoice).where(Invoice.workspace_id == test_user.workspace_id))
    ).scalar_one()
    assert invoice.credit_applied == test_billing_plan.monthly_price
    assert invoice.payment_id is None


async def test_wire_reconciler_promotes_paid_invoice_to_succeeded(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    captured = patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"status": "PAID"})

    # Aged-out payment (created 4 days ago — past the 3-day wire reconcile age).
    invoice_id = "11111111-1111-1111-1111-111111111111"
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        provider_transaction_id=invoice_id,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    # Backdate created_at past the reconcile age cutoff.
    payment.created_at = utcnow() - timedelta(days=4)
    await db_session.commit()

    stats = await PaymentReconciler().reconcile_wire_invoices()

    assert stats["checked"] == 1
    assert stats["succeeded"] == 1
    assert len(captured["requests"]) == 1
    assert "/v1/openapi/invoice/" in captured["requests"][0]["url"]
    assert invoice_id in captured["requests"][0]["url"]

    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.SUCCEEDED


async def test_wire_reconciler_marks_failed_past_grace(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"status": "SUBMITTED"})  # not yet paid

    invoice_id = "22222222-2222-2222-2222-222222222222"
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        provider_transaction_id=invoice_id,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    # Way past the 21-day grace ceiling.
    payment.created_at = utcnow() - timedelta(days=30)
    await db_session.commit()

    stats = await PaymentReconciler().reconcile_wire_invoices()

    assert stats["expired_to_failed"] == 1

    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.FAILED
    assert payment.provider_data is not None
    assert payment.provider_data.get("reconcile_reason") == "grace_exceeded"


async def test_wire_reconciler_skips_fresh_payments(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    captured = patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"status": "PAID"})

    await create_payment(
        amount=10000,
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        provider_transaction_id="33333333-3333-3333-3333-333333333333",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    await db_session.commit()

    stats = await PaymentReconciler().reconcile_wire_invoices()

    assert stats["checked"] == 0
    assert len(captured["requests"]) == 0


async def test_wire_reconciler_force_fails_on_t_api_persistent_errors(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    # T-API returns 500 — provider's get_status returns None on transport error.
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"error": "internal"}, status=500)

    invoice_id = "66666666-6666-6666-6666-666666666666"
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        provider_transaction_id=invoice_id,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    # Way past the 21-day max age — well into territory where T-API errors are not transient.
    payment.created_at = utcnow() - timedelta(days=35)
    await db_session.commit()

    stats = await PaymentReconciler().reconcile_wire_invoices()

    assert stats["expired_to_failed"] == 1

    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.FAILED
    assert payment.provider_data is not None
    assert payment.provider_data.get("reconcile_reason") == "reconcile_exhausted"


@pytest.mark.parametrize("status_value", ["EXPIRED", "CANCELLED", "DRAFT", "FOO_FUTURE_STATUS"])
async def test_wire_reconciler_unknown_status_is_conservative_until_max_age(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
    patch_wire_provider,
    status_value,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"status": status_value})

    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        provider_transaction_id=str(uuid4()),
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    # Within max age — non-terminal status alone shouldn't auto-fail.
    payment.created_at = utcnow() - timedelta(days=5)
    await db_session.commit()

    stats = await PaymentReconciler().reconcile_wire_invoices()

    assert stats["checked"] == 1
    assert stats["still_pending"] == 1

    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.PENDING


async def test_card_reconciler_excludes_wire_payments(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    captured = patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"status": "PAID"})

    # Wire payment that the card reconciler should skip.
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        provider_transaction_id="44444444-4444-4444-4444-444444444444",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    payment.created_at = utcnow() - timedelta(hours=1)
    await db_session.commit()

    await PaymentReconciler().reconcile()
    # The reconciler may pick up unrelated test payments, but it should NOT have
    # touched the wire payment (verified via the captured T-API request URL).
    if captured["requests"]:
        for req in captured["requests"]:
            assert "/v1/openapi/invoice" not in req["url"]

    await db_session.refresh(payment)
    # Still PENDING — was excluded from the card reconciliation pass.
    assert payment.status == PaymentStatusEnum.PENDING


async def test_wire_renewal_returns_not_found_for_missing_subscription(db_session):
    result = await process_wire_renewal(uuid4())
    assert result == {"status": "not_found"}


async def test_wire_renewal_suspends_after_retries_exhausted(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    create_phone_number,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"message": "validation error"}, status=422)

    sub, _ = await _seed_wire_subscription(
        db_session, test_billing_plan, create_subscription, create_legal_entity_profile, period_end_in_past=True
    )
    # Already at the last allowed retry — this failure exhausts the schedule.
    sub.dunning_attempts = len(RETRY_DELAYS_DAYS)
    await db_session.commit()

    phone = await create_phone_number(
        phone_number="+74950000801",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="exolve-wire-cancel",
    )
    await db_session.commit()

    result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "suspended"
    assert result["reason"] == "unpaid_invoices"

    await db_session.refresh(sub)
    assert sub.status == SubscriptionStatusEnum.PAST_DUE
    assert sub.cancelled_at is None
    assert sub.access_suspended_at is not None
    assert sub.next_retry_at is not None
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.SUSPENDED
    assert phone.suspended_until == termination_at(sub)


async def test_wire_renewal_skips_when_invoice_already_in_flight(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    create_payment,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    captured = patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "should-not-be-called"})

    sub, _ = await _seed_wire_subscription(
        db_session,
        test_billing_plan,
        create_subscription,
        create_legal_entity_profile,
        period_end_in_past=True,
    )
    # An in-flight wire invoice for this workspace, not yet finalised (no invoice_number,
    # no provider_transaction_id) — create_invoice_for_subscription's debounce returns it.
    await create_payment(
        amount=test_billing_plan.monthly_price,
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_data={"channel": PaymentChannelEnum.INVOICE},
    )
    await db_session.commit()

    result = await process_wire_renewal(sub.id)

    assert result["status"] == "skipped"
    assert result["reason"] == "already_processed"
    assert captured["requests"] == []


async def test_wire_renewal_email_quotes_the_full_invoice_not_a_phantom_credit_discount(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "tbk_quote_uuid"})

    sub, _ = await _seed_wire_subscription(
        db_session,
        test_billing_plan,
        create_subscription,
        create_legal_entity_profile,
        period_end_in_past=True,
    )
    sub.credit_balance = test_billing_plan.monthly_price // 3  # partial: not enough to renew via credit
    await db_session.commit()

    with patch("src.taskiq.tasks.notification.dispatch_notification_task.kiq", new_callable=AsyncMock) as notify:
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "wire_invoice_issued"
    body = notify.await_args.kwargs["body_text"]
    assert format_amount(test_billing_plan.monthly_price, test_billing_plan.currency) in body
    discounted = test_billing_plan.monthly_price - sub.credit_balance
    assert format_amount(discounted, test_billing_plan.currency) not in body


async def test_the_pending_pileup_cap_never_blocks_a_system_renewal_invoice(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    create_payment,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "tbk_renewal_despite_pileup"})

    sub, _ = await _seed_wire_subscription(
        db_session,
        test_billing_plan,
        create_subscription,
        create_legal_entity_profile,
        period_end_in_past=True,
    )
    for i in range(MAX_PENDING_WIRE_PAYMENTS):
        await create_payment(
            amount=100_000 + i,
            status=PaymentStatusEnum.PENDING,
            payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
            plan_id=None,
            provider_transaction_id=f"qr-pileup-{i}",
            provider_data={"channel": PaymentChannelEnum.SBP_B2B, "deeplink": f"https://qr.nspk.ru/{i}"},
        )
    await db_session.commit()

    with pytest.raises(TooManyPendingWirePayments):
        await PaymentService(db_session).create_sbp_payment_for_topup(test_user.workspace_id, 200_000)

    result = await process_wire_renewal(sub.id)
    assert result["status"] == "wire_invoice_issued"


async def test_a_wire_customer_who_never_pays_is_eventually_cancelled(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    subscription = await create_subscription(
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        current_period_end=utcnow() - timedelta(days=1),
    )
    await db_session.commit()
    price = test_billing_plan.monthly_price
    plan_id = test_billing_plan.id
    sub_id = subscription.id

    for attempt in range(len(RETRY_DELAYS_DAYS)):
        subscription = (await db_session.execute(select(Subscription).where(Subscription.id == sub_id))).scalar_one()
        note_unpaid_invoice(subscription, timedelta(days=WIRE_RENEWAL_GRACE_DAYS))
        await db_session.commit()
        payment = await create_payment(
            amount=price,
            plan_id=plan_id,
            subscription_id=sub_id,
            payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
            billing_interval=BillingIntervalEnum.MONTHLY,
            provider_transaction_id=f"inv-unpaid-{attempt}",
        )
        await db_session.commit()
        await mark_payment_failed(payment.id, reason="grace_exceeded")
        db_session.expire_all()

    suspended = (await db_session.execute(select(Subscription).where(Subscription.id == sub_id))).scalar_one()
    await db_session.refresh(suspended)
    assert suspended.status == SubscriptionStatusEnum.PAST_DUE
    assert suspended.dunning_attempts == len(RETRY_DELAYS_DAYS)
    assert suspended.access_suspended_at is not None

    with time_machine.travel(termination_at(suspended) + timedelta(days=1), tick=False):
        result = await process_subscription_renewal(str(sub_id))
    db_session.expire_all()
    final = (await db_session.execute(select(Subscription).where(Subscription.id == sub_id))).scalar_one()
    await db_session.refresh(final)

    assert result == {"status": "cancelled", "reason": "unpaid_after_suspension"}
    assert final.status == SubscriptionStatusEnum.CANCELLED


async def test_failing_an_issued_wire_invoice_does_not_count_the_same_attempt_twice(
    db_session,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    subscription = await create_subscription(
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        current_period_end=utcnow() - timedelta(days=1),
    )
    note_unpaid_invoice(subscription, timedelta(days=WIRE_RENEWAL_GRACE_DAYS))
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        subscription_id=subscription.id,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id="inv-counted-once",
    )
    await db_session.commit()
    subscription_id = subscription.id

    await mark_payment_failed(payment.id, reason="grace_exceeded")

    db_session.expire_all()
    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == subscription_id))).scalar_one()
    assert refreshed.dunning_attempts == 1
    assert refreshed.status != SubscriptionStatusEnum.CANCELLED
    assert refreshed.next_retry_at is not None


async def test_a_wire_payment_that_never_reached_the_bank_is_failed_out(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    await create_subscription(payment_provider=PaymentProviderEnum.TBANK_BUSINESS)
    stranded = await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id=None,
        created_at=utcnow() - timedelta(days=22),
    )
    await db_session.commit()
    payment_id = stranded.id

    await PaymentReconciler().reconcile_wire_invoices()

    db_session.expire_all()
    settled = (await db_session.execute(select(Payment).where(Payment.id == payment_id))).scalar_one()

    assert settled.status == PaymentStatusEnum.FAILED
    assert (settled.provider_data or {}).get("reconcile_reason") == "never_reached_the_bank"


async def test_an_sbp_payment_past_grace_is_escalated_not_failed(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
    caplog,
):
    await create_subscription(payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS)
    unverifiable = await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id="qr-lost-webhook",
        provider_data={"channel": PaymentChannelEnum.SBP_B2B, "qr_id": "qr-lost-webhook"},
        created_at=utcnow() - timedelta(days=22),
    )
    await db_session.commit()
    payment_id = unverifiable.id

    with caplog.at_level("ERROR"):
        stats = await PaymentReconciler().reconcile_wire_invoices()

    db_session.expire_all()
    still = (await db_session.execute(select(Payment).where(Payment.id == payment_id))).scalar_one()

    assert stats["unverifiable"] == 1
    assert stats["expired_to_failed"] == 0
    assert still.status == PaymentStatusEnum.PENDING
    assert any("cannot be polled" in record.message for record in caplog.records)


async def test_a_wire_customer_keeps_service_for_the_whole_invoice_term(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
):
    subscription = await create_subscription(
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        credit_balance=0,
        current_period_end=utcnow() - timedelta(days=3),
        next_retry_at=utcnow() + timedelta(days=11),
        entitlement_hold_until=utcnow() + timedelta(days=11),
        entitlement_hold_reason=EntitlementHoldReasonEnum.INVOICE_TERM,
    )
    await db_session.commit()

    served = (
        (
            await db_session.execute(
                select(Subscription).options(joinedload(Subscription.plan)).where(Subscription.id == subscription.id)
            )
        )
        .unique()
        .scalar_one()
    )
    entitlement = await resolve_entitlement(served)

    assert entitlement.admits is True


async def test_each_unpaid_invoice_advances_the_ladder_instead_of_resetting_it(
    db_session,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(
        PaymentProviderEnum.TBANK_BUSINESS,
        {"invoiceId": "tbk_ladder_uuid", "pdfUrl": "https://x/l.pdf"},
    )

    sub, _ = await _seed_wire_subscription(
        db_session,
        test_billing_plan,
        create_subscription,
        create_legal_entity_profile,
        period_end_in_past=True,
    )
    sub_id = sub.id

    with time_machine.travel(utcnow(), tick=False) as clock:
        for attempt in range(1, len(RETRY_DELAYS_DAYS) + 1):
            patch_wire_provider(
                PaymentProviderEnum.TBANK_BUSINESS,
                {"invoiceId": f"tbk_ladder_{attempt}", "pdfUrl": "https://x/l.pdf"},
            )
            result = await process_wire_renewal(sub_id)
            await db_session.refresh(sub)
            assert result["status"] == "wire_invoice_issued"
            assert sub.dunning_attempts == attempt
            payment = await db_session.get(Payment, UUID(result["payment_id"]))
            clock.move_to(payment.created_at + timedelta(days=21, seconds=1))
            await mark_payment_failed(payment.id, "invoice_unpaid_after_grace")
            await db_session.refresh(sub)
            assert sub.dunning_attempts == attempt
            if attempt < len(RETRY_DELAYS_DAYS):
                assert sub.next_retry_at is not None
                clock.move_to(sub.next_retry_at + timedelta(seconds=1))

    assert sub.status == SubscriptionStatusEnum.PAST_DUE
    assert sub.access_suspended_at is not None


@pytest.mark.parametrize("incomplete", [False, True])
async def test_missing_invoice_details_have_bounded_recovery_without_orphan_payments(
    db_session,
    create_subscription,
    create_legal_entity_profile,
    incomplete,
):
    with time_machine.travel("2027-07-20T12:00:00Z", tick=False) as clock:
        sub = await create_subscription(
            payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
            current_period_end=utcnow() - timedelta(days=3),
        )
        if incomplete:
            await create_legal_entity_profile(contact_email="")
        await db_session.commit()
        for attempt in range(1, len(RETRY_DELAYS_DAYS) + 1):
            with patch(
                "src.taskiq.tasks.notification.dispatch_notification_task.kiq", new_callable=AsyncMock
            ) as notify:
                result = await process_wire_renewal(sub.id)
            assert result["status"] == "past_due"
            await db_session.refresh(sub)
            assert sub.dunning_attempts == attempt
            assert sub.retry_count == 0
            assert sub.next_retry_at is not None
            assert "СБП" in notify.await_args.kwargs["body_text"]
            assert (await resolve_entitlement(sub)).admits
            assert (await process_wire_renewal(sub.id))["reason"] == "retry_not_due"
            clock.move_to(sub.next_retry_at + timedelta(seconds=1))
        assert (await process_wire_renewal(sub.id))["status"] == "suspended"
        assert (
            await db_session.execute(select(Payment.id).where(Payment.workspace_id == sub.workspace_id))
        ).scalars().all() == []


async def test_missing_profile_notice_offers_wallet_recovery_while_subscription_is_active(
    db_session,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    with time_machine.travel("2027-07-20T12:00:00Z", tick=False) as clock:
        sub = await create_subscription(
            payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
            current_period_end=utcnow() + timedelta(hours=1),
        )
        await db_session.commit()
        with patch("src.taskiq.tasks.notification.dispatch_notification_task.kiq", new_callable=AsyncMock) as notify:
            assert (await process_wire_renewal(sub.id))["reason"] == "no_legal_profile"
        await db_session.refresh(sub)
        assert sub.status == SubscriptionStatusEnum.ACTIVE
        assert "пополните баланс картой или через СБП" in notify.await_args.kwargs["body_text"]
        payment = await create_payment(amount=test_billing_plan.monthly_price)
        await db_session.commit()
        await PaymentService(db_session).process_payment_webhook(
            WebhookEvent(
                WebhookEventType.PAYMENT_SUCCEEDED,
                "wallet-funds-renewal",
                payment.amount,
                payment.currency.value,
                {"payment_id": str(payment.id)},
            ),
            PaymentProviderEnum.CLOUDPAYMENTS,
            skip_cross_check=True,
        )
        await db_session.refresh(sub)
        clock.move_to(sub.next_retry_at + timedelta(seconds=1))
        with patch("src.services.payment_purchase.create_wire_provider") as bank:
            assert (await process_wire_renewal(sub.id))["status"] == "wire_renewed_via_credit"
        bank.assert_not_called()
        await db_session.refresh(sub)
        assert sub.credit_balance == 0
        assert sub.status == SubscriptionStatusEnum.ACTIVE
        assert sub.funding_payment_id is None


@pytest.mark.parametrize("partial", [False, True])
async def test_operator_bank_receipt_uses_existing_intent_and_cannot_double_fund_it(
    db_session,
    test_billing_plan,
    create_subscription,
    create_payment,
    partial,
):
    sub = await create_subscription(
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        current_period_end=utcnow() - timedelta(days=3),
    )
    original_end = sub.current_period_end
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        plan_id=test_billing_plan.id,
        subscription_id=sub.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        service_period_start=original_end,
        service_period_end=original_end + timedelta(days=31),
    )
    await db_session.commit()
    amount = payment.amount // 2 if partial else payment.amount
    args = Namespace(
        payment_id=payment.id, receipt_id="operator-bank-proof", amount_kopecks=amount, currency="RUB", dry_run=False
    )
    assert await record_wire_receipt(args) == 0
    assert await record_wire_receipt(args) == 0
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    assert payment.received_amount == amount
    receipts = list(
        (await db_session.execute(select(PaymentReceipt).where(PaymentReceipt.payment_id == payment.id))).scalars()
    )
    assert len(receipts) == 1
    assert receipts[0].provider_receipt_id == args.receipt_id
    invoices = list((await db_session.execute(select(Invoice).where(Invoice.payment_id == payment.id))).scalars())
    if partial:
        assert sub.credit_balance == amount
        assert sub.current_period_end == original_end
        assert invoices == []
    else:
        assert sub.current_period_end > original_end
        assert sub.funding_payment_id == payment.id
        assert len(invoices) == 1


async def test_operator_receipt_dry_run_has_no_financial_writes(db_session, create_payment):
    payment = await create_payment(payment_provider=PaymentProviderEnum.TBANK_BUSINESS)
    await db_session.commit()
    args = Namespace(
        payment_id=payment.id, receipt_id="dry-run-bank-proof", amount_kopecks=50_000, currency="RUB", dry_run=True
    )
    assert await record_wire_receipt(args) == 0
    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.PENDING
    assert payment.received_amount is None
    assert (
        await db_session.execute(select(PaymentReceipt.id).where(PaymentReceipt.payment_id == payment.id))
    ).scalars().all() == []


async def test_operator_receipt_for_deleted_workspace_is_recorded_for_review(db_session, test_user, create_payment):
    payment = await create_payment(payment_provider=PaymentProviderEnum.TBANK_BUSINESS)
    await db_session.commit()
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    args = Namespace(
        payment_id=payment.id,
        receipt_id="archived-bank-proof",
        amount_kopecks=payment.amount,
        currency="RUB",
        dry_run=False,
    )
    assert await record_wire_receipt(args) == 3
    await db_session.refresh(payment)
    assert payment.received_amount == payment.amount
    assert payment.reconciliation_required
    assert payment.wallet_credit_minor == 0


@pytest.mark.parametrize("matching", [False, True])
async def test_retired_plan_terms_are_only_available_for_the_existing_renewal(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    patch_wire_provider,
    tbank_config,
    matching,
):
    tbank_config()
    captured = patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "retired-renewal"})
    retired = await create_billing_plan(slug="pinned-retired", is_active=False)
    sub = await create_subscription(
        plan=retired if matching else None,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        current_period_end=utcnow() - timedelta(days=3),
    )
    await create_legal_entity_profile()
    await db_session.commit()
    service = PaymentService(db_session)
    args = {
        "workspace_id": test_user.workspace_id,
        "plan_id": retired.id,
        "billing_interval": BillingIntervalEnum.MONTHLY,
        "is_renewal": True,
        "subscription_id": sub.id,
    }
    if matching:
        payment = await service.create_invoice_for_subscription(**args)
        assert payment.amount == retired.monthly_price
        assert payment.currency == retired.currency
        assert payment.service_period_start == sub.current_period_end
        assert payment.service_period_end > payment.service_period_start
        assert len(captured["requests"]) == 1
    else:
        with pytest.raises(BillingPlanUnavailable):
            await service.create_invoice_for_subscription(**args)
        assert captured["requests"] == []
    with pytest.raises(BillingPlanUnavailable):
        await service.create_invoice_for_subscription(**{**args, "is_renewal": False, "subscription_id": None})


async def test_a_dead_tbank_sbp_payment_expires_because_tbank_can_poll_that_channel(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"error": "internal"}, status=500)

    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        provider_transaction_id="qrc-tbank-dead",
        provider_data={"channel": "sbp_b2b", "qr_id": "qrc-tbank-dead"},
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    payment.created_at = utcnow() - timedelta(days=35)
    await db_session.commit()

    stats = await PaymentReconciler().reconcile_wire_invoices()

    assert stats["expired_to_failed"] == 1
    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.FAILED


async def test_an_unpollable_tochka_sbp_payment_is_left_for_the_bank_statement_not_failed(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
    patch_wire_provider,
    tochka_config,
):
    tochka_config()
    patch_wire_provider(PaymentProviderEnum.TOCHKA_BUSINESS, {"Data": {}})

    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="qrc-tochka-quiet",
        provider_data={"channel": "sbp_b2b", "qr_id": "qrc-tochka-quiet"},
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    payment.created_at = utcnow() - timedelta(days=35)
    await db_session.commit()

    stats = await PaymentReconciler().reconcile_wire_invoices()

    assert stats["unverifiable"] == 1
    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.PENDING


async def _prepare_committed_wire_renewal(world):
    async with async_session_maker() as session:
        subscription = await lock_workspace_subscription(session, world.workspace_id)
        subscription.payment_provider = PaymentProviderEnum.TBANK_BUSINESS
        subscription.current_period_start = utcnow() - timedelta(days=29)
        subscription.current_period_end = utcnow() + timedelta(hours=6)
        original_end = subscription.current_period_end
        await apply_balance_delta(
            session,
            subscription,
            -subscription.credit_balance,
            BalanceReasonEnum.CALL_CHARGE,
            {"test": "prior usage"},
        )
        replacement = BillingPlan(
            name="Replacement",
            slug=f"phase-gap-{uuid4().hex}",
            tier="race",
            monthly_price=subscription.plan.monthly_price,
            yearly_price=subscription.plan.yearly_price,
            currency=subscription.plan.currency,
            included_minutes=2_000,
            price_per_extra_minute=900,
            is_active=True,
        )
        session.add_all(
            [
                replacement,
                LegalEntityProfile(
                    workspace_id=world.workspace_id,
                    legal_form=LegalFormEnum.RU_LLC,
                    entity_name="ООО Проверка продления",
                    tax_id="7712345678",
                    tax_id_kind=TaxIdKindEnum.INN_RU_ORG,
                    kpp="770101001",
                    legal_address="г. Москва, ул. Тестовая, д. 1",
                    contact_email="billing@example.com",
                    status=LegalEntityProfileStatusEnum.PAID,
                ),
            ]
        )
        await session.commit()
        return replacement.id, original_end


@pytest.mark.parametrize("change", ["renewed", "cancelled", "tariff_changed", "unchanged"])
async def test_wire_invoice_rechecks_admission_after_phase_gap(
    committed_billing_world,
    monkeypatch,
    tbank_config,
    patch_wire_provider,
    change,
):
    world = committed_billing_world
    tbank_config()
    captured = patch_wire_provider(
        PaymentProviderEnum.TBANK_BUSINESS,
        {
            "invoiceId": f"phase-gap-{uuid4().hex}",
            "pdfUrl": "https://x/renewal.pdf",
        },
    )
    with time_machine.travel(utcnow(), tick=False):
        replacement_id, original_end = await _prepare_committed_wire_renewal(world)

        phase_ready = asyncio.Event()
        phase_resume = asyncio.Event()
        real_context = subscription_renewal.db_context
        contexts_opened = 0

        @asynccontextmanager
        async def pause_second_phase():
            nonlocal contexts_opened
            contexts_opened += 1
            if contexts_opened == 2:
                phase_ready.set()
                await phase_resume.wait()
            async with real_context() as session:
                yield session

        monkeypatch.setattr(subscription_renewal, "db_context", pause_second_phase)
        task = asyncio.create_task(process_wire_renewal(world.subscription_id))
        try:
            await asyncio.wait_for(phase_ready.wait(), 5)
            assert captured["requests"] == []
            async with async_session_maker() as other:
                subscription = await lock_workspace_subscription(other, world.workspace_id)
                assert subscription.current_period_end == original_end
                assert list(await other.scalars(select(Payment.id))) == []
                if change == "renewed":
                    price = subscription.plan.monthly_price
                    await apply_balance_delta(
                        other,
                        subscription,
                        price,
                        BalanceReasonEnum.TOPUP,
                        {"test": "paid credit"},
                    )
                    await settle_renewal_from_credit(other, subscription, subscription.plan, price)
                elif change == "cancelled":
                    await PaymentService(other).cancel_subscription(world.workspace_id)
                elif change == "tariff_changed":
                    await PaymentService(other).change_plan(
                        world.workspace_id, replacement_id, BillingIntervalEnum.MONTHLY
                    )
                await other.commit()
                state_before = (
                    await other.execute(select(Subscription.__table__).where(Subscription.id == world.subscription_id))
                ).one()
                ledger_before = set(await other.scalars(select(BalanceEntry.id)))
                invoices_before = set(await other.scalars(select(Invoice.id)))
            phase_resume.set()
            result = await asyncio.wait_for(task, 10)
        finally:
            phase_resume.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        async with async_session_maker() as session:
            payments = list(await session.scalars(select(Payment)))
            subscription = await session.get(Subscription, world.subscription_id)
            assert set(await session.scalars(select(BalanceEntry.id))) == ledger_before
            assert set(await session.scalars(select(Invoice.id))) == invoices_before
            if change == "unchanged":
                assert result["status"] == "wire_invoice_issued"
                assert len(payments) == 1
                assert len(captured["requests"]) == 1
                assert payments[0].service_period_start == original_end
                assert payments[0].plan_id == world.plan_id
                assert subscription.dunning_attempts == 1
                assert subscription.retry_count == 0
                assert subscription.next_retry_at == utcnow() + timedelta(days=WIRE_RENEWAL_GRACE_DAYS)
                assert subscription.current_period_end == original_end
            else:
                assert result["status"] == "skipped"
                assert payments == []
                assert captured["requests"] == []
                state_after = (
                    await session.execute(
                        select(Subscription.__table__).where(Subscription.id == world.subscription_id)
                    )
                ).one()
                assert state_after == state_before


async def test_pending_wire_invoice_blocks_tariff_change_during_provider_io(
    committed_billing_world,
    monkeypatch,
    tbank_config,
    patch_wire_provider,
):
    world = committed_billing_world
    tbank_config()
    invoice_id = f"in-flight-{uuid4().hex}"
    captured = patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": invoice_id})
    with time_machine.travel(utcnow(), tick=False):
        replacement_id, original_end = await _prepare_committed_wire_renewal(world)
        bank_ready = asyncio.Event()
        bank_return = asyncio.Event()
        real_post = TBankBusinessProvider._post

        async def pause_provider_return(provider, path, payload):
            response = await real_post(provider, path, payload)
            bank_ready.set()
            await bank_return.wait()
            return response

        monkeypatch.setattr(TBankBusinessProvider, "_post", pause_provider_return)
        task = asyncio.create_task(process_wire_renewal(world.subscription_id))
        try:
            await asyncio.wait_for(bank_ready.wait(), 5)
            assert len(captured["requests"]) == 1
            async with async_session_maker() as other:
                subscription = await lock_workspace_subscription(other, world.workspace_id)
                payment = (await other.scalars(select(Payment))).one()
                payment_id = payment.id
                assert payment.status == PaymentStatusEnum.PENDING
                assert payment.provider_transaction_id is None
                assert payment.subscription_id == world.subscription_id
                assert subscription.dunning_attempts == subscription.retry_count == 0
                state_before = (
                    await other.execute(select(Subscription.__table__).where(Subscription.id == world.subscription_id))
                ).one()
                with pytest.raises(RenewalPaymentPending):
                    await PaymentService(other).change_plan(
                        world.workspace_id,
                        replacement_id,
                        BillingIntervalEnum.MONTHLY,
                    )
                state_after = (
                    await other.execute(select(Subscription.__table__).where(Subscription.id == world.subscription_id))
                ).one()
                assert state_after == state_before
                ledger_before = set(await other.scalars(select(BalanceEntry.id)))
                await other.rollback()
            bank_return.set()
            result = await asyncio.wait_for(task, 10)
        finally:
            bank_return.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        assert result["status"] == "wire_invoice_issued"
        assert len(captured["requests"]) == 1
        async with async_session_maker() as session:
            payment = (await session.scalars(select(Payment))).one()
            subscription = await session.get(Subscription, world.subscription_id)
            assert payment.id == payment_id
            assert payment.status == PaymentStatusEnum.PENDING
            assert payment.provider_transaction_id == invoice_id
            assert payment.service_period_start == original_end
            assert subscription.current_period_end == original_end
            assert subscription.plan_id == payment.plan_id == world.plan_id
            assert subscription.billing_interval == payment.billing_interval == BillingIntervalEnum.MONTHLY
            assert subscription.dunning_attempts == 1
            assert subscription.retry_count == 0
            assert subscription.next_retry_at == utcnow() + timedelta(days=WIRE_RENEWAL_GRACE_DAYS)
            assert set(await session.scalars(select(BalanceEntry.id))) == ledger_before
            assert list(await session.scalars(select(Invoice.id))) == []


async def test_a_wallet_topped_up_on_the_last_reminder_renews_instead_of_cancelling(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    tbank_config,
):
    tbank_config()
    subscription = await create_subscription(
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        status=SubscriptionStatusEnum.PAST_DUE,
        credit_balance=test_billing_plan.monthly_price,
        dunning_attempts=len(RETRY_DELAYS_DAYS),
        current_period_end=utcnow() - timedelta(days=1),
    )
    await create_legal_entity_profile(entity_name="ООО Последний шанс", contact_email="bills@last.ru")
    await db_session.commit()

    with patch("src.taskiq.tasks.notification.dispatch_notification_task.kiq", new_callable=AsyncMock):
        result = await process_wire_renewal(subscription.id)

    assert result["status"] == "wire_renewed_via_credit"
    await db_session.refresh(subscription)
    assert subscription.status == SubscriptionStatusEnum.ACTIVE
    assert subscription.credit_balance == 0
    assert subscription.current_period_end > utcnow()
