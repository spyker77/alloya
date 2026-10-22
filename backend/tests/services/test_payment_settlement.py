from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
import time_machine
from sqlalchemy import select
from sqlalchemy.sql.dml import Insert

from src.enums.billing import (
    BalanceReasonEnum,
    InvoiceStatusEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import CurrencyEnum
from src.enums.conversion import ConversionGoalEnum
from src.enums.notification import NotificationEventEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.payments.base import WebhookEvent, WebhookEventType
from src.infrastructure.payments.bepaid import BePaidProvider
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider
from src.models.billing import Invoice, Payment, PaymentReceipt, PaymentRefund, Subscription
from src.models.conversion_event import ConversionEvent
from src.models.usage_cycle import SubscriptionUsageCycle
from src.models.workspace import Workspace
from src.services.billing import resolve_entitlement
from src.services.conversion import emit_conversion
from src.services.invoice import PERIOD_LINE_ITEM
from src.services.ledger import apply_balance_delta
from src.services.payment import PaymentService
from src.services.payment_lifetime import WIRE_MAX_AGE
from src.services.payment_metadata import PARTNER_ATTRIBUTION_CAPTURED_KEY
from src.services.payment_reconciler import mark_payment_failed
from src.services.renewal_settlement import SUPERSEDED_REASON, reserve_renewal_credit, settle_renewal_from_credit
from src.services.subscription_cancel import cancel_subscription
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.billing_dates import add_months
from src.utils.time_utils import utcnow


async def _paid_conversions(db, workspace_id):
    return list(
        (
            await db.execute(
                select(ConversionEvent).where(
                    ConversionEvent.workspace_id == workspace_id,
                    ConversionEvent.goal == ConversionGoalEnum.FIRST_SUBSCRIPTION_PURCHASE,
                )
            )
        ).scalars()
    )


@pytest.mark.parametrize(
    "provider,currency,extra,attributed",
    [
        (PaymentProviderEnum.CLOUDPAYMENTS, CurrencyEnum.RUB, 0, True),
        (PaymentProviderEnum.BEPAID, CurrencyEnum.BYN, 0, True),
        (PaymentProviderEnum.TOCHKA_BUSINESS, CurrencyEnum.RUB, 45_000, True),
        (PaymentProviderEnum.CLOUDPAYMENTS, CurrencyEnum.RUB, 0, False),
    ],
)
async def test_paid_subscription_conversion_follows_funded_service_not_wallet_credit(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment,
    provider,
    currency,
    extra,
    attributed,
):
    workspace = await db_session.get(Workspace, test_user.workspace_id)
    workspace.billing_currency = currency
    workspace.attribution = {"ym_client_id": "6253012401"} if attributed else None
    plan = await create_billing_plan(currency=currency)
    sub = await create_subscription(plan=plan, status=SubscriptionStatusEnum.TRIALING)
    payment = await create_payment(
        plan_id=plan.id,
        amount=plan.monthly_price,
        currency=currency,
        payment_provider=provider,
    )
    await emit_conversion(
        db_session,
        workspace.id,
        ConversionGoalEnum.PAID_SUBSCRIPTION,
        utcnow() - timedelta(days=1),
        price_minor=100,
        currency=currency.value,
    )
    await db_session.commit()
    assert await _paid_conversions(db_session, workspace.id) == []
    event = WebhookEvent(
        WebhookEventType.PAYMENT_SUCCEEDED,
        "6253012401" if provider == PaymentProviderEnum.CLOUDPAYMENTS else str(uuid4()),
        payment.amount + extra,
        currency.value,
        {"payment_id": str(payment.id)},
    )
    service = PaymentService(db_session)
    for _ in range(2):
        await service.process_payment_webhook(event, provider, skip_cross_check=True)
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.received_amount == plan.monthly_price + extra
    assert payment.wallet_credit_minor == extra
    assert sub.credit_balance == extra
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.funding_payment_id == payment.id
    assert payment.service_period_start == sub.current_period_start
    assert payment.service_period_end == sub.current_period_end
    invoice = (await db_session.execute(select(Invoice).where(Invoice.payment_id == payment.id))).scalar_one()
    assert invoice.subtotal == plan.monthly_price
    assert invoice.currency == currency
    conversions = await _paid_conversions(db_session, workspace.id)
    assert len(conversions) == int(attributed)
    legacy = (
        await db_session.execute(
            select(ConversionEvent).where(
                ConversionEvent.workspace_id == workspace.id,
                ConversionEvent.goal == ConversionGoalEnum.PAID_SUBSCRIPTION,
            )
        )
    ).scalar_one()
    assert legacy.price_minor == 100
    assert legacy.occurred_at < payment.paid_at
    if attributed:
        assert conversions[0].price_minor == plan.monthly_price
        assert conversions[0].currency == currency.value
        assert conversions[0].occurred_at == payment.paid_at


@pytest.mark.parametrize(
    "same_workspace,refund_percent",
    [(True, 0), (True, 50), (True, 100), (False, 0)],
    ids=["returning", "partially-refunded", "fully-refunded", "other-workspace"],
)
async def test_first_purchase_conversion_uses_persisted_workspace_service_history(
    db_session,
    test_user,
    test_billing_plan,
    create_test_user,
    create_subscription,
    create_payment,
    same_workspace,
    refund_percent,
):
    service = PaymentService(db_session)
    with time_machine.travel(utcnow() - timedelta(days=60), tick=False):
        prior_owner = test_user if same_workspace else await create_test_user()
        prior_workspace = await db_session.get(Workspace, prior_owner.workspace_id)
        prior_workspace.attribution = None
        prior_sub = await create_subscription(owner=prior_owner, status=SubscriptionStatusEnum.TRIALING)
        prior = await create_payment(owner=prior_owner, plan_id=test_billing_plan.id)
        await db_session.commit()
        await service.process_payment_webhook(
            WebhookEvent(
                WebhookEventType.PAYMENT_SUCCEEDED,
                "6253012410",
                prior.amount,
                prior.currency.value,
                {"payment_id": str(prior.id)},
            ),
            prior.payment_provider,
        )
        invoice = (await db_session.execute(select(Invoice).where(Invoice.payment_id == prior.id))).scalar_one()
        assert invoice.workspace_id == prior_owner.workspace_id
        assert invoice.status == InvoiceStatusEnum.FINALIZED
        assert any(item["type"] == PERIOD_LINE_ITEM for item in invoice.line_items)
        assert await _paid_conversions(db_session, prior_owner.workspace_id) == []
        if refund_percent:
            await service.record_refund(
                prior.payment_provider,
                prior.provider_transaction_id,
                prior.amount * refund_percent // 100,
                "6253012411",
            )
        await cancel_subscription(db_session, prior_sub, "customer ended the prior subscription")
        await db_session.commit()

    assert invoice.period_end < utcnow()
    workspace = await db_session.get(Workspace, test_user.workspace_id)
    workspace.attribution = {"ym_client_id": "6253012412"}
    sub = prior_sub if same_workspace else await create_subscription(status=SubscriptionStatusEnum.TRIALING)
    payment = await create_payment(plan_id=test_billing_plan.id)
    await db_session.commit()
    event = WebhookEvent(
        WebhookEventType.PAYMENT_SUCCEEDED,
        "6253012412",
        payment.amount,
        payment.currency.value,
        {"payment_id": str(payment.id)},
    )
    for _ in range(2):
        await service.process_payment_webhook(event, payment.payment_provider)
    await db_session.refresh(sub)
    await db_session.refresh(prior)
    await db_session.refresh(invoice)
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.funding_payment_id == payment.id
    assert payment.service_period_start >= invoice.period_end
    assert sub.credit_balance == 0
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.wallet_credit_minor == 0
    assert await db_session.scalar(select(Invoice.id).where(Invoice.payment_id == payment.id)) is not None
    assert prior.status == PaymentStatusEnum.SUCCEEDED
    assert prior.refunded_amount == prior.amount * refund_percent // 100
    assert invoice.status == InvoiceStatusEnum.FINALIZED
    conversions = await _paid_conversions(db_session, workspace.id)
    assert len(conversions) == int(not same_workspace)
    if conversions:
        assert conversions[0].occurred_at == payment.paid_at
        assert conversions[0].price_minor == test_billing_plan.monthly_price
        assert conversions[0].currency == payment.currency.value


@pytest.mark.parametrize("stale_renewal", [False, True])
async def test_prior_wallet_credit_does_not_exclude_the_first_service_purchase(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
    stale_renewal,
):
    workspace = await db_session.get(Workspace, test_user.workspace_id)
    workspace.attribution = {"ym_client_id": "6253012413"}
    sub = await create_subscription()
    period_end = sub.current_period_end
    prior = await create_payment(
        plan_id=test_billing_plan.id if stale_renewal else None,
        subscription_id=sub.id,
        service_period_start=period_end if stale_renewal else None,
        service_period_end=add_months(sub.billing_anchor_day, period_end, 1) if stale_renewal else None,
    )
    if stale_renewal:
        await cancel_subscription(db_session, sub, "customer cancelled before renewal settled")
    await db_session.commit()
    service = PaymentService(db_session)
    await service.process_payment_webhook(
        WebhookEvent(
            WebhookEventType.PAYMENT_SUCCEEDED,
            "6253012413",
            prior.amount,
            prior.currency.value,
            {"payment_id": str(prior.id)},
        ),
        prior.payment_provider,
    )
    assert prior.status == PaymentStatusEnum.SUCCEEDED
    assert prior.wallet_credit_minor == prior.amount
    assert prior.service_period_start == (period_end if stale_renewal else None)
    assert await db_session.scalar(select(Invoice.id).where(Invoice.payment_id == prior.id)) is None
    await cancel_subscription(db_session, sub, "customer starts a new subscription")
    await emit_conversion(
        db_session,
        workspace.id,
        ConversionGoalEnum.PAID_SUBSCRIPTION,
        prior.paid_at,
        price_minor=prior.amount,
        currency=prior.currency.value,
    )
    payment = await create_payment(plan_id=test_billing_plan.id)
    await db_session.commit()
    event = WebhookEvent(
        WebhookEventType.PAYMENT_SUCCEEDED,
        "6253012414",
        payment.amount,
        payment.currency.value,
        {"payment_id": str(payment.id)},
    )
    for _ in range(2):
        await service.process_payment_webhook(event, payment.payment_provider)
    await db_session.refresh(sub)
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.funding_payment_id == payment.id
    assert sub.credit_balance == prior.amount
    assert payment.wallet_credit_minor == 0
    assert await db_session.scalar(select(Invoice.id).where(Invoice.payment_id == payment.id)) is not None
    conversions = await _paid_conversions(db_session, workspace.id)
    assert len(conversions) == 1
    conversion = conversions[0]
    assert conversion.occurred_at == payment.paid_at
    assert conversion.price_minor == test_billing_plan.monthly_price
    assert conversion.currency == payment.currency.value


@pytest.mark.parametrize("redundant_purchase", [False, True])
async def test_wallet_credit_is_not_a_paid_subscription_conversion(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
    redundant_purchase,
):
    workspace = await db_session.get(Workspace, test_user.workspace_id)
    workspace.attribution = {"ym_client_id": "6253012401"}
    sub = await create_subscription()
    period = (sub.current_period_start, sub.current_period_end)
    payment = await create_payment(plan_id=test_billing_plan.id if redundant_purchase else None)
    await db_session.commit()
    event = WebhookEvent(
        WebhookEventType.PAYMENT_SUCCEEDED,
        "6253012402",
        payment.amount,
        payment.currency.value,
        {"payment_id": str(payment.id)},
    )
    service = PaymentService(db_session)
    await service.process_payment_webhook(event, payment.payment_provider)
    await service.process_payment_webhook(event, payment.payment_provider)
    await db_session.refresh(sub)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.wallet_credit_minor == payment.amount
    assert sub.credit_balance == payment.amount
    assert (sub.current_period_start, sub.current_period_end) == period
    assert payment.service_period_start is None
    assert await _paid_conversions(db_session, workspace.id) == []


@pytest.mark.parametrize("wallet_funded", [False, True])
async def test_renewal_is_not_a_first_purchase_conversion(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
    wallet_funded,
):
    workspace = await db_session.get(Workspace, test_user.workspace_id)
    workspace.attribution = {"ym_client_id": "6253012401"}
    sub = await create_subscription(current_period_end=utcnow())
    old_end = sub.current_period_end
    if wallet_funded:
        await apply_balance_delta(db_session, sub, test_billing_plan.monthly_price, BalanceReasonEnum.TOPUP, None)
        await settle_renewal_from_credit(db_session, sub, test_billing_plan, test_billing_plan.monthly_price)
        await db_session.commit()
        assert sub.credit_balance == 0
        invoice = (await db_session.execute(select(Invoice).where(Invoice.subscription_id == sub.id))).scalar_one()
        assert invoice.total == 0
        assert invoice.credit_applied == test_billing_plan.monthly_price
    else:
        payment = await create_payment(
            plan_id=test_billing_plan.id,
            subscription_id=sub.id,
            service_period_start=old_end,
        )
        event = WebhookEvent(
            WebhookEventType.PAYMENT_SUCCEEDED,
            "6253012403",
            payment.amount,
            payment.currency.value,
            {"payment_id": str(payment.id)},
        )
        service = PaymentService(db_session)
        await service.process_payment_webhook(event, payment.payment_provider)
        await service.process_payment_webhook(event, payment.payment_provider)
        assert payment.status == PaymentStatusEnum.SUCCEEDED
        assert sub.funding_payment_id == payment.id
    assert sub.current_period_end > old_end
    assert await _paid_conversions(db_session, workspace.id) == []


@pytest.mark.parametrize("failure_stage", ["conversion_insert", "commit"])
async def test_purchase_conversion_rolls_back_with_the_funded_service(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
    monkeypatch,
    failure_stage,
):
    workspace = await db_session.get(Workspace, test_user.workspace_id)
    workspace.attribution = {"ym_client_id": "6253012401"}
    sub = await create_subscription(status=SubscriptionStatusEnum.TRIALING)
    payment = await create_payment(plan_id=test_billing_plan.id)
    workspace_id, subscription_id, payment_id = workspace.id, sub.id, payment.id
    event = WebhookEvent(
        WebhookEventType.PAYMENT_SUCCEEDED,
        "6253012404",
        payment.amount,
        payment.currency.value,
        {"payment_id": str(payment.id)},
    )
    await db_session.commit()

    async def fail_commit():
        conversions = await _paid_conversions(db_session, workspace_id)
        assert len(conversions) == 1
        assert conversions[0].price_minor == test_billing_plan.monthly_price
        raise RuntimeError("settlement commit refused")

    execute = db_session.execute
    insert_failed = False

    async def fail_conversion_insert(statement, *args, **kwargs):
        nonlocal insert_failed
        if isinstance(statement, Insert) and statement.table.name == ConversionEvent.__tablename__:
            insert_failed = True
            raise RuntimeError("settlement conversion insert refused")
        return await execute(statement, *args, **kwargs)

    with monkeypatch.context() as patches:
        if failure_stage == "conversion_insert":
            patches.setattr(db_session, "execute", fail_conversion_insert)
        else:
            patches.setattr(db_session, "commit", fail_commit)
        with pytest.raises(RuntimeError, match=r"settlement .* refused"):
            await PaymentService(db_session).process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)
    assert insert_failed == (failure_stage == "conversion_insert")
    await db_session.rollback()
    db_session.expunge_all()
    stored_payment = await db_session.get(Payment, payment_id)
    stored_sub = await db_session.get(Subscription, subscription_id)
    assert stored_payment.status == PaymentStatusEnum.PENDING
    assert stored_payment.service_period_start is None
    assert stored_sub.status == SubscriptionStatusEnum.TRIALING
    assert await _paid_conversions(db_session, workspace_id) == []
    assert await db_session.scalar(select(Invoice.id).where(Invoice.payment_id == payment_id)) is None
    await PaymentService(db_session).process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)
    assert stored_payment.status == PaymentStatusEnum.SUCCEEDED
    assert stored_sub.status == SubscriptionStatusEnum.ACTIVE
    assert len(await _paid_conversions(db_session, workspace_id)) == 1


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

    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.paid_at is not None

    sub = await service.get_subscription(test_user.workspace_id)
    assert sub is not None
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.plan_id == test_billing_plan.id


