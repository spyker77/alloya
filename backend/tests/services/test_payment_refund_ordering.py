from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest
import time_machine
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.billing import (
    BalanceReasonEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.notification import NotificationEventEnum
from src.infrastructure.payments.base import WIRE_PROVIDERS, WebhookEvent, WebhookEventType
from src.models.balance_entry import BalanceEntry
from src.models.billing import BillingPlan, Invoice, Payment, PaymentReceipt, PaymentRefund
from src.services.financial_retention import has_unsettled_financial_rows
from src.services.ledger import apply_balance_delta, ledger_balance
from src.services.payment import PaymentService
from src.services.payment_receipts import resolve_receipt_review
from src.services.payment_settlement import REFUND_WITHOUT_ID_REASON
from src.services.renewal_settlement import reserve_renewal_credit, settle_renewal_from_credit
from src.taskiq.tasks.notification import dispatch_notification_task

START = datetime(2027, 3, 1, tzinfo=UTC)
HALFWAY = datetime(2027, 3, 16, 12, tzinfo=UTC)
NEXT_PERIOD = datetime(2027, 4, 1, tzinfo=UTC)
NEXT_END = datetime(2027, 5, 1, tzinfo=UTC)


def _receipt(payment: Payment, amount: int) -> WebhookEvent:
    metadata = {"payment_id": str(payment.id)}
    if payment.payment_provider in WIRE_PROVIDERS and amount > 0:
        metadata["provider_receipt_id"] = f"receipt-{payment.id}"
    return WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id=payment.provider_transaction_id,
        amount=amount,
        currency=payment.currency.value,
        metadata=metadata,
        token="recurring-card-token" if payment.payment_provider not in WIRE_PROVIDERS else None,
    )


def _refund(payment: Payment, amount: int, refund_id: str) -> WebhookEvent:
    return WebhookEvent(
        event_type=WebhookEventType.REFUND,
        provider_transaction_id=payment.provider_transaction_id,
        amount=amount,
        currency=payment.currency.value,
        metadata={"payment_id": str(payment.id), "refund_id": refund_id},
    )


async def _deliver_replayed(service: PaymentService, payment: Payment, events: list[WebhookEvent]) -> None:
    for event in [*events, *events]:
        await service.process_payment_webhook(event, payment.payment_provider, skip_cross_check=True)


async def _activate(service: PaymentService, create_payment, plan: BillingPlan) -> Payment:
    payment = await create_payment(
        amount=plan.monthly_price,
        plan_id=plan.id,
        provider_transaction_id="initial-plan-payment",
    )
    await _deliver_replayed(service, payment, [_receipt(payment, payment.amount)])
    return payment


async def _adjustment_entries(db: AsyncSession, payment: Payment) -> list[BalanceEntry]:
    return list(
        (
            await db.execute(
                select(BalanceEntry).where(
                    BalanceEntry.workspace_id == payment.workspace_id,
                    BalanceEntry.detail["payment_id"].astext == str(payment.id),
                    BalanceEntry.reason.in_(
                        (
                            BalanceReasonEnum.PLAN_CHANGE_CREDIT,
                            BalanceReasonEnum.PLAN_CHANGE_CHARGE,
                            BalanceReasonEnum.PLAN_CHANGE_REFUND,
                            BalanceReasonEnum.REFUND_CLAWBACK,
                        )
                    ),
                )
            )
        ).scalars()
    )


