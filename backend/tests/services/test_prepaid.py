from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.enums.billing import (
    BillingIntervalEnum,
    CostCategoryEnum,
    LegalEntityProfileStatusEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.infrastructure.payments.base import CardProvider, CheckoutResult, WebhookEvent
from src.models.billing import Payment, Subscription
from src.services.billing import calculate_call_billing, can_workspace_make_calls, debit_balance
from src.services.payment import PaymentService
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

    with patch("src.services.payment.create_card_provider", return_value=mock_provider):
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
    with pytest.raises(ValueError, match="Минимальная сумма пополнения"):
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

    with pytest.raises(ValueError, match="после выбора тарифа"):
        await service.create_topup(
            workspace_id=test_user.workspace_id,
            amount=500_000,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="me@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
        )


async def test_wire_topup_requires_legal_entity_profile(db_session, test_user, create_subscription):
    await create_subscription()
    service = PaymentService(db_session)
    with pytest.raises(ValueError, match="реквизиты юридического лица"):
        await service.create_topup(
            workspace_id=test_user.workspace_id,
            amount=500_000,
            payment_provider=PaymentProviderEnum.BANK_TRANSFER,
            customer_email="me@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
        )


async def test_wire_topup_creates_pending_payment(
    db_session,
    test_user,
    create_legal_entity_profile,
    create_subscription,
):
    # Attach a profile in INVOICED status (wire-ready).
    await create_legal_entity_profile(status=LegalEntityProfileStatusEnum.INVOICED)
    await create_subscription()
    await db_session.commit()

    service = PaymentService(db_session)
    resp = await service.create_topup(
        workspace_id=test_user.workspace_id,
        amount=5_000_000,  # 50 000 ₽
        payment_provider=PaymentProviderEnum.BANK_TRANSFER,
        customer_email="me@example.com",
        success_url="https://example.com/ok",
        fail_url="https://example.com/fail",
    )
    # Wire topups return no checkout URL — ops acts on the pending row.
    assert resp.redirect_url is None
    assert resp.checkout_token is None

    payment_result = await db_session.execute(select(Payment).where(Payment.workspace_id == test_user.workspace_id))
    payment = payment_result.scalar_one()
    assert payment.payment_provider == PaymentProviderEnum.BANK_TRANSFER
    assert payment.status == PaymentStatusEnum.PENDING
    assert payment.amount == 5_000_000


async def test_admit_allows_when_bundle_has_space(test_user, create_subscription, create_call):
    await create_subscription()  # default plan: 1000 included min.
    await create_call(duration=1200)  # 20 min used, way under cap.
    allowed, _ = await can_workspace_make_calls(test_user.workspace_id)
    assert allowed is True


async def test_admit_blocks_when_bundle_exhausted_and_balance_zero(
    test_user,
    create_subscription,
    create_billing_plan,
):
    tight_plan = await create_billing_plan(
        slug=f"tight-{uuid4().hex[:8]}",
        included_minutes=10,
        price_per_extra_minute=1_000,
    )
    await create_subscription(plan=tight_plan, period_bundle_seconds_used=600)  # bundle spent, balance 0

    allowed, reason = await can_workspace_make_calls(test_user.workspace_id)
    assert allowed is False
    assert "пополните баланс" in reason.lower()


async def test_admit_allows_when_bundle_exhausted_but_balance_funded(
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
    allowed, _ = await can_workspace_make_calls(test_user.workspace_id)
    assert allowed is True


async def test_admit_blocks_at_spend_cap_even_with_balance(test_user, create_subscription, create_billing_plan):
    plan = await create_billing_plan(
        slug=f"cap-{uuid4().hex[:8]}",
        included_minutes=10,
        price_per_extra_minute=1_000,
    )
    await create_subscription(plan=plan, credit_balance=1_000_000, spend_cap=5_000, period_debit_minor=5_000)

    allowed, reason = await can_workspace_make_calls(test_user.workspace_id)
    assert allowed is False
    assert "лимит расходов" in reason.lower()


async def test_exhausted_trial_is_blocked_even_holding_a_balance(
    test_user,
    create_subscription,
    create_billing_plan,
):
    plan = await create_billing_plan(slug=f"trial-{uuid4().hex[:8]}", included_minutes=10)
    await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.TRIALING,
        credit_balance=100_000,
        period_bundle_seconds_used=600,  # the 10 trial minutes are spent
    )

    allowed, reason = await can_workspace_make_calls(test_user.workspace_id)

    assert allowed is False
    assert "пробн" in reason.lower()


async def test_trialing_exhausted_without_balance_is_blocked(
    test_user,
    create_subscription,
    create_billing_plan,
):
    plan = await create_billing_plan(slug=f"trial-{uuid4().hex[:8]}", included_minutes=10)
    await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.TRIALING,
        credit_balance=0,
        period_bundle_seconds_used=600,
    )
    allowed, reason = await can_workspace_make_calls(test_user.workspace_id)
    assert allowed is False
    assert "пробн" in reason.lower()