@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("already_attributed", [False, True])
@pytest.mark.parametrize("provider_bit", [False, True])
async def test_settlement_preserves_frozen_attribution_and_only_falls_back_for_legacy(
    db_session,
    test_user,
    create_payment,
    create_subscription,
    captured,
    already_attributed,
    provider_bit,
):
    await create_subscription()
    partner = Workspace(name="Current partner", slug=f"partner-{uuid4().hex}")
    db_session.add(partner)
    await db_session.flush()
    workspace = await db_session.get(Workspace, test_user.workspace_id)
    workspace.partner_id = partner.id
    original_partner_id = uuid4() if already_attributed else None
    payment = await create_payment(
        partner_workspace_id=original_partner_id,
        provider_data={PARTNER_ATTRIBUTION_CAPTURED_KEY: True} if captured else {},
    )
    event = WebhookEvent(
        WebhookEventType.PAYMENT_SUCCEEDED,
        "attribution-settled",
        payment.amount,
        payment.currency.value,
        {"payment_id": str(payment.id), PARTNER_ATTRIBUTION_CAPTURED_KEY: provider_bit},
    )
    service = PaymentService(db_session)
    await service.process_payment_webhook(event, payment.payment_provider)
    await service.process_payment_webhook(event, payment.payment_provider)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    expected_partner_id = original_partner_id if captured or already_attributed else partner.id
    assert payment.partner_workspace_id == expected_partner_id
    assert (PARTNER_ATTRIBUTION_CAPTURED_KEY in payment.provider_data) is captured