@pytest.mark.parametrize("provider", [PaymentProviderEnum.CLOUDPAYMENTS, PaymentProviderEnum.TOCHKA_BUSINESS])
@pytest.mark.parametrize("refund_first", [False, True])
@pytest.mark.parametrize("refund_amount", [40_000, 100_000])
@time_machine.travel(START, tick=False)
async def test_plan_refund_and_receipt_converge_without_touching_unrelated_wallet(
    db_session,
    create_payment,
    create_subscription,
    create_billing_plan,
    provider,
    refund_first,
    refund_amount,
):
    plan = await create_billing_plan(monthly_price=100_000)
    sub = await create_subscription(plan=plan, status=SubscriptionStatusEnum.TRIALING)
    await apply_balance_delta(db_session, sub, 30_000, BalanceReasonEnum.TOPUP)
    payment = await create_payment(
        amount=100_000,
        plan_id=plan.id,
        payment_provider=provider,
        provider_transaction_id="plan-refund-receipt",
    )
    paid = _receipt(payment, payment.amount)
    refund = _refund(payment, refund_amount, "plan-refund")
    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as notices:
        await _deliver_replayed(PaymentService(db_session), payment, [refund, paid] if refund_first else [paid, refund])

    await db_session.refresh(sub)
    await db_session.refresh(payment)
    full_refund = refund_amount == payment.amount
    granted = not (full_refund and refund_first)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.received_amount == 100_000
    assert payment.refunded_amount == refund_amount
    assert payment.wallet_credit_minor == (0 if granted else 100_000)
    assert not payment.reconciliation_required
    assert payment.service_period_start == (START if granted else None)
    assert payment.service_period_end == (NEXT_PERIOD if granted else None)
    assert sub.current_period_start == START
    assert sub.current_period_end == (NEXT_PERIOD if granted else None)
    assert sub.funding_payment_id == (payment.id if granted else None)
    expected_status = SubscriptionStatusEnum.ACTIVE
    if full_refund:
        expected_status = SubscriptionStatusEnum.CANCELLED if granted else SubscriptionStatusEnum.TRIALING
    assert sub.status == expected_status
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == 30_000
    assert (sub.cancelled_at is not None) == (full_refund and granted)
    assert sub.provider_token == (
        "recurring-card-token" if not full_refund and provider == PaymentProviderEnum.CLOUDPAYMENTS else None
    )
    refunds = list(
        (await db_session.scalars(select(PaymentRefund).where(PaymentRefund.payment_id == payment.id))).all()
    )
    assert [row.amount_minor for row in refunds] == [refund_amount]
    invoices = list((await db_session.scalars(select(Invoice).where(Invoice.payment_id == payment.id))).all())
    assert len(invoices) == int(granted)
    if granted:
        assert invoices[0].total == 100_000
    entries = await _adjustment_entries(db_session, payment)
    assert [(entry.reason, entry.delta_minor, entry.shortfall_minor) for entry in entries] == (
        [] if granted else [(BalanceReasonEnum.REFUND_CLAWBACK, -100_000, 0)]
    )
    receipts = list(
        (await db_session.scalars(select(PaymentReceipt).where(PaymentReceipt.payment_id == payment.id))).all()
    )
    assert len(receipts) == int(provider in WIRE_PROVIDERS)
    for receipt in receipts:
        assert receipt.recognized_minor == receipt.amount_minor == 100_000
        assert receipt.resolved_at is not None
    assert [call.kwargs["event"] for call in notices.await_args_list] == (
        [NotificationEventEnum.BILLING_CANCELLED.value] if full_refund and granted else []
    )


@pytest.mark.parametrize("receipt_position", [0, 1, 2])
@time_machine.travel(START, tick=False)
async def test_split_plan_refunds_converge_across_receipt_interleavings(
    db_session,
    create_payment,
    create_subscription,
    create_billing_plan,
    receipt_position,
):
    plan = await create_billing_plan(monthly_price=100_000)
    sub = await create_subscription(plan=plan, status=SubscriptionStatusEnum.TRIALING)
    payment = await create_payment(
        amount=100_000,
        plan_id=plan.id,
        provider_transaction_id="split-plan-refund",
    )
    events = [_refund(payment, 25_000, "partial-1"), _refund(payment, 75_000, "partial-2")]
    events.insert(receipt_position, _receipt(payment, payment.amount))
    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as notices:
        await _deliver_replayed(PaymentService(db_session), payment, events)
    await db_session.refresh(sub)
    assert payment.refunded_amount == payment.received_amount == 100_000
    assert sub.status == (
        SubscriptionStatusEnum.TRIALING if receipt_position == 2 else SubscriptionStatusEnum.CANCELLED
    )
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == 0
    refunds = list(
        (await db_session.scalars(select(PaymentRefund).where(PaymentRefund.payment_id == payment.id))).all()
    )
    assert sorted((row.provider_refund_id, row.amount_minor) for row in refunds) == [
        ("partial-1", 25_000),
        ("partial-2", 75_000),
    ]
    assert [call.kwargs["event"] for call in notices.await_args_list] == (
        [] if receipt_position == 2 else [NotificationEventEnum.BILLING_CANCELLED.value]
    )


