import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.sql.dml import Insert

from src.enums.billing import (
    BalanceReasonEnum,
    CostCategoryEnum,
    PaymentChannelEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import CurrencyEnum
from src.infrastructure.db import async_session_maker
from src.infrastructure.payments.base import WebhookEvent, WebhookEventType
from src.infrastructure.payments.tbank_business import TBankBusinessProvider, invoice_status_to_event
from src.models.balance_entry import BalanceEntry
from src.models.billing import Invoice, Payment, PaymentReceipt, PaymentRefund, Subscription
from src.models.cost_event import CostEvent
from src.services.billing import CallUsage, settle_call_usage
from src.services.ledger import apply_balance_delta, ledger_balance
from src.services.payment import PaymentService
from src.utils.billing_dates import next_billing_date


@pytest.mark.parametrize("payment_first", [False, True], ids=["call-first", "payment-first"])
async def test_call_settlement_and_payment_commit_without_deadlock(committed_billing_world, monkeypatch, payment_first):
    world = committed_billing_world
    async with async_session_maker() as db:
        await db.execute(
            update(Subscription)
            .where(Subscription.id == world.subscription_id)
            .values(cycle_bundle_seconds_used=59_700)
        )
        payment = Payment(
            workspace_id=world.workspace_id,
            amount=100_000,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.PENDING,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            provider_transaction_id=f"call-race-{uuid4()}",
        )
        db.add(payment)
        await db.commit()
        payment_id = payment.id
        transaction_id = payment.provider_transaction_id
    call_id = await world.add_completed_call(duration=600)
    usage = CallUsage(world.workspace_id, call_id, 600)
    receipt_id = f"receipt-{payment_id}"
    event = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id=transaction_id,
        amount=100_000,
        currency=CurrencyEnum.RUB.value,
        metadata={"provider_receipt_id": receipt_id},
    )
    reached = asyncio.Event()
    release = asyncio.Event()
    monkeypatch.setattr("src.services.payment_settlement.on_payment_credited", AsyncMock())
    monkeypatch.setattr("src.services.payment_settlement.publish_phone_statuses", AsyncMock())

    async with async_session_maker() as call_db, async_session_maker() as payment_db:
        call_pid = await call_db.scalar(select(func.pg_backend_pid()))
        payment_pid = await payment_db.scalar(select(func.pg_backend_pid()))
        assert call_pid != payment_pid
        execute = call_db.execute

        async def pause_before_charge(statement, *args, **kwargs):
            if not payment_first and isinstance(statement, Insert) and statement.table.name == CostEvent.__tablename__:
                reached.set()
                await release.wait()
            return await execute(statement, *args, **kwargs)

        async def pause_before_credit(db, subscription, delta_minor, reason, detail):
            if payment_first:
                reached.set()
                await release.wait()
            return await apply_balance_delta(db, subscription, delta_minor, reason, detail)

        @asynccontextmanager
        async def call_context():
            yield call_db

        monkeypatch.setattr(call_db, "execute", pause_before_charge)
        monkeypatch.setattr("src.services.billing.db_context", call_context)
        monkeypatch.setattr("src.services.payment_settlement.apply_balance_delta", pause_before_credit)

        async def settle_payment():
            await PaymentService(payment_db).process_payment_webhook(
                event,
                PaymentProviderEnum.TOCHKA_BUSINESS,
                skip_cross_check=True,
            )

        first = asyncio.create_task(settle_payment() if payment_first else settle_call_usage(usage))
        tasks = [first]
        try:
            await asyncio.wait_for(reached.wait(), timeout=5)
            second = asyncio.create_task(settle_call_usage(usage) if payment_first else settle_payment())
            tasks.append(second)
            observer = payment_db if payment_first else call_db
            blocked_pid = call_pid if payment_first else payment_pid
            owner_pid = payment_pid if payment_first else call_pid
            async with asyncio.timeout(5):
                while True:
                    blockers = await observer.scalar(select(func.pg_blocking_pids(blocked_pid)))
                    if owner_pid in blockers:
                        break
                    if second.done():
                        await second
                        pytest.fail("The competing financial transaction never waited for the first")
                    await asyncio.sleep(0)
            release.set()
            results = await asyncio.wait_for(asyncio.gather(*tasks), timeout=10)
            assert results == ([None, 6_000] if payment_first else [6_000, None])
        finally:
            release.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async with async_session_maker() as db:
        subscription = await db.get(Subscription, world.subscription_id)
        payment = await db.get(Payment, payment_id)
        receipt = (await db.scalars(select(PaymentReceipt).where(PaymentReceipt.payment_id == payment_id))).one()
        charge = (
            await db.scalars(
                select(CostEvent).where(
                    CostEvent.call_id == call_id,
                    CostEvent.category == CostCategoryEnum.CUSTOMER_CALL_CHARGE.value,
                )
            )
        ).one()
        entries = list(
            (
                await db.scalars(
                    select(BalanceEntry).where(
                        BalanceEntry.subscription_id == world.subscription_id,
                        BalanceEntry.reason == BalanceReasonEnum.CALL_CHARGE,
                    )
                )
            ).all()
        )
        assert subscription.credit_balance == await ledger_balance(db, world.subscription_id) == 10_094_000
        assert subscription.cycle_bundle_seconds_used == 60_000
        assert subscription.cycle_debit_minor == 6_000
        assert payment.status == PaymentStatusEnum.SUCCEEDED
        assert payment.received_amount == payment.wallet_credit_minor == 100_000
        assert not payment.reconciliation_required
        assert receipt.provider_receipt_id == receipt_id
        assert receipt.recognized_minor == receipt.amount_minor == 100_000
        assert receipt.resolved_at is not None
        assert charge.amount_minor == 6_000
        assert charge.detail["bundle_seconds"] == charge.detail["billable_seconds"] == 300
        assert len(entries) == 1
        assert entries[0].delta_minor == -6_000