@pytest.mark.parametrize("reverse", [False, True])
async def test_two_paid_activation_links_fund_one_period_and_one_wallet_credit(
    db_session,
    create_payment,
    create_subscription,
    test_billing_plan,
    reverse,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.TRIALING)
    payments = [
        await create_payment(
            plan_id=test_billing_plan.id,
            provider_transaction_id=f"activation-{index}",
        )
        for index in range(2)
    ]
    service = PaymentService(db_session)
    if reverse:
        payments.reverse()
    for payment in payments:
        event = WebhookEvent(
            event_type=WebhookEventType.PAYMENT_SUCCEEDED,
            provider_transaction_id=payment.provider_transaction_id,
            amount=payment.amount,
            currency=payment.currency.value,
        )
        await service.process_payment_webhook(event, payment.payment_provider)
        await service.process_payment_webhook(event, payment.payment_provider)
    await db_session.refresh(sub)
    assert sub.credit_balance == test_billing_plan.monthly_price
    assert sub.funding_payment_id == payments[0].id
    assert payments[0].wallet_credit_minor == 0
    assert payments[1].wallet_credit_minor == test_billing_plan.monthly_price
    assert payments[0].received_amount == payments[1].received_amount == test_billing_plan.monthly_price
    invoices = list((await db_session.execute(select(Invoice).where(Invoice.subscription_id == sub.id))).scalars())
    assert len(invoices) == 1
    assert invoices[0].payment_id == payments[0].id