@pytest.mark.parametrize("refund_first", [False, True])
@pytest.mark.parametrize("refund_amount", [40_000, 100_000])
@time_machine.travel(START, tick=False)
async def test_refunded_second_activation_payment_cannot_cancel_the_period_it_did_not_fund(
    db_session,
    create_payment,
    create_subscription,
    create_billing_plan,
    refund_first,
    refund_amount,
):
    plan = await create_billing_plan(monthly_price=100_000)
    sub = await create_subscription(plan=plan, status=SubscriptionStatusEnum.TRIALING)
    service = PaymentService(db_session)
    funding = await _activate(service, create_payment, plan)
    duplicate = await create_payment(
        amount=100_000,
        plan_id=plan.id,
        provider_transaction_id="second-activation-payment",
    )
    paid = _receipt(duplicate, duplicate.amount)
    refund = _refund(duplicate, refund_amount, "second-activation-refund")
    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as notices:
        await _deliver_replayed(service, duplicate, [refund, paid] if refund_first else [paid, refund])
    await db_session.refresh(sub)
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.funding_payment_id == funding.id
    assert sub.current_period_start == START
    assert sub.current_period_end == NEXT_PERIOD
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == 100_000 - refund_amount
    assert duplicate.received_amount == duplicate.wallet_credit_minor == 100_000
    assert duplicate.refunded_amount == refund_amount
    assert duplicate.service_period_start is None
    assert duplicate.service_period_end is None
    assert not duplicate.reconciliation_required
    assert (await db_session.scalars(select(Invoice).where(Invoice.payment_id == duplicate.id))).all() == []
    notices.assert_not_awaited()


@time_machine.travel(START, tick=False)
async def test_a_scheduled_downgrade_leaves_a_funding_refund_nothing_to_claw_back(
    db_session,
    create_payment,
    create_subscription,
    create_billing_plan,
):
    plan = await create_billing_plan(monthly_price=100_000)
    cheaper = await create_billing_plan(monthly_price=60_000)
    sub = await create_subscription(plan=plan, status=SubscriptionStatusEnum.TRIALING)
    service = PaymentService(db_session)
    payment = await _activate(service, create_payment, plan)
    await apply_balance_delta(db_session, sub, 200_000, BalanceReasonEnum.TOPUP)
    await db_session.commit()
    with time_machine.travel(HALFWAY, tick=False):
        await service.change_plan(sub.workspace_id, cheaper.id)
        assert sub.credit_balance == 200_000
        assert sub.pending_plan_id == cheaper.id
        with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock):
            await _deliver_replayed(service, payment, [_refund(payment, payment.amount, "refunded-plan")])
    await db_session.refresh(sub)
    assert await _adjustment_entries(db_session, payment) == []
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == 200_000
    assert sub.status == SubscriptionStatusEnum.CANCELLED
    assert sub.pending_plan_id is None


