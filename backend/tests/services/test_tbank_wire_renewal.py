from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from src.enums.billing import (
    BillingIntervalEnum,
    LegalEntityProfileStatusEnum,
    PaymentChannelEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.models.billing import Invoice, LegalEntityProfile, Payment, Subscription
from src.services.billing import resolve_entitlement
from src.services.payment import PaymentService
from src.services.payment_errors import TooManyPendingWirePayments
from src.services.payment_purchase import MAX_PENDING_WIRE_PAYMENTS
from src.services.payment_reconciler import PaymentReconciler, mark_payment_failed
from src.services.subscription_renewal import (
    RETRY_DELAYS_DAYS,
    WIRE_RENEWAL_GRACE_DAYS,
    process_subscription_renewal,
    process_wire_renewal,
)
from src.services.subscription_state import note_unpaid_invoice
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


async def test_wire_renewal_auto_cancels_after_retries_exhausted(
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

    assert result["status"] == "cancelled"
    assert result["reason"] == "unpaid_invoices"

    await db_session.refresh(sub)
    assert sub.status == SubscriptionStatusEnum.CANCELLED
    assert sub.cancelled_at is not None
    assert sub.next_retry_at is None
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.POOLED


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
    assert result["reason"] == "concurrent_invoice_in_flight"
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

    final = (await db_session.execute(select(Subscription).where(Subscription.id == sub_id))).scalar_one()
    await db_session.refresh(final)

    assert final.status == SubscriptionStatusEnum.CANCELLED
    assert final.dunning_attempts == len(RETRY_DELAYS_DAYS)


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

    seen = []
    for attempt in range(len(RETRY_DELAYS_DAYS) + 1):
        result = await process_wire_renewal(sub_id)
        await db_session.refresh(sub)
        seen.append((result["status"], sub.dunning_attempts))
        for payment in (await db_session.execute(select(Payment).where(Payment.subscription_id == sub_id))).scalars():
            payment.created_at = utcnow() - timedelta(hours=2)
            if payment.provider_transaction_id == "tbk_ladder_uuid":
                payment.provider_transaction_id = f"tbk_ladder_settled_{attempt}"
        await db_session.commit()

    assert [status for status, _ in seen[:-1]] == ["wire_invoice_issued"] * len(RETRY_DELAYS_DAYS)
    assert [attempts for _, attempts in seen[:-1]] == list(range(1, len(RETRY_DELAYS_DAYS) + 1))
    assert seen[-1] == ("cancelled", len(RETRY_DELAYS_DAYS))
    assert sub.status == SubscriptionStatusEnum.CANCELLED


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