@pytest.mark.parametrize("refund_first", [False, True])
@pytest.mark.parametrize(
    "received,refund_amount",
    [(100_000, 20_000), (100_000, 80_000), (100_000, 100_000), (150_000, 120_000)],
)
async def test_refund_and_receipt_converge_in_both_orders(
    db_session,
    create_payment,
    create_subscription,
    refund_first,
    received,
    refund_amount,
):
    sub = await create_subscription(credit_balance=30_000)
    payment = await create_payment(
        amount=100_000,
        provider_transaction_id="receipt-refund-order",
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
    )
    paid = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id=payment.provider_transaction_id,
        amount=received,
        currency="RUB",
    )
    refund = WebhookEvent(
        event_type=WebhookEventType.REFUND,
        provider_transaction_id=payment.provider_transaction_id,
        amount=refund_amount,
        currency="RUB",
        metadata={"refund_id": "ordered-refund"},
    )
    service = PaymentService(db_session)
    for event in [refund, paid] if refund_first else [paid, refund]:
        await service.process_payment_webhook(event, payment.payment_provider, skip_cross_check=True)
        await service.process_payment_webhook(event, payment.payment_provider, skip_cross_check=True)
    await db_session.refresh(sub)
    assert sub.credit_balance == 30_000 + received - refund_amount
    assert payment.received_amount == received
    assert payment.refunded_amount == refund_amount
    assert payment.wallet_credit_minor == received