@pytest.mark.parametrize("split_refund", [False, True])
@time_machine.travel(START, tick=False)
async def test_full_funding_refund_returns_wallet_upgrade_once(
    db_session,
    create_payment,
    create_subscription,
    create_billing_plan,
    split_refund,
):
    plan = await create_billing_plan(monthly_price=100_000)
    upgraded = await create_billing_plan(monthly_price=200_000)
    sub = await create_subscription(plan=plan, status=SubscriptionStatusEnum.TRIALING)
    service = PaymentService(db_session)
    payment = await _activate(service, create_payment, plan)
    await apply_balance_delta(db_session, sub, 200_000, BalanceReasonEnum.TOPUP)
    await db_session.commit()
    with time_machine.travel(HALFWAY, tick=False):
        await service.change_plan(sub.workspace_id, upgraded.id)
        assert sub.credit_balance == 150_000
        with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock):
            if split_refund:
                await _deliver_replayed(service, payment, [_refund(payment, 40_000, "upgrade-partial")])
                assert sub.credit_balance == 150_000
                assert sub.status == SubscriptionStatusEnum.ACTIVE
            await _deliver_replayed(
                service,
                payment,
                [
                    _refund(payment, 60_000 if split_refund else 100_000, "upgrade-full"),
                    _receipt(payment, payment.amount),
                ],
            )
    await db_session.refresh(sub)
    entries = await _adjustment_entries(db_session, payment)
    assert sorted((entry.reason.value, entry.delta_minor) for entry in entries) == sorted(
        [(BalanceReasonEnum.PLAN_CHANGE_CHARGE.value, -50_000), (BalanceReasonEnum.PLAN_CHANGE_REFUND.value, 50_000)]
    )
    assert all(entry.shortfall_minor == 0 for entry in entries)
    assert payment.refunded_amount == 100_000
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == 200_000
    assert sub.status == SubscriptionStatusEnum.CANCELLED
    assert sub.provider_token is None


@pytest.mark.parametrize("wallet_renewal", [False, True])
@pytest.mark.parametrize("upgrade_before_renewal", [False, True])
@time_machine.travel(START, tick=False)
async def test_historical_full_refund_preserves_consumed_upgrade_and_current_service(
    db_session,
    create_payment,
    create_subscription,
    create_billing_plan,
    wallet_renewal,
    upgrade_before_renewal,
):
    plan = await create_billing_plan(monthly_price=100_000)
    current_plan = await create_billing_plan(monthly_price=200_000) if upgrade_before_renewal else plan
    sub = await create_subscription(plan=plan, status=SubscriptionStatusEnum.TRIALING)
    service = PaymentService(db_session)
    original = await _activate(service, create_payment, plan)
    await apply_balance_delta(db_session, sub, 400_000, BalanceReasonEnum.TOPUP)
    await db_session.commit()
    if upgrade_before_renewal:
        with time_machine.travel(HALFWAY, tick=False):
            await service.change_plan(sub.workspace_id, current_plan.id)
        assert sub.credit_balance == 350_000
    with time_machine.travel(NEXT_PERIOD, tick=False):
        current_funding_id = None
        with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock):
            if wallet_renewal:
                await settle_renewal_from_credit(db_session, sub, current_plan, current_plan.monthly_price)
                await db_session.commit()
            else:
                renewal = await create_payment(
                    amount=current_plan.monthly_price,
                    subscription_id=sub.id,
                    plan_id=current_plan.id,
                    service_period_start=NEXT_PERIOD,
                    service_period_end=NEXT_END,
                    provider_transaction_id="current-renewal-payment",
                )
                await _deliver_replayed(service, renewal, [_receipt(renewal, renewal.amount)])
                current_funding_id = renewal.id
        await db_session.refresh(sub)
        assert sub.funding_payment_id == current_funding_id
        assert sub.current_period_start == NEXT_PERIOD
        assert sub.current_period_end == NEXT_END
        with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as notices:
            await _deliver_replayed(service, original, [_refund(original, original.amount, "historical-plan-refund")])
    await db_session.refresh(sub)
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.funding_payment_id == current_funding_id
    assert sub.plan_id == current_plan.id
    assert sub.current_period_start == NEXT_PERIOD
    assert sub.current_period_end == NEXT_END
    assert sub.cancelled_at is None
    assert sub.provider_token == "recurring-card-token"
    notices.assert_not_awaited()
    consumed_upgrade = 50_000 if upgrade_before_renewal else 0
    expected_wallet = 400_000 - consumed_upgrade - (current_plan.monthly_price if wallet_renewal else 0)
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == expected_wallet
    entries = await _adjustment_entries(db_session, original)
    assert sum(entry.delta_minor for entry in entries) == -consumed_upgrade
    assert not any(entry.reason == BalanceReasonEnum.PLAN_CHANGE_REFUND for entry in entries)


