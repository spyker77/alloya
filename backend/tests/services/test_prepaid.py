from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import joinedload

from src.enums.billing import (
    BillingIntervalEnum,
    LegalEntityProfileStatusEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.infrastructure.payments.base import CardProvider, CheckoutResult, WebhookEvent, WebhookEventType
from src.models.balance_entry import BalanceEntry
from src.models.billing import Payment, Subscription
from src.services.billing import (
    CallUsage,
    can_workspace_make_calls,
    price_running_total,
    renewal_credit_applied,
    renewal_price,
)
from src.services.payment import PaymentService
from src.services.payment_errors import (
    CardPaymentUnsupported,
    CardTopupUnsupported,
    LegalEntityProfileRequired,
    TooManyPendingWirePayments,
    TopupAmountTooLow,
    TopupSubscriptionRequired,
    TrialTopupUnavailable,
)
from src.utils.time_utils import utcnow


async def test_create_card_topup_opens_checkout(db_session, test_user, create_subscription):
    await create_subscription()
    service = PaymentService(db_session)
    mock_result = CheckoutResult(
        success=True,
        checkout_token="tok_topup",
        redirect_url="https://pay/tok",
        provider_payment_id="prov_topup_1",
    )
    mock_provider = AsyncMock(spec=CardProvider)
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    with patch("src.services.payment_purchase.create_card_provider", return_value=mock_provider):
        resp = await service.create_topup(
            workspace_id=test_user.workspace_id,
            amount=500_000,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="me@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
        )

    assert resp.checkout_token == "tok_topup"
    # Pending topup payment row exists with plan_id=NULL.
    result = await db_session.execute(
        select(Payment).where(
            Payment.workspace_id == test_user.workspace_id,
            Payment.status == PaymentStatusEnum.PENDING,
        )
    )
    payment = result.scalar_one()
    assert payment.plan_id is None
    assert payment.amount == 500_000


async def test_topup_below_minimum_rejected(db_session, test_user):
    service = PaymentService(db_session)
    with pytest.raises(TopupAmountTooLow):
        await service.create_topup(
            workspace_id=test_user.workspace_id,
            amount=5_000,  # 50 ₽ — below 100 ₽ minimum
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="me@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
        )


async def test_topup_webhook_credits_balance(db_session, test_user, create_subscription, create_payment):
    sub = await create_subscription()
    assert sub.credit_balance == 0
    service = PaymentService(db_session)

    # Simulate an already-created PENDING topup payment.
    payment = await create_payment(
        amount=500_000,
        provider_transaction_id="tx-topup-1",
        description="Balance topup",
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="tx-topup-1",
        amount=500_000,
        currency="RUB",
    )
    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    await db_session.refresh(payment)
    await db_session.refresh(sub)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert sub.credit_balance == 500_000


async def test_topup_is_refused_on_a_trial(db_session, test_user, create_subscription, create_billing_plan):
    plan = await create_billing_plan(slug=f"trial-{uuid4().hex[:8]}", included_minutes=10)
    await create_subscription(plan=plan, status=SubscriptionStatusEnum.TRIALING)
    service = PaymentService(db_session)

    with pytest.raises(TrialTopupUnavailable):
        await service.create_topup(
            workspace_id=test_user.workspace_id,
            amount=500_000,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="me@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
        )


async def test_wire_topup_requires_legal_entity_profile(db_session, test_user, create_subscription, tochka_config):
    tochka_config()
    await create_subscription()
    service = PaymentService(db_session)
    with pytest.raises(LegalEntityProfileRequired):
        await service.create_invoice_for_topup(test_user.workspace_id, 500_000)


async def test_invoice_topup_issues_a_real_invoice(
    db_session,
    test_user,
    create_legal_entity_profile,
    create_subscription,
    tochka_config,
    patch_wire_provider,
):
    tochka_config()
    captured = patch_wire_provider(
        PaymentProviderEnum.TOCHKA_BUSINESS,
        {"Data": {"documentId": "doc-topup-1"}, "Links": {}, "Meta": {}},
    )
    await create_legal_entity_profile(status=LegalEntityProfileStatusEnum.INVOICED)
    await create_subscription()
    await db_session.commit()

    service = PaymentService(db_session)
    payment = await service.create_invoice_for_topup(test_user.workspace_id, 5_000_000)

    assert payment.payment_provider == PaymentProviderEnum.TOCHKA_BUSINESS
    assert payment.status == PaymentStatusEnum.PENDING
    assert payment.plan_id is None
    assert payment.amount == 5_000_000
    assert payment.provider_data["invoice_number"]
    assert "/invoice/v1.0/bills" in captured["requests"][0]["url"]


async def test_sbp_topup_returns_qr_deeplink(
    db_session,
    test_user,
    create_subscription,
    tochka_config,
    patch_wire_provider,
):
    tochka_config()
    patch_wire_provider(
        PaymentProviderEnum.TOCHKA_BUSINESS,
        {"Data": {"qrcId": "AS-topup-qr", "payload": "https://qr.nspk.ru/topup"}, "Links": {}, "Meta": {}},
    )
    await create_subscription()
    await db_session.commit()

    service = PaymentService(db_session)
    payment, deeplink = await service.create_sbp_payment_for_topup(test_user.workspace_id, 500_000)

    assert payment.plan_id is None
    assert payment.provider_transaction_id == "AS-topup-qr"
    assert payment.provider_data["channel"] == "sbp_b2b"
    assert deeplink == "https://qr.nspk.ru/topup"


async def test_wire_topup_is_blocked_during_trial(db_session, test_user, create_subscription, tochka_config):
    tochka_config()
    await create_subscription(status=SubscriptionStatusEnum.TRIALING)
    service = PaymentService(db_session)
    with pytest.raises(TrialTopupUnavailable):
        await service.create_sbp_payment_for_topup(test_user.workspace_id, 500_000)


async def test_a_pending_topup_invoice_never_answers_a_subscription_request(
    db_session,
    test_user,
    test_billing_plan,
    create_legal_entity_profile,
    create_subscription,
    tochka_config,
    patch_wire_provider,
):
    tochka_config()
    patch_wire_provider(
        PaymentProviderEnum.TOCHKA_BUSINESS,
        {"Data": {"documentId": "doc-scope"}, "Links": {}, "Meta": {}},
    )
    await create_legal_entity_profile(status=LegalEntityProfileStatusEnum.INVOICED)
    await create_subscription(status=SubscriptionStatusEnum.PAST_DUE, current_period_end=utcnow() - timedelta(days=3))
    await db_session.commit()

    service = PaymentService(db_session)
    topup = await service.create_invoice_for_topup(test_user.workspace_id, 500_000)
    subscription_invoice = await service.create_invoice_for_subscription(
        workspace_id=test_user.workspace_id,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        is_renewal=False,
        subscription_id=None,
    )

    assert subscription_invoice.id != topup.id
    assert subscription_invoice.plan_id == test_billing_plan.id


async def test_wire_topup_webhook_credits_the_wallet(
    db_session,
    test_user,
    create_legal_entity_profile,
    create_subscription,
    tochka_config,
    patch_wire_provider,
):
    tochka_config()
    patch_wire_provider(
        PaymentProviderEnum.TOCHKA_BUSINESS,
        {"Data": {"documentId": "doc-credit"}, "Links": {}, "Meta": {}},
    )
    await create_legal_entity_profile(status=LegalEntityProfileStatusEnum.INVOICED)
    await create_subscription()
    await db_session.commit()

    service = PaymentService(db_session)
    payment = await service.create_invoice_for_topup(test_user.workspace_id, 500_000)

    event = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id=payment.provider_transaction_id,
        amount=500_000,
        currency="RUB",
    )
    await service.process_payment_webhook(event, PaymentProviderEnum.TOCHKA_BUSINESS, skip_cross_check=True)

    sub = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    ).scalar_one()
    await db_session.refresh(sub)
    assert sub.credit_balance == 500_000