@pytest.mark.parametrize("spend_released_credit", [False, True])
async def test_late_approval_cannot_spend_credit_that_failure_already_returned(
    db_session,
    create_payment,
    create_subscription,
    spend_released_credit,
):
    now = utcnow()
    sub = await create_subscription(current_period_end=now - timedelta(days=1), credit_balance=500_000)
    old_end = sub.current_period_end
    payment = await create_payment(
        amount=490_000,
        plan_id=sub.plan_id,
        subscription_id=sub.id,
        service_period_start=old_end,
        provider_transaction_id="failure-before-approval",
    )
    await reserve_renewal_credit(db_session, payment, sub, 500_000)
    await db_session.commit()
    service = PaymentService(db_session)
    failed = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_FAILED,
        provider_transaction_id=payment.provider_transaction_id,
        amount=490_000,
        currency="RUB",
    )
    await service.process_payment_webhook(failed, payment.payment_provider)
    await service.process_payment_webhook(failed, payment.payment_provider)
    await db_session.refresh(sub)
    assert sub.credit_balance == 500_000
    assert sub.dunning_attempts == 1
    if spend_released_credit:
        await apply_balance_delta(db_session, sub, -400_000, BalanceReasonEnum.CALL_CHARGE)
        await db_session.commit()
    paid = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id=payment.provider_transaction_id,
        amount=490_000,
        currency="RUB",
    )
    await service.process_payment_webhook(paid, payment.payment_provider)
    await service.process_payment_webhook(paid, payment.payment_provider)
    await db_session.refresh(sub)
    if spend_released_credit:
        assert sub.current_period_end == old_end
        assert sub.credit_balance == 590_000
        assert payment.wallet_credit_minor == 490_000
    else:
        assert sub.current_period_start == old_end
        assert sub.current_period_end > now
        assert sub.credit_balance == 0
        assert payment.wallet_credit_minor == 0
        assert sub.funding_payment_id == payment.id


@pytest.mark.breaks_money_specification(
    "seeds a settled plan payment as a precondition; the settlement that writes its invoice is not the subject"
)
async def test_refund_of_historical_period_preserves_current_service_and_its_credit(
    db_session,
    create_payment,
    create_subscription,
):
    sub = await create_subscription()
    old = await create_payment(
        provider_transaction_id="historical-refund",
        amount=100_000,
        status=PaymentStatusEnum.SUCCEEDED,
        plan_id=sub.plan_id,
        subscription_id=sub.id,
        service_period_start=sub.current_period_start - timedelta(days=31),
        service_period_end=sub.current_period_start,
    )
    current = await create_payment(
        provider_transaction_id="current-coverage",
        amount=100_000,
        status=PaymentStatusEnum.SUCCEEDED,
        plan_id=sub.plan_id,
        subscription_id=sub.id,
        service_period_start=sub.current_period_start,
        service_period_end=sub.current_period_end,
    )
    sub.funding_payment_id = current.id
    await apply_balance_delta(
        db_session,
        sub,
        40_000,
        BalanceReasonEnum.PLAN_CHANGE_CREDIT,
        {"payment_id": str(current.id)},
    )
    await PaymentService(db_session).record_refund(old.payment_provider, old.provider_transaction_id, 100_000, "old")
    await db_session.refresh(sub)
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.credit_balance == 40_000
    assert sub.funding_payment_id == current.id


async def test_provider_identity_scopes_transaction_and_order_id_fallback(
    db_session,
    create_payment,
    create_subscription,
):
    sub = await create_subscription()
    payment = await create_payment(provider_transaction_id="shared-id", amount=100_000)
    foreign = await create_payment(
        provider_transaction_id="shared-id",
        amount=100_000,
        payment_provider=PaymentProviderEnum.BEPAID,
    )
    service = PaymentService(db_session)
    paid = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id="shared-id",
        amount=100_000,
        currency="RUB",
    )
    await service.process_payment_webhook(paid, PaymentProviderEnum.CLOUDPAYMENTS)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert foreign.status == PaymentStatusEnum.PENDING
    forged_scope = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id="new-id",
        amount=100_000,
        currency="RUB",
        metadata={"payment_id": str(foreign.id)},
    )
    await service.process_payment_webhook(forged_scope, PaymentProviderEnum.CLOUDPAYMENTS)
    assert foreign.status == PaymentStatusEnum.PENDING
    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000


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
    workspace = await db_session.get(Workspace, test_user.workspace_id)
    workspace.attribution = {"ym_client_id": "6253012401"}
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
    assert await _paid_conversions(db_session, workspace.id) == []