@pytest.mark.parametrize("provider", [PaymentProviderEnum.CLOUDPAYMENTS, PaymentProviderEnum.TOCHKA_BUSINESS])
@pytest.mark.parametrize("reserved_credit", [0, 40_000])
@pytest.mark.parametrize(
    "cancel_at_period_end,refund_first",
    [(False, False), (True, False), (False, True)],
    ids=["renewed", "wallet-only", "already-fully-refunded"],
)
@time_machine.travel(NEXT_PERIOD, tick=False)
async def test_renewal_notice_describes_committed_service_not_cash_or_duplicate_delivery(
    db_session,
    create_payment,
    create_subscription,
    create_billing_plan,
    test_user,
    provider,
    reserved_credit,
    cancel_at_period_end,
    refund_first,
):
    plan = await create_billing_plan(monthly_price=100_000)
    sub = await create_subscription(
        plan=plan,
        current_period_start=START,
        current_period_end=NEXT_PERIOD,
        payment_provider=provider,
        cancel_at_period_end=cancel_at_period_end,
    )
    payment = await create_payment(
        amount=100_000 - reserved_credit,
        subscription_id=sub.id,
        plan_id=plan.id,
        service_period_start=NEXT_PERIOD,
        service_period_end=NEXT_END,
        payment_provider=provider,
        provider_transaction_id="renewal-notification",
    )
    if reserved_credit:
        await apply_balance_delta(db_session, sub, reserved_credit, BalanceReasonEnum.TOPUP)
        assert await reserve_renewal_credit(db_session, payment, sub, reserved_credit) == reserved_credit
    await db_session.commit()
    events = [_receipt(payment, payment.amount)]
    if refund_first:
        events.insert(0, _refund(payment, payment.amount, "renewal-already-refunded"))
    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as notices:
        await _deliver_replayed(PaymentService(db_session), payment, events)
    await db_session.refresh(sub)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    unchanged_service = cancel_at_period_end or refund_first
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.current_period_start == (START if unchanged_service else NEXT_PERIOD)
    assert sub.current_period_end == (NEXT_PERIOD if unchanged_service else NEXT_END)
    expected_wallet = 100_000 if cancel_at_period_end else reserved_credit if refund_first else 0
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == expected_wallet
    emitted = [call.kwargs for call in notices.await_args_list]
    expected_events = [] if unchanged_service else [NotificationEventEnum.BILLING_RENEWED.value]
    assert [notice["event"] for notice in emitted] == expected_events
    for notice in emitted:
        assert notice["user_id"] == str(test_user.user.id)
        assert notice["link"] == CONFIG.BILLING_URL
        assert notice["subject"]
        assert notice["body_text"]


@time_machine.travel(START, tick=False)
async def test_wire_zero_amount_confirmation_retains_inferred_amount_marker_after_refund(
    db_session,
    create_payment,
    create_subscription,
    create_billing_plan,
):
    plan = await create_billing_plan(monthly_price=100_000)
    sub = await create_subscription(plan=plan, status=SubscriptionStatusEnum.TRIALING)
    payment = await create_payment(
        amount=100_000,
        plan_id=plan.id,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="wire-inferred-amount",
    )
    service = PaymentService(db_session)
    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock):
        await _deliver_replayed(service, payment, [_receipt(payment, 0)])
        assert sub.status == SubscriptionStatusEnum.ACTIVE
        assert payment.received_amount == 100_000
        assert payment.provider_data["amount_inferred_from_invoice"] is True
        await _deliver_replayed(service, payment, [_refund(payment, 100_000, "inferred-amount-refund")])
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    assert payment.provider_data["amount_inferred_from_invoice"] is True
    assert payment.refunded_amount == payment.received_amount == 100_000
    assert sub.status == SubscriptionStatusEnum.CANCELLED
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == 0


