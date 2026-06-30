from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.enums.billing import (
    LegalEntityProfileStatusEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.infrastructure.payments.base import ChargeResult, CheckoutResult, WebhookEvent
from src.models.billing import Payment, Subscription
from src.services.billing import can_workspace_make_calls, debit_balance
from src.services.payment import PaymentService


async def test_create_card_topup_opens_checkout(db_session, test_user):
    service = PaymentService(db_session)
    mock_result = CheckoutResult(
        success=True, checkout_token="tok_topup", redirect_url="https://pay/tok", provider_payment_id="prov_topup_1"
    )
    mock_provider = AsyncMock()
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    with patch("src.services.payment.create_payment_provider", return_value=mock_provider):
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


async def test_wire_topup_requires_legal_entity_profile(db_session, test_user):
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


async def test_wire_topup_creates_pending_payment(db_session, test_user, create_legal_entity_profile):
    # Attach a profile in INVOICED status (wire-ready).
    await create_legal_entity_profile(status=LegalEntityProfileStatusEnum.INVOICED)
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
    create_call,
):
    tight_plan = await create_billing_plan(
        slug=f"tight-{uuid4().hex[:8]}",
        included_minutes=10,
        price_per_extra_minute=1_000,
    )
    await create_subscription(plan=tight_plan)  # default credit_balance=0
    await create_call(duration=600)  # exhaust bundle

    allowed, reason = await can_workspace_make_calls(test_user.workspace_id)
    assert allowed is False
    assert "top up" in reason.lower()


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
    assert "spend limit" in reason.lower()


async def test_trialing_honors_topup_balance_after_minutes_exhausted(
    test_user,
    create_subscription,
    create_billing_plan,
    create_call,
):
    plan = await create_billing_plan(slug=f"trial-{uuid4().hex[:8]}", included_minutes=10)
    await create_subscription(plan=plan, status=SubscriptionStatusEnum.TRIALING, credit_balance=100_000)
    await create_call(duration=600)  # exhaust the 10 trial minutes
    allowed, _ = await can_workspace_make_calls(test_user.workspace_id)
    assert allowed is True


async def test_trialing_exhausted_without_balance_is_blocked(
    test_user,
    create_subscription,
    create_billing_plan,
    create_call,
):
    plan = await create_billing_plan(slug=f"trial-{uuid4().hex[:8]}", included_minutes=10)
    await create_subscription(plan=plan, status=SubscriptionStatusEnum.TRIALING, credit_balance=0)
    await create_call(duration=600)
    allowed, reason = await can_workspace_make_calls(test_user.workspace_id)
    assert allowed is False
    assert "trial" in reason.lower()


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


async def test_set_auto_reload_happy_path(db_session, create_subscription, test_user):
    await create_subscription()
    service = PaymentService(db_session)
    sub = await service.set_auto_reload(
        workspace_id=test_user.workspace_id,
        enabled=True,
        threshold_minor=50_000,
        amount_minor=500_000,
    )
    assert sub is not None
    assert sub.auto_reload_enabled is True
    assert sub.auto_reload_threshold_minor == 50_000
    assert sub.auto_reload_amount_minor == 500_000


async def test_set_auto_reload_disable_clears_values(db_session, create_subscription, test_user):
    await create_subscription()
    service = PaymentService(db_session)
    await service.set_auto_reload(
        workspace_id=test_user.workspace_id, enabled=True, threshold_minor=50_000, amount_minor=500_000
    )
    sub = await service.set_auto_reload(
        workspace_id=test_user.workspace_id, enabled=False, threshold_minor=None, amount_minor=None
    )
    assert sub.auto_reload_enabled is False
    assert sub.auto_reload_threshold_minor is None
    assert sub.auto_reload_amount_minor is None


async def test_set_auto_reload_requires_both_params_when_enabling(db_session, create_subscription, test_user):
    await create_subscription()
    service = PaymentService(db_session)
    with pytest.raises(ValueError, match="требуются порог и сумма"):
        await service.set_auto_reload(
            workspace_id=test_user.workspace_id,
            enabled=True,
            threshold_minor=None,
            amount_minor=500_000,
        )


async def test_auto_reload_triggers_when_balance_drops_below_threshold(
    db_session,
    test_user,
    create_subscription,
    create_payment_method,
):
    await create_subscription(
        credit_balance=10_000,
        auto_reload_enabled=True,
        auto_reload_threshold_minor=20_000,
        auto_reload_amount_minor=500_000,
    )
    await create_payment_method()

    mock_provider = AsyncMock()
    mock_provider.charge_token = AsyncMock(
        return_value=ChargeResult(success=True, provider_transaction_id="tx-reload-1")
    )
    service = PaymentService(db_session)
    with patch("src.services.payment.create_payment_provider", return_value=mock_provider):
        charged = await service.trigger_auto_reload_if_needed(test_user.workspace_id)

    assert charged is True
    sub_result = await db_session.execute(
        select(Subscription).where(Subscription.workspace_id == test_user.workspace_id)
    )
    refreshed = sub_result.scalar_one()
    assert refreshed.credit_balance == 10_000 + 500_000


async def test_auto_reload_noop_when_balance_above_threshold(
    db_session,
    test_user,
    create_subscription,
    create_payment_method,
):
    await create_subscription(
        credit_balance=100_000,
        auto_reload_enabled=True,
        auto_reload_threshold_minor=20_000,
        auto_reload_amount_minor=500_000,
    )
    await create_payment_method()

    service = PaymentService(db_session)
    charged = await service.trigger_auto_reload_if_needed(test_user.workspace_id)
    assert charged is False


async def test_auto_reload_noop_when_disabled(db_session, test_user, create_subscription, create_payment_method):
    await create_subscription(credit_balance=0, auto_reload_enabled=False)
    await create_payment_method()
    service = PaymentService(db_session)
    assert await service.trigger_auto_reload_if_needed(test_user.workspace_id) is False


async def test_auto_reload_noop_when_no_payment_method(db_session, test_user, create_subscription):
    await create_subscription(
        credit_balance=0,
        auto_reload_enabled=True,
        auto_reload_threshold_minor=20_000,
        auto_reload_amount_minor=500_000,
    )
    service = PaymentService(db_session)
    assert await service.trigger_auto_reload_if_needed(test_user.workspace_id) is False