async def test_unconfirmed_plan_payment_emits_no_purchase_conversion(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
    monkeypatch,
):
    workspace = await db_session.get(Workspace, test_user.workspace_id)
    workspace.attribution = {"ym_client_id": "6253012401"}
    payment = await create_payment(
        plan_id=test_billing_plan.id,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        provider_transaction_id=str(uuid4()),
    )
    monkeypatch.setattr("src.services.payment_settlement.poll_wire_payment", AsyncMock(return_value=None))
    await db_session.commit()
    event = WebhookEvent(
        WebhookEventType.PAYMENT_SUCCEEDED,
        payment.provider_transaction_id,
        payment.amount,
        payment.currency.value,
        {"payment_id": str(payment.id)},
    )
    await PaymentService(db_session).process_payment_webhook(event, payment.payment_provider)
    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.PENDING
    assert payment.service_period_start is None
    assert payment.wallet_credit_minor == 0
    assert await _paid_conversions(db_session, workspace.id) == []


async def test_webhook_payment_failed_marks_past_due(db_session, create_payment, create_subscription):
    service = PaymentService(db_session)
    sub = await create_subscription(current_period_end=utcnow() - timedelta(days=2))
    payment = await create_payment(
        provider_transaction_id="txn-fail-1",
        plan_id=sub.plan_id,
        subscription_id=sub.id,
    )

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
    first = await create_payment(
        provider_transaction_id="txn-notice-1",
        plan_id=sub.plan_id,
        subscription_id=sub.id,
    )
    second = await create_payment(
        provider_transaction_id="txn-notice-2",
        plan_id=sub.plan_id,
        subscription_id=sub.id,
    )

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
    assert refreshed.status == SubscriptionStatusEnum.ACTIVE


async def test_reactivation_inside_the_usage_month_keeps_the_spend_odometer(db_session, test_user, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.PAST_DUE, cycle_debit_minor=80_000)
    cycle_start = sub.usage_cycle_start
    service = PaymentService(db_session)
    result = await service._activate_or_create_subscription(
        workspace_id=test_user.workspace_id,
        plan_id=sub.plan_id,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
    )
    assert result.status == SubscriptionStatusEnum.ACTIVE
    assert result.cycle_debit_minor == 80_000
    assert result.usage_cycle_start == cycle_start


@pytest.mark.parametrize("used", [0, 60_000, 144_000, 203_940])
@pytest.mark.parametrize("credit", [0, 15_000])
async def test_reactivation_inside_a_blended_cycle_folds_the_credit_and_ends_the_terms(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    used,
    credit,
):
    now = utcnow()
    cycle_start = now - timedelta(days=16)
    boundary = now - timedelta(days=8)
    old = await create_billing_plan(included_minutes=10_000)
    cheap = await create_billing_plan(included_minutes=1_000)
    sub = await create_subscription(
        plan=cheap,
        previous_plan_id=old.id,
        usage_cycle_start=cycle_start,
        usage_anchor_day=cycle_start.day,
        current_period_start=boundary,
        current_period_end=now + timedelta(days=22),
        cycle_bundle_seconds_used=used,
        cycle_bundle_credit_seconds=credit,
        cycle_debit_minor=250,
    )
    cycle_seconds = (add_months(cycle_start.day, cycle_start, 1) - cycle_start).total_seconds()
    elapsed = (boundary - cycle_start).total_seconds()
    share = int((cheap.included_minutes - old.included_minutes) * 60 * elapsed / cycle_seconds)

    result = await PaymentService(db_session)._activate_or_create_subscription(
        workspace_id=test_user.workspace_id,
        plan_id=cheap.id,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
    )

    assert result.previous_plan_id is None
    assert result.id == sub.id
    assert share < 0
    expected = used - credit + share
    assert result.cycle_bundle_seconds_used == max(0, expected)
    assert result.cycle_bundle_credit_seconds == max(0, -expected)
    assert (await resolve_entitlement(result)).included_seconds_remaining == max(0, 60_000 - expected)
    assert result.usage_cycle_start == cycle_start
    assert result.cycle_debit_minor == 250
    await db_session.flush()
    cycle = (
        await db_session.execute(
            select(SubscriptionUsageCycle).where(SubscriptionUsageCycle.subscription_id == result.id)
        )
    ).scalar_one()
    assert cycle.bundle_seconds_used == used
    assert result.cycle_bundle_seconds_used - cycle.bundle_adjustment_seconds == used


async def test_reactivation_after_a_stale_usage_month_starts_a_fresh_cycle(db_session, test_user, create_subscription):
    sub = await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        cycle_debit_minor=80_000,
        cycle_bundle_seconds_used=1_000,
        cycle_bundle_credit_seconds=15_000,
        current_period_end=utcnow() - timedelta(days=40),
    )
    period_end = sub.current_period_end
    service = PaymentService(db_session)
    result = await service._activate_or_create_subscription(
        workspace_id=test_user.workspace_id,
        plan_id=sub.plan_id,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
    )
    assert result.status == SubscriptionStatusEnum.ACTIVE
    assert (result.cycle_debit_minor, result.cycle_bundle_seconds_used) == (0, 0)
    assert result.cycle_bundle_credit_seconds == 0
    assert result.usage_cycle_start > period_end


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
    assert refreshed.credit_balance == 40_000