@time_machine.travel(START, tick=False)
async def test_refund_above_later_receipt_preserves_evidence_and_review_without_spending_unrelated_wallet(
    db_session,
    create_payment,
    create_subscription,
):
    sub = await create_subscription()
    await apply_balance_delta(db_session, sub, 30_000, BalanceReasonEnum.TOPUP)
    payment = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="refund-above-receipt",
    )
    service = PaymentService(db_session)
    paid = _receipt(payment, 100_000)
    await _deliver_replayed(service, payment, [_refund(payment, 120_000, "excess-refund"), paid])
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.received_amount == payment.wallet_credit_minor == 100_000
    assert payment.refunded_amount == 120_000
    assert payment.reconciliation_required
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == 30_000
    refunds = list(
        (await db_session.scalars(select(PaymentRefund).where(PaymentRefund.payment_id == payment.id))).all()
    )
    assert [(refund.provider_refund_id, refund.amount_minor) for refund in refunds] == [("excess-refund", 120_000)]
    receipt = (await db_session.scalars(select(PaymentReceipt).where(PaymentReceipt.payment_id == payment.id))).one()
    assert receipt.amount_minor == receipt.recognized_minor == 100_000
    assert receipt.resolved_at is not None
    assert await has_unsettled_financial_rows(db_session, payment.workspace_id)
    entries_before = list(
        (
            await db_session.execute(
                select(BalanceEntry.id, BalanceEntry.delta_minor, BalanceEntry.shortfall_minor)
                .where(BalanceEntry.detail["payment_id"].astext == str(payment.id))
                .order_by(BalanceEntry.id)
            )
        ).all()
    )
    assert sorted((entry.delta_minor, entry.shortfall_minor) for entry in entries_before) == [
        (-100_000, 0),
        (100_000, 0),
    ]

    extra = replace(paid, amount=40_000, metadata={"provider_receipt_id": "separate-extra-receipt"})
    await _deliver_replayed(service, payment, [extra])
    review = (
        await db_session.scalars(
            select(PaymentReceipt).where(
                PaymentReceipt.payment_id == payment.id,
                PaymentReceipt.provider_receipt_id == "separate-extra-receipt",
            )
        )
    ).one()
    assert review.amount_minor == 40_000 and review.recognized_minor == 0 and review.resolved_at is None
    await resolve_receipt_review(db_session, review.id, "bank-case-extra-receipt", START)
    await db_session.commit()
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    assert review.resolved_at == START and review.resolution_reference == "bank-case-extra-receipt"
    assert review.recognized_minor == 0
    assert payment.received_amount == payment.wallet_credit_minor == 100_000
    assert payment.refunded_amount == 120_000 and payment.reconciliation_required
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == 30_000
    assert await has_unsettled_financial_rows(db_session, payment.workspace_id)
    entries_after = list(
        (
            await db_session.execute(
                select(BalanceEntry.id, BalanceEntry.delta_minor, BalanceEntry.shortfall_minor)
                .where(BalanceEntry.detail["payment_id"].astext == str(payment.id))
                .order_by(BalanceEntry.id)
            )
        ).all()
    )
    assert entries_after == entries_before


async def test_a_refund_webhook_without_a_provider_id_is_flagged_not_raised(
    db_session,
    create_payment,
    create_subscription,
    create_billing_plan,
):
    plan = await create_billing_plan(monthly_price=100_000)
    await create_subscription(plan=plan, status=SubscriptionStatusEnum.TRIALING)
    payment = await create_payment(
        amount=100_000,
        plan_id=plan.id,
        provider_transaction_id="refund-without-id",
    )
    service = PaymentService(db_session)
    await service.process_payment_webhook(_receipt(payment, payment.amount), payment.payment_provider)

    await service.process_payment_webhook(_refund(payment, 100_000, ""), payment.payment_provider)

    await db_session.refresh(payment)
    assert payment.reconciliation_required is True
    assert payment.provider_data["reconcile_reason"] == REFUND_WITHOUT_ID_REASON
    assert payment.refunded_amount == 0
