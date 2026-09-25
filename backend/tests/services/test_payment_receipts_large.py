import pytest
from sqlalchemy import select

from src.enums.billing import BalanceReasonEnum, PaymentProviderEnum, PaymentStatusEnum
from src.infrastructure.payments.base import WebhookEvent
from src.infrastructure.payments.tochka_business import _wire_payment_event
from src.models.balance_entry import BalanceEntry
from src.models.billing import Payment, PaymentReceipt, PaymentRefund
from src.services.ledger import apply_balance_delta, ledger_balance
from src.services.payment import PaymentService


def _incoming_cash(payment: Payment, amount_minor: int, receipt_id: str) -> WebhookEvent:
    event = _wire_payment_event(
        {
            "purpose": f"Оплата по счёту № {payment.provider_transaction_id}",
            "paymentId": receipt_id,
            "SideRecipient": {
                "amount": f"{amount_minor // 100}.{amount_minor % 100:02d}",
                "currency": payment.currency.value,
            },
        }
    )
    assert event is not None
    assert event.amount == amount_minor
    return event


@pytest.mark.parametrize("received", [2**31 - 1, 2**31, 2**31 + 1])
async def test_large_first_receipt_and_cumulative_refund_preserve_exact_cash(
    db_session,
    create_subscription,
    create_payment,
    received,
):
    sub = await create_subscription()
    await apply_balance_delta(db_session, sub, 17, BalanceReasonEnum.TOPUP)
    payment = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="1000000000101",
    )
    service = PaymentService(db_session)
    event = _incoming_cash(payment, received, f"large-first-{payment.id}")
    for _ in range(2):
        await service.process_payment_webhook(event, payment.payment_provider)
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.amount == 100_000
    assert payment.received_amount == payment.wallet_credit_minor == received
    assert not payment.reconciliation_required
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == received + 17
    receipt = (await db_session.scalars(select(PaymentReceipt).where(PaymentReceipt.payment_id == payment.id))).one()
    assert receipt.amount_minor == receipt.recognized_minor == received
    assert receipt.resolved_at is not None

    for refund_id, amount in (("large-partial", received - 1), ("large-remainder", 1)):
        for _ in range(2):
            await service.record_refund(payment.payment_provider, payment.provider_transaction_id, amount, refund_id)
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    refunds = (await db_session.scalars(select(PaymentRefund).where(PaymentRefund.payment_id == payment.id))).all()
    assert sorted(row.amount_minor for row in refunds) == [1, received - 1]
    assert payment.refunded_amount == payment.received_amount == received
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == 17
    entries = (await db_session.scalars(select(BalanceEntry).where(BalanceEntry.subscription_id == sub.id))).all()
    assert sorted(row.delta_minor for row in entries) == [1 - received, -1, 17, received]
    assert all(row.shortfall_minor == 0 and row.currency == payment.currency for row in entries)


@pytest.mark.parametrize("additional", [2**31, 2**31 + 1])
async def test_large_additional_cash_is_retained_for_review_not_recredited_or_lost_on_refund(
    db_session,
    create_subscription,
    create_payment,
    additional,
):
    sub = await create_subscription()
    payment = await create_payment(
        amount=50_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="1000000000102",
    )
    service = PaymentService(db_session)
    first = _incoming_cash(payment, 50_000, f"first-{payment.id}")
    extra = _incoming_cash(payment, additional, f"additional-{payment.id}")
    for event in (first, extra, extra, first):
        await service.process_payment_webhook(event, payment.payment_provider)
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.received_amount == payment.wallet_credit_minor == 50_000
    assert payment.reconciliation_required
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == 50_000
    receipts = (await db_session.scalars(select(PaymentReceipt).where(PaymentReceipt.payment_id == payment.id))).all()
    assert len(receipts) == 2
    recognized = next(row for row in receipts if row.provider_receipt_id == first.metadata["provider_receipt_id"])
    unresolved = next(row for row in receipts if row.provider_receipt_id == extra.metadata["provider_receipt_id"])
    assert recognized.amount_minor == recognized.recognized_minor == 50_000
    assert recognized.resolved_at is not None
    assert unresolved.amount_minor == additional
    assert unresolved.recognized_minor == 0
    assert unresolved.resolved_at is None

    for _ in range(2):
        await service.record_refund(payment.payment_provider, payment.provider_transaction_id, 50_000, "funded-refund")
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    await db_session.refresh(unresolved)
    assert payment.refunded_amount == 50_000
    assert payment.reconciliation_required
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == 0
    assert unresolved.amount_minor == additional
    assert unresolved.recognized_minor == 0
    assert unresolved.resolved_at is None


async def test_individually_int32_receipts_share_a_larger_wallet_without_losing_refund_isolation(
    db_session,
    create_subscription,
    create_payment,
):
    sub = await create_subscription()
    service = PaymentService(db_session)
    payments = []
    for index, received in enumerate((2**30 + 1, 2**30 + 2)):
        payment = await create_payment(
            amount=100_000,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            provider_transaction_id=f"100000000010{index + 3}",
        )
        event = _incoming_cash(payment, received, f"pooled-{payment.id}")
        await service.process_payment_webhook(event, payment.payment_provider)
        payments.append(payment)
    await db_session.refresh(sub)
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == 2**31 + 3
    first, second = payments
    for _ in range(2):
        await service.record_refund(first.payment_provider, first.provider_transaction_id, 2**30 + 1, "first-only")
    await db_session.refresh(sub)
    await db_session.refresh(second)
    assert sub.credit_balance == await ledger_balance(db_session, sub.id) == 2**30 + 2
    assert second.received_amount == second.wallet_credit_minor == 2**30 + 2
    assert second.refunded_amount == 0