def _wire_receipt(payment, amount: int, receipt_id: str) -> WebhookEvent:
    return WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id=payment.provider_transaction_id,
        amount=amount,
        currency="RUB",
        metadata={"payment_id": str(payment.id), "provider_receipt_id": receipt_id},
    )


async def _receipts(db_session, payment) -> list[tuple[int, int, bool]]:
    rows = (
        await db_session.execute(
            select(PaymentReceipt).where(PaymentReceipt.payment_id == payment.id).order_by(PaymentReceipt.amount_minor)
        )
    ).scalars()
    return [(row.amount_minor, row.recognized_minor, row.resolved_at is not None) for row in rows]


async def test_a_short_transfer_keeps_the_invoice_open_until_the_rest_arrives(
    db_session,
    create_payment,
    create_subscription,
    test_billing_plan,
):
    subscription = await create_subscription(status=SubscriptionStatusEnum.TRIALING, credit_balance=0)
    workspace = await db_session.get(Workspace, subscription.workspace_id)
    workspace.attribution = {"ym_client_id": "6253012401"}
    price = test_billing_plan.monthly_price
    invoice = await create_payment(
        provider_transaction_id="0000000000123",
        amount=price,
        plan_id=test_billing_plan.id,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
    )
    service = PaymentService(db_session)

    for event in (_wire_receipt(invoice, 100, "stranger"), _wire_receipt(invoice, 100, "stranger")):
        await service.process_payment_webhook(event, PaymentProviderEnum.TOCHKA_BUSINESS, skip_cross_check=True)
    await db_session.refresh(invoice)
    await db_session.refresh(subscription)
    held = (invoice.status, invoice.received_amount, subscription.status, subscription.credit_balance)
    assert await _paid_conversions(db_session, workspace.id) == []
    await service.process_payment_webhook(
        _wire_receipt(invoice, price, "customer"),
        PaymentProviderEnum.TOCHKA_BUSINESS,
        skip_cross_check=True,
    )
    await db_session.refresh(invoice)
    await db_session.refresh(subscription)

    assert held == (PaymentStatusEnum.PENDING, 100, SubscriptionStatusEnum.TRIALING, 0)
    assert (invoice.status, invoice.received_amount, invoice.wallet_credit_minor) == (
        PaymentStatusEnum.SUCCEEDED,
        price + 100,
        100,
    )
    assert (subscription.status, subscription.credit_balance) == (SubscriptionStatusEnum.ACTIVE, 100)
    assert await _receipts(db_session, invoice) == [(100, 100, True), (price, price, True)]
    conversion = (await _paid_conversions(db_session, workspace.id))[0]
    assert conversion.price_minor == price
    assert conversion.currency == "RUB"


async def test_an_invoice_that_expires_short_hands_the_collected_cash_to_the_wallet(
    db_session,
    create_payment,
    create_subscription,
    test_billing_plan,
):
    subscription = await create_subscription(status=SubscriptionStatusEnum.TRIALING, credit_balance=0)
    workspace = await db_session.get(Workspace, subscription.workspace_id)
    workspace.attribution = {"ym_client_id": "6253012401"}
    invoice = await create_payment(
        provider_transaction_id="0000000000124",
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
    )
    service = PaymentService(db_session)
    await service.process_payment_webhook(
        _wire_receipt(invoice, 40_000, "partial"),
        PaymentProviderEnum.TOCHKA_BUSINESS,
        skip_cross_check=True,
    )

    with time_machine.travel(utcnow() + WIRE_MAX_AGE + timedelta(days=1), tick=False):
        assert await mark_payment_failed(invoice.id, "grace_exceeded") is False
    await db_session.refresh(invoice)
    await db_session.refresh(subscription)

    assert (invoice.status, invoice.received_amount, invoice.wallet_credit_minor) == (
        PaymentStatusEnum.SUCCEEDED,
        40_000,
        40_000,
    )
    assert (subscription.status, subscription.credit_balance) == (SubscriptionStatusEnum.TRIALING, 40_000)
    assert await _receipts(db_session, invoice) == [(40_000, 40_000, True)]
    assert await _paid_conversions(db_session, workspace.id) == []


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
    assert refreshed.credit_balance == 100_000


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
    assert first.credit_balance == 50_000

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)
    second = await service.get_subscription(sub.workspace_id)
    assert second.credit_balance == 50_000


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
        service_period_start=sub.current_period_start,
        service_period_end=sub.current_period_end,
    )
    phone = await create_phone_number(
        phone_number="+74950000301",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="exolve-refund-1",
    )
    service = PaymentService(db_session)

    await service.record_refund(PaymentProviderEnum.CLOUDPAYMENTS, "txn-plan-refund", 100_000, "full-refund")

    updated = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert updated.status == SubscriptionStatusEnum.CANCELLED
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.POOLED