async def test_lapsed_period_grants_no_bundle_and_prices_every_second(
    test_user,
    create_subscription,
    create_billing_plan,
    create_call,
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

    allowed, _ = await can_workspace_make_calls(test_user.workspace_id)
    assert allowed is True, "their own prepaid balance is still their money"

    cost = await calculate_call_billing(test_user.workspace_id, 600)
    assert cost == 12_000, "an unpaid period grants no bundle — every second is overage, so the balance drains"


async def test_lapsed_period_with_no_balance_is_blocked(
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

    allowed, reason = await can_workspace_make_calls(test_user.workspace_id)

    assert allowed is False
    assert "не поступила" in reason.lower()


async def test_active_subscription_within_its_period_keeps_its_bundle(
    test_user,
    create_subscription,
    create_billing_plan,
):
    # The guard against over-tightening: a paying customer mid-period must be admitted on the bundle they bought.
    plan = await create_billing_plan(slug=f"paid-{uuid4().hex[:8]}", included_minutes=1000, price_per_extra_minute=1200)
    await create_subscription(
        plan=plan,
        status=SubscriptionStatusEnum.ACTIVE,
        credit_balance=0,
        current_period_end=utcnow() + timedelta(days=15),
    )

    allowed, _ = await can_workspace_make_calls(test_user.workspace_id)

    assert allowed is True
    assert await calculate_call_billing(test_user.workspace_id, 600) == 0, "in-bundle minutes are not overage"


async def test_debit_balance_reduces_credit_balance(test_user, create_subscription, db_session):
    sub = await create_subscription(credit_balance=10_000)
    await debit_balance(test_user.workspace_id, 3_500)
    await db_session.refresh(sub)
    assert sub.credit_balance == 6_500


async def test_debit_balance_floors_at_zero(test_user, create_subscription, db_session):
    sub = await create_subscription(credit_balance=1_000)
    await debit_balance(test_user.workspace_id, 5_000)
    await db_session.refresh(sub)
    assert sub.credit_balance == 0


async def test_overage_debit_below_threshold_fires_a_low_balance_alert(db_session, create_subscription, test_user):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=52_000)  # just above 50_000

    with patch("src.taskiq.tasks.billing.notify_low_balance_task.kiq", new_callable=AsyncMock) as notify:
        await debit_balance(test_user.workspace_id, 5_000, cost_category=CostCategoryEnum.CUSTOMER_CALL_CHARGE)
        await debit_balance(test_user.workspace_id, 1_000, cost_category=CostCategoryEnum.CUSTOMER_CALL_CHARGE)

    notify.assert_awaited_once()  # not twice
    sub = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    ).scalar_one()
    assert sub.low_balance_notified_at is not None
    assert sub.credit_balance == 46_000


async def test_debit_that_stays_above_threshold_does_not_alert(db_session, create_subscription, test_user):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)

    with patch("src.taskiq.tasks.billing.notify_low_balance_task.kiq", new_callable=AsyncMock) as notify:
        await debit_balance(test_user.workspace_id, 5_000, cost_category=CostCategoryEnum.CUSTOMER_CALL_CHARGE)

    notify.assert_not_awaited()
    sub = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    ).scalar_one()
    assert sub.low_balance_notified_at is None


@pytest.mark.parametrize("provider", [PaymentProviderEnum.TBANK_BUSINESS, PaymentProviderEnum.TOCHKA_BUSINESS])
async def test_a_wire_provider_cannot_open_a_card_topup(db_session, test_user, create_subscription, provider):
    await create_subscription()
    service = PaymentService(db_session)

    with pytest.raises(ValueError):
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
    [PaymentProviderEnum.TBANK_BUSINESS, PaymentProviderEnum.TOCHKA_BUSINESS, PaymentProviderEnum.BANK_TRANSFER],
)
async def test_a_wire_provider_cannot_open_a_card_subscription(db_session, test_user, create_billing_plan, provider):
    plan = await create_billing_plan()
    service = PaymentService(db_session)

    with pytest.raises(ValueError):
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