@pytest.mark.parametrize(
    ("mutation", "wallet_delta", "grants_service"),
    [("wallet", 10_000, True), ("cancel", 990_000, False), ("refund", 0, False)],
)
async def test_bank_poll_releases_financial_locks_and_adopts_committed_changes(
    committed_billing_world,
    monkeypatch,
    mutation,
    wallet_delta,
    grants_service,
):
    world = committed_billing_world
    transaction_id = f"poll-race-{uuid4()}"
    refund_id = f"refund-{transaction_id}"
    async with async_session_maker() as db:
        subscription = await db.get(Subscription, world.subscription_id)
        original_start = subscription.current_period_start
        original_end = subscription.current_period_end
        renewal_end = next_billing_date(subscription.billing_anchor_day, original_end, subscription.billing_interval)
        payment = Payment(
            workspace_id=world.workspace_id,
            subscription_id=world.subscription_id,
            plan_id=world.plan_id,
            billing_interval=subscription.billing_interval,
            service_period_start=original_end,
            service_period_end=renewal_end,
            amount=990_000,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.PENDING,
            payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
            provider_transaction_id=transaction_id,
            provider_data={"channel": PaymentChannelEnum.INVOICE, "invoice_id": transaction_id},
        )
        db.add(payment)
        await db.commit()
        payment_id = payment.id

    polling = asyncio.Event()
    release = asyncio.Event()
    poll_count = 0

    async def pending_bank_reply(provider, document_id):
        nonlocal poll_count
        poll_count += 1
        assert document_id == transaction_id
        polling.set()
        await release.wait()
        return invoice_status_to_event("PAID", document_id)

    monkeypatch.setattr(TBankBusinessProvider, "get_invoice_status", pending_bank_reply)
    monkeypatch.setattr("src.services.payment_settlement.on_payment_credited", AsyncMock())
    monkeypatch.setattr("src.services.payment_settlement.publish_phone_statuses", AsyncMock())
    monkeypatch.setattr("src.services.payment_plan_change.publish_phone_statuses", AsyncMock())
    event = invoice_status_to_event("PAID", transaction_id)

    async with async_session_maker() as payment_db, async_session_maker() as mutation_db:
        payment_pid = await payment_db.scalar(select(func.pg_backend_pid()))
        mutation_pid = await mutation_db.scalar(select(func.pg_backend_pid()))
        assert payment_pid != mutation_pid
        service = PaymentService(payment_db)
        settlement = asyncio.create_task(service.process_payment_webhook(event, PaymentProviderEnum.TBANK_BUSINESS))

        async def mutate_finances():
            if mutation == "wallet":
                subscription = await mutation_db.get(Subscription, world.subscription_id)
                await apply_balance_delta(mutation_db, subscription, 10_000, BalanceReasonEnum.TOPUP, None)
                await mutation_db.commit()
            elif mutation == "cancel":
                subscription = await PaymentService(mutation_db).cancel_subscription(world.workspace_id)
                assert subscription.cancel_at_period_end
            else:
                payment = await PaymentService(mutation_db).record_refund(
                    PaymentProviderEnum.TBANK_BUSINESS,
                    transaction_id,
                    990_000,
                    refund_id,
                )
                assert payment.refunded_amount == 990_000

        try:
            await asyncio.wait_for(polling.wait(), timeout=5)
            await asyncio.wait_for(mutate_finances(), timeout=5)
            assert not settlement.done()
            release.set()
            await asyncio.wait_for(settlement, timeout=10)
            await service.process_payment_webhook(event, PaymentProviderEnum.TBANK_BUSINESS)
        finally:
            release.set()
            settlement.cancel()
            await asyncio.gather(settlement, return_exceptions=True)

    assert poll_count == 1
    async with async_session_maker() as db:
        subscription = await db.get(Subscription, world.subscription_id)
        payment = await db.get(Payment, payment_id)
        invoices = list((await db.scalars(select(Invoice).where(Invoice.payment_id == payment_id))).all())
        refunds = list((await db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id == payment_id))).all())
        assert (
            subscription.credit_balance == await ledger_balance(db, world.subscription_id) == 10_000_000 + wallet_delta
        )
        assert subscription.status == SubscriptionStatusEnum.ACTIVE
        assert subscription.cancel_at_period_end == (mutation == "cancel")
        assert subscription.current_period_start == (original_end if grants_service else original_start)
        assert subscription.current_period_end == (renewal_end if grants_service else original_end)
        assert subscription.funding_payment_id == (payment_id if grants_service else None)
        assert payment.status == PaymentStatusEnum.SUCCEEDED
        assert payment.received_amount == 990_000
        assert payment.wallet_credit_minor == (0 if grants_service else 990_000)
        assert payment.refunded_amount == (990_000 if mutation == "refund" else 0)
        assert not payment.reconciliation_required
        assert len(invoices) == int(grants_service)
        assert len(refunds) == int(mutation == "refund")
        if refunds:
            assert refunds[0].provider_refund_id == refund_id
            assert refunds[0].amount_minor == 990_000