@pytest.mark.breaks_money_specification(
    "seeds a settled plan payment as a precondition; the settlement that writes its invoice is not the subject"
)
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

    await service.record_refund(PaymentProviderEnum.CLOUDPAYMENTS, "txn-plan-partial", 40_000, "partial-refund")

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
    assert event.provider_transaction_id == "orig-uid"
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
    assert event.provider_transaction_id == "111"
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
    assert payment.status == PaymentStatusEnum.SUCCEEDED


async def test_webhook_unknown_event_type_ignored(db_session):
    service = PaymentService(db_session)
    event = WebhookEvent(
        event_type="some.unknown.event",
        provider_transaction_id="txn-unknown",
        amount=100,
        currency="EUR",
    )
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
    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)


@pytest.mark.breaks_money_specification(
    "seeds a settled plan payment as a precondition; the settlement that writes its invoice is not the subject"
)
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
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-already-done",
        amount=990_000,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
        token="tok_should_not_save",
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    sub = await service.get_subscription(test_user.workspace_id)
    assert sub is not None
    assert sub.status == SubscriptionStatusEnum.TRIALING
    assert sub.plan.slug == "trial"


async def test_idempotency_payment_found_by_metadata_payment_id(db_session, create_payment, test_billing_plan):
    service = PaymentService(db_session)
    payment = await create_payment(
        provider_transaction_id=None,
        plan_id=test_billing_plan.id,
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


async def test_stale_plan_checkout_credits_wallet_without_replacing_paid_terms(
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
    assert refreshed_sub.plan_id == old_plan.id
    assert refreshed_sub.status == SubscriptionStatusEnum.ACTIVE
    assert refreshed_sub.credit_balance == new_plan.monthly_price
    assert payment.wallet_credit_minor == new_plan.monthly_price


async def test_find_payment_by_invalid_tracking_id(db_session):
    service = PaymentService(db_session)
    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="",
        amount=100,
        currency="EUR",
        metadata={"payment_id": "garbage-not-uuid"},
    )
    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)


@pytest.mark.parametrize(
    "amount,currency",
    [
        (100, "RUB"),
        (990_000, "USD"),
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
    assert payment.status == PaymentStatusEnum.FAILED


async def test_plan_price_mismatch_rejects_subscription(db_session, create_payment, create_billing_plan, test_user):
    workspace = await db_session.get(Workspace, test_user.workspace_id)
    workspace.attribution = {"ym_client_id": "6253012401"}
    service = PaymentService(db_session)
    plan = await create_billing_plan(slug="expensive-plan", monthly_price=2_990_000)
    payment = await create_payment(
        provider_transaction_id="txn-price-mismatch",
        amount=990_000,
        plan_id=plan.id,
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-price-mismatch",
        amount=990_000,
        currency="RUB",
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    assert payment.status == PaymentStatusEnum.FAILED
    sub = await service.get_subscription(test_user.workspace_id)
    assert sub is not None
    assert sub.status == SubscriptionStatusEnum.TRIALING
    assert sub.plan.slug == "trial"
    assert await _paid_conversions(db_session, workspace.id) == []


async def test_failed_webhook_for_already_failed_payment(db_session, create_payment):
    service = PaymentService(db_session)
    payment = await create_payment(status=PaymentStatusEnum.FAILED, provider_transaction_id="txn-already-failed")

    event = WebhookEvent(
        event_type="payment.failed",
        provider_transaction_id="txn-already-failed",
        amount=990_000,
        currency="RUB",
    )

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


async def test_settling_one_renewal_invoice_supersedes_its_sibling_so_a_late_payment_cannot_buy_the_period_twice(
    db_session,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    sub = await create_subscription(
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        status=SubscriptionStatusEnum.PAST_DUE,
        current_period_end=utcnow() - timedelta(days=2),
    )
    period_end = sub.current_period_end
    invoice_kwargs = {
        "plan_id": test_billing_plan.id,
        "subscription_id": sub.id,
        "payment_provider": PaymentProviderEnum.TOCHKA_BUSINESS,
        "amount": test_billing_plan.monthly_price,
        "service_period_start": period_end,
    }
    first = await create_payment(provider_transaction_id="inv-1", **invoice_kwargs)
    await create_payment(provider_transaction_id="inv-2", **invoice_kwargs)
    await db_session.commit()
    service = PaymentService(db_session)

    await service.process_payment_webhook(
        WebhookEvent("payment.succeeded", "inv-2", test_billing_plan.monthly_price, "RUB"),
        PaymentProviderEnum.TOCHKA_BUSINESS,
        skip_cross_check=True,
    )
    await db_session.refresh(first)
    await db_session.refresh(sub)
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert first.status == PaymentStatusEnum.FAILED
    assert (first.provider_data or {})["reconcile_reason"] == SUPERSEDED_REASON
    renewed_end = sub.current_period_end

    await service.process_payment_webhook(
        WebhookEvent("payment.succeeded", "inv-1", test_billing_plan.monthly_price, "RUB"),
        PaymentProviderEnum.TOCHKA_BUSINESS,
        skip_cross_check=True,
    )
    await db_session.refresh(sub)
    await db_session.refresh(first)
    assert sub.current_period_end == renewed_end
    assert first.wallet_credit_minor == test_billing_plan.monthly_price
    assert sub.credit_balance == test_billing_plan.monthly_price