async def test_card_topup_requires_a_subscription_row(db_session, test_user):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    service = PaymentService(db_session)
    with pytest.raises(TopupSubscriptionRequired):
        await service.create_topup(
            workspace_id=test_user.workspace_id,
            amount=500_000,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="me@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
        )


async def test_wire_topup_requires_a_subscription_row(db_session, test_user, tochka_config):
    tochka_config()
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    service = PaymentService(db_session)
    with pytest.raises(TopupSubscriptionRequired):
        await service.create_sbp_payment_for_topup(test_user.workspace_id, 500_000)


async def test_topup_webhook_without_subscription_mints_no_money(db_session, test_user, create_payment):
    payment = await create_payment(provider_transaction_id="txn-nosub-1")
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()

    service = PaymentService(db_session)
    event = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id="txn-nosub-1",
        amount=990_000,
        currency="RUB",
    )
    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    entries = await db_session.execute(select(BalanceEntry).where(BalanceEntry.workspace_id == test_user.workspace_id))
    assert entries.scalars().all() == []


async def test_renewal_preview_wire_partial_credit_stays_untouched(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
):
    await create_subscription(
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        credit_balance=test_billing_plan.monthly_price // 3,
    )
    sub = (
        await db_session.execute(
            select(Subscription)
            .options(joinedload(Subscription.plan))
            .where(Subscription.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()

    assert renewal_price(sub) == test_billing_plan.monthly_price
    assert renewal_credit_applied(sub) == 0


async def test_renewal_preview_full_credit_covers_everything(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
):
    await create_subscription(
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        credit_balance=test_billing_plan.monthly_price + 5_000,
    )
    sub = (
        await db_session.execute(
            select(Subscription)
            .options(joinedload(Subscription.plan))
            .where(Subscription.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()

    assert renewal_credit_applied(sub) == test_billing_plan.monthly_price


async def test_renewal_preview_card_partial_credit_splits(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
):
    await create_subscription(credit_balance=test_billing_plan.monthly_price // 3)
    sub = (
        await db_session.execute(
            select(Subscription)
            .options(joinedload(Subscription.plan))
            .where(Subscription.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()

    assert renewal_credit_applied(sub) == test_billing_plan.monthly_price // 3


async def test_admit_allows_when_bundle_has_space(db_session, test_user, create_subscription, create_call):
    await create_subscription()  # default plan: 1000 included min.
    await create_call(duration=1200)  # 20 min used, way under cap.
    allowed, _ = await can_workspace_make_calls(db_session, test_user.workspace_id)
    assert allowed is True


async def test_admit_blocks_when_bundle_exhausted_and_balance_zero(
    db_session,
    test_user,
    create_subscription,
    create_billing_plan,
):
    tight_plan = await create_billing_plan(
        slug=f"tight-{uuid4().hex[:8]}",
        included_minutes=10,
        price_per_extra_minute=1_000,
    )
    await create_subscription(plan=tight_plan, cycle_bundle_seconds_used=600)  # bundle spent, balance 0

    allowed, reason = await can_workspace_make_calls(db_session, test_user.workspace_id)
    assert allowed is False
    assert "пополните баланс" in reason.lower()


async def test_admit_allows_when_bundle_exhausted_but_balance_funded(
    db_session,
    test_user,
    create_subscription,
    create_billing_plan,
    create_call,
):
    tight_plan = await create_billing_plan(
        slug=f"tight-{uuid4().hex[:8]}",
        included_minutes=10,
        price_per_extra_minute=1_000,
    )
    await create_subscription(plan=tight_plan, credit_balance=100_000)
    await create_call(duration=600)
    allowed, _ = await can_workspace_make_calls(db_session, test_user.workspace_id)
    assert allowed is True


async def test_admit_blocks_at_spend_cap_even_with_balance(
    db_session, test_user, create_subscription, create_billing_plan
):
    plan = await create_billing_plan(
        slug=f"cap-{uuid4().hex[:8]}",
        included_minutes=10,
        price_per_extra_minute=1_000,
    )
    await create_subscription(plan=plan, credit_balance=1_000_000, spend_cap=5_000, cycle_debit_minor=5_000)

    allowed, reason = await can_workspace_make_calls(db_session, test_user.workspace_id)
    assert allowed is False
    assert "лимит расходов" in reason.lower()


async def test_exhausted_trial_is_blocked_even_holding_a_balance(
    db_session,
    test_user,
    create_subscription,
    create_billing_plan,
):
    plan = await create_billing_plan(slug=f"trial-{uuid4().hex[:8]}", included_minutes=10)
    await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.TRIALING,
        credit_balance=100_000,
        cycle_bundle_seconds_used=600,  # the 10 trial minutes are spent
    )

    allowed, reason = await can_workspace_make_calls(db_session, test_user.workspace_id)

    assert allowed is False
    assert "пробн" in reason.lower()


async def test_trialing_exhausted_without_balance_is_blocked(
    db_session,
    test_user,
    create_subscription,
    create_billing_plan,
):
    plan = await create_billing_plan(slug=f"trial-{uuid4().hex[:8]}", included_minutes=10)
    await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.TRIALING,
        credit_balance=0,
        cycle_bundle_seconds_used=600,
    )
    allowed, reason = await can_workspace_make_calls(db_session, test_user.workspace_id)
    assert allowed is False
    assert "пробн" in reason.lower()


async def test_lapsed_period_grants_no_bundle_and_prices_every_second(
    db_session,
    test_user,
    create_subscription,
    create_billing_plan,
    create_billable_call,
):
    plan = await create_billing_plan(
        slug=f"lapsed-{uuid4().hex[:8]}",
        included_minutes=1000,
        price_per_extra_minute=1200,
    )
    await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.PAST_DUE,
        credit_balance=100_000,
        current_period_end=utcnow() - timedelta(days=30),
    )

    allowed, _ = await can_workspace_make_calls(db_session, test_user.workspace_id)
    assert allowed is True, "their own prepaid balance is still their money"

    call = await create_billable_call(600)
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 600))
    assert cost == 12_000, "an unpaid period grants no bundle — every second is overage, so the balance drains"


async def test_lapsed_period_with_no_balance_is_blocked(
    db_session,
    test_user,
    create_subscription,
    create_billing_plan,
):
    plan = await create_billing_plan(slug=f"lapsed2-{uuid4().hex[:8]}", included_minutes=1000)
    await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.PAST_DUE,
        credit_balance=0,
        current_period_end=utcnow() - timedelta(days=30),
    )

    allowed, reason = await can_workspace_make_calls(db_session, test_user.workspace_id)

    assert allowed is False
    assert "не поступила" in reason.lower()


async def test_active_subscription_within_its_period_keeps_its_bundle(
    db_session,
    test_user,
    create_subscription,
    create_billing_plan,
    create_billable_call,
):
    # The guard against over-tightening: a paying customer mid-period must be admitted on the bundle they bought.
    plan = await create_billing_plan(slug=f"paid-{uuid4().hex[:8]}", included_minutes=1000, price_per_extra_minute=1200)
    await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.ACTIVE,
        credit_balance=0,
        current_period_end=utcnow() + timedelta(days=15),
    )

    allowed, _ = await can_workspace_make_calls(db_session, test_user.workspace_id)

    assert allowed is True
    call = await create_billable_call(600)
    assert await price_running_total(CallUsage(call.workspace_id, call.id, 600)) == 0, (
        "in-bundle minutes are not overage"
    )


@pytest.mark.parametrize("provider", [PaymentProviderEnum.TBANK_BUSINESS, PaymentProviderEnum.TOCHKA_BUSINESS])
async def test_a_wire_provider_cannot_open_a_card_topup(db_session, test_user, create_subscription, provider):
    await create_subscription()
    service = PaymentService(db_session)

    with pytest.raises(CardTopupUnsupported):
        await service.create_topup(
            workspace_id=test_user.workspace_id,
            amount=500_000,
            payment_provider=provider,
            customer_email="me@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
        )

    rows = await db_session.execute(select(Payment).where(Payment.workspace_id == test_user.workspace_id))
    assert rows.scalars().all() == []


@pytest.mark.parametrize(
    "provider",
    [PaymentProviderEnum.TBANK_BUSINESS, PaymentProviderEnum.TOCHKA_BUSINESS],
)
async def test_a_wire_provider_cannot_open_a_card_subscription(db_session, test_user, create_billing_plan, provider):
    plan = await create_billing_plan()
    service = PaymentService(db_session)

    with pytest.raises(CardPaymentUnsupported):
        await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=plan.id,
            payment_provider=provider,
            customer_email="me@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )

    rows = await db_session.execute(select(Payment).where(Payment.workspace_id == test_user.workspace_id))
    assert rows.scalars().all() == []


async def test_wire_payment_pileup_is_refused(
    db_session,
    test_user,
    create_legal_entity_profile,
    create_subscription,
    create_payment,
    tochka_config,
):
    tochka_config()
    await create_legal_entity_profile(status=LegalEntityProfileStatusEnum.INVOICED)
    await create_subscription()
    for i in range(8):
        await create_payment(
            amount=100_000 + i,
            plan_id=None,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            provider_transaction_id=f"pileup-{i}",
        )
    await db_session.commit()

    service = PaymentService(db_session)
    with pytest.raises(TooManyPendingWirePayments):
        await service.create_sbp_payment_for_topup(test_user.workspace_id, 500_000)
    with pytest.raises(TooManyPendingWirePayments):
        await service.create_invoice_for_topup(test_user.workspace_id, 500_000)


async def test_the_topup_debounces_are_channel_scoped(
    db_session,
    test_user,
    create_legal_entity_profile,
    create_subscription,
    tochka_config,
    patch_wire_provider,
):
    tochka_config()
    patch_wire_provider(
        PaymentProviderEnum.TOCHKA_BUSINESS,
        {
            "Data": {"documentId": "doc-cross", "qrcId": "AS-cross-qr", "payload": "https://qr.nspk.ru/cross"},
            "Links": {},
            "Meta": {},
        },
    )
    await create_legal_entity_profile(status=LegalEntityProfileStatusEnum.INVOICED)
    await create_subscription()
    await db_session.commit()

    service = PaymentService(db_session)
    invoice_payment = await service.create_invoice_for_topup(test_user.workspace_id, 500_000)
    sbp_payment, _ = await service.create_sbp_payment_for_topup(test_user.workspace_id, 500_000)
    assert sbp_payment.id != invoice_payment.id

    invoice_again = await service.create_invoice_for_topup(test_user.workspace_id, 500_000)
    assert invoice_again.id == invoice_payment.id
    sbp_again, _ = await service.create_sbp_payment_for_topup(test_user.workspace_id, 500_000)
    assert sbp_again.id == sbp_payment.id
