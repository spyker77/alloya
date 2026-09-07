from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from src.enums.billing import (
    BalanceReasonEnum,
    BillingIntervalEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import CurrencyEnum
from src.infrastructure.payments.base import WebhookEvent, WebhookEventType
from src.models.balance_entry import BalanceEntry
from src.models.billing import Payment, PaymentReceipt
from src.services.payment import PaymentService
from src.services.payment_receipts import observe_bank_receipt, resolve_receipt_review
from src.utils.time_utils import utcnow


def bank_receipt(payment: Payment, receipt_id: str, amount: int, currency: CurrencyEnum) -> WebhookEvent:
    return WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id=payment.provider_transaction_id,
        amount=amount,
        currency=currency.value,
        metadata={"provider_receipt_id": receipt_id},
    )


async def test_unique_bank_receipt_replay_credits_the_wallet_once(db_session, create_payment, create_subscription):
    sub = await create_subscription(credit_balance=30_000)
    payment = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="receipt-order",
    )
    event = bank_receipt(payment, "bank-receipt-1", 100_000, CurrencyEnum.RUB)
    service = PaymentService(db_session)
    await service.process_payment_webhook(event, payment.payment_provider, skip_cross_check=True)
    paid_at = payment.paid_at
    await service.process_payment_webhook(event, payment.payment_provider, skip_cross_check=True)
    await db_session.refresh(payment)
    await db_session.refresh(sub)

    receipts = list(
        (await db_session.execute(select(PaymentReceipt).where(PaymentReceipt.payment_id == payment.id))).scalars()
    )
    assert len(receipts) == 1
    assert receipts[0].amount_minor == receipts[0].recognized_minor == 100_000
    assert receipts[0].resolved_at is not None
    assert sub.credit_balance == 130_000
    assert payment.received_amount == payment.wallet_credit_minor == 100_000
    assert payment.paid_at == paid_at
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert not payment.reconciliation_required
    wallet_credits = list(
        (
            await db_session.execute(
                select(BalanceEntry).where(
                    BalanceEntry.workspace_id == payment.workspace_id,
                    BalanceEntry.reason == BalanceReasonEnum.TOPUP,
                    BalanceEntry.detail["payment_id"].astext == str(payment.id),
                )
            )
        ).scalars()
    )
    assert [entry.delta_minor for entry in wallet_credits] == [100_000]


@pytest.mark.parametrize("extra_amount", [40_000, 100_000])
async def test_additional_physical_receipt_is_retained_for_review_without_free_wallet_credit(
    db_session,
    create_payment,
    create_subscription,
    extra_amount,
):
    sub = await create_subscription(credit_balance=30_000)
    payment = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="extra-receipt-order",
    )
    service = PaymentService(db_session)
    first = bank_receipt(payment, "bank-first", 100_000, CurrencyEnum.RUB)
    extra = bank_receipt(payment, "bank-extra", extra_amount, CurrencyEnum.RUB)
    await service.process_payment_webhook(first, payment.payment_provider, skip_cross_check=True)
    paid_at = payment.paid_at
    await service.process_payment_webhook(extra, payment.payment_provider, skip_cross_check=True)
    await service.process_payment_webhook(extra, payment.payment_provider, skip_cross_check=True)
    await db_session.refresh(payment)
    await db_session.refresh(sub)

    receipts = list(
        (await db_session.execute(select(PaymentReceipt).where(PaymentReceipt.payment_id == payment.id))).scalars()
    )
    assert len(receipts) == 2
    assert sum(receipt.amount_minor for receipt in receipts) == 100_000 + extra_amount
    review = next(receipt for receipt in receipts if receipt.provider_receipt_id == "bank-extra")
    assert review.amount_minor == extra_amount
    assert review.recognized_minor == 0
    assert review.resolved_at is None and review.resolution_reference is None
    assert payment.reconciliation_required
    assert payment.received_amount == payment.wallet_credit_minor == 100_000
    assert payment.paid_at == paid_at and payment.status == PaymentStatusEnum.SUCCEEDED
    assert sub.credit_balance == 130_000


@pytest.mark.parametrize("collision", ["payment", "amount", "currency"])
async def test_a_bank_receipt_identity_cannot_be_rebound_to_different_money(
    db_session,
    create_payment,
    create_subscription,
    collision,
):
    sub = await create_subscription(credit_balance=0)
    first = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="collision-first-order",
    )
    other = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="collision-other-order",
    )
    service = PaymentService(db_session)
    event = bank_receipt(first, "same-physical-receipt", 100_000, CurrencyEnum.RUB)
    await service.process_payment_webhook(event, first.payment_provider, skip_cross_check=True)
    conflicting = replace(
        event,
        provider_transaction_id=other.provider_transaction_id
        if collision == "payment"
        else event.provider_transaction_id,
        amount=100_001 if collision == "amount" else event.amount,
        currency=CurrencyEnum.USD.value if collision == "currency" else event.currency,
    )
    with pytest.raises(ValueError, match="conflicting_bank_receipt_identity"):
        await service.process_payment_webhook(conflicting, first.payment_provider, skip_cross_check=True)

    await db_session.refresh(sub)
    await db_session.refresh(first)
    await db_session.refresh(other)
    receipt = (
        await db_session.execute(
            select(PaymentReceipt).where(
                PaymentReceipt.provider_receipt_id == "same-physical-receipt",
                PaymentReceipt.payment_provider == first.payment_provider,
            )
        )
    ).scalar_one()
    assert receipt.payment_id == first.id
    assert receipt.amount_minor == receipt.recognized_minor == 100_000
    assert receipt.currency == CurrencyEnum.RUB
    assert sub.credit_balance == 100_000
    assert first.received_amount == 100_000 and first.status == PaymentStatusEnum.SUCCEEDED
    assert other.received_amount is None and other.status == PaymentStatusEnum.PENDING


async def test_bank_receipt_identity_is_namespaced_by_provider(db_session, create_payment):
    payment_ids = set()
    for provider in (PaymentProviderEnum.TOCHKA_BUSINESS, PaymentProviderEnum.TBANK_BUSINESS):
        payment = await create_payment(
            amount=100_000,
            payment_provider=provider,
            provider_transaction_id="provider-order",
        )
        receipt, replay = await observe_bank_receipt(
            db_session,
            payment,
            bank_receipt(payment, "shared-bank-id", 100_000, CurrencyEnum.RUB),
        )
        assert receipt is not None and not replay
        payment_ids.add(payment.id)
    await db_session.flush()
    receipts = list(
        (
            await db_session.execute(
                select(PaymentReceipt).where(
                    PaymentReceipt.payment_id.in_(payment_ids),
                )
            )
        ).scalars()
    )
    assert len(receipts) == 2
    assert {receipt.payment_id for receipt in receipts} == payment_ids
    assert {receipt.payment_provider for receipt in receipts} == {
        PaymentProviderEnum.TOCHKA_BUSINESS,
        PaymentProviderEnum.TBANK_BUSINESS,
    }


async def test_unmatched_bank_traffic_never_credits_a_product_payment(
    db_session,
    create_payment,
    create_subscription,
):
    sub = await create_subscription(credit_balance=30_000)
    payment = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="known-product-order",
    )
    event = replace(
        bank_receipt(payment, "unmatched-bank-receipt", 100_000, CurrencyEnum.RUB),
        provider_transaction_id="not-a-product-order",
    )
    await PaymentService(db_session).process_payment_webhook(event, payment.payment_provider, skip_cross_check=True)
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    assert sub.credit_balance == 30_000
    assert payment.status == PaymentStatusEnum.PENDING
    assert payment.received_amount is None and payment.wallet_credit_minor == 0
    assert (
        await db_session.execute(
            select(PaymentReceipt.id).where(
                PaymentReceipt.provider_receipt_id == "unmatched-bank-receipt",
            )
        )
    ).first() is None


async def test_known_bank_receipt_retargeted_to_unknown_invoice_is_a_conflict(
    db_session,
    create_payment,
    create_subscription,
):
    sub = await create_subscription(credit_balance=0)
    payment = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="original-product-order",
    )
    service = PaymentService(db_session)
    event = bank_receipt(payment, "retargeted-known-receipt", 100_000, CurrencyEnum.RUB)
    await service.process_payment_webhook(event, payment.payment_provider, skip_cross_check=True)
    with pytest.raises(ValueError, match="conflicting_bank_receipt_identity"):
        await service.process_payment_webhook(
            replace(event, provider_transaction_id="unknown-invoice"),
            payment.payment_provider,
            skip_cross_check=True,
        )
    await db_session.refresh(sub)
    receipt = (
        await db_session.execute(select(PaymentReceipt).where(PaymentReceipt.payment_id == payment.id))
    ).scalar_one()
    assert receipt.provider_receipt_id == "retargeted-known-receipt"
    assert receipt.amount_minor == receipt.recognized_minor == sub.credit_balance == 100_000


@pytest.mark.parametrize("physical_first", [False, True])
@pytest.mark.parametrize("funds_service", [False, True])
async def test_invoice_aggregate_and_its_physical_receipt_converge_in_both_orders(
    db_session,
    create_payment,
    create_subscription,
    test_billing_plan,
    physical_first,
    funds_service,
):
    sub = await create_subscription(
        credit_balance=30_000,
        status=SubscriptionStatusEnum.TRIALING if funds_service else SubscriptionStatusEnum.ACTIVE,
    )
    amount = test_billing_plan.monthly_price if funds_service else 100_000
    payment = await create_payment(
        amount=amount,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="aggregate-order",
        plan_id=test_billing_plan.id if funds_service else None,
        billing_interval=BillingIntervalEnum.MONTHLY if funds_service else None,
    )
    physical = bank_receipt(payment, "aggregate-physical", amount, CurrencyEnum.RUB)
    aggregate = replace(physical, amount=0, metadata={})
    service = PaymentService(db_session)
    for event in (physical, aggregate) if physical_first else (aggregate, physical):
        await service.process_payment_webhook(event, payment.payment_provider, skip_cross_check=True)
        await service.process_payment_webhook(event, payment.payment_provider, skip_cross_check=True)
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    receipt = (
        await db_session.execute(select(PaymentReceipt).where(PaymentReceipt.payment_id == payment.id))
    ).scalar_one()
    assert receipt.amount_minor == receipt.recognized_minor == amount
    assert receipt.resolved_at is not None
    assert not payment.reconciliation_required
    assert payment.received_amount == amount
    assert payment.wallet_credit_minor == (0 if funds_service else amount)
    assert sub.credit_balance == 30_000 + (0 if funds_service else amount)
    if funds_service:
        assert sub.funding_payment_id == payment.id
        assert payment.service_period_start == sub.current_period_start
        assert payment.service_period_end == sub.current_period_end


@pytest.mark.parametrize("physical_amounts,recognized", [([40_000, 60_000], [40_000, 60_000]), ([150_000], [100_000])])
async def test_physical_receipts_can_explain_but_not_enlarge_an_already_settled_invoice_aggregate(
    db_session,
    create_payment,
    create_subscription,
    physical_amounts,
    recognized,
):
    sub = await create_subscription(credit_balance=0)
    payment = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="aggregate-allocation-order",
    )
    service = PaymentService(db_session)
    aggregate = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id=payment.provider_transaction_id,
        amount=0,
        currency=CurrencyEnum.RUB.value,
    )
    await service.process_payment_webhook(aggregate, payment.payment_provider, skip_cross_check=True)
    for index, amount in enumerate(physical_amounts):
        event = bank_receipt(payment, f"aggregate-part-{index}", amount, CurrencyEnum.RUB)
        await service.process_payment_webhook(event, payment.payment_provider, skip_cross_check=True)
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    receipts = list(
        (
            await db_session.execute(
                select(PaymentReceipt)
                .where(
                    PaymentReceipt.payment_id == payment.id,
                )
                .order_by(PaymentReceipt.provider_receipt_id)
            )
        ).scalars()
    )
    assert [receipt.amount_minor for receipt in receipts] == physical_amounts
    assert [receipt.recognized_minor for receipt in receipts] == recognized
    assert [receipt.resolved_at is None for receipt in receipts] == [
        a != r for a, r in zip(physical_amounts, recognized, strict=True)
    ]
    assert payment.reconciliation_required is (sum(physical_amounts) > 100_000)
    assert payment.received_amount == payment.wallet_credit_minor == sub.credit_balance == 100_000


async def test_wrong_currency_receipt_is_preserved_without_crediting_or_resolving_it(
    db_session,
    create_payment,
    create_subscription,
):
    sub = await create_subscription(credit_balance=30_000)
    payment = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="foreign-currency-order",
    )
    event = bank_receipt(payment, "foreign-currency-receipt", 100_000, CurrencyEnum.USD)
    service = PaymentService(db_session)
    await service.process_payment_webhook(event, payment.payment_provider, skip_cross_check=True)
    await service.process_payment_webhook(event, payment.payment_provider, skip_cross_check=True)
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    receipt = (
        await db_session.execute(select(PaymentReceipt).where(PaymentReceipt.payment_id == payment.id))
    ).scalar_one()
    assert receipt.currency == CurrencyEnum.USD and receipt.amount_minor == 100_000
    assert receipt.recognized_minor == 0 and receipt.resolved_at is None
    assert payment.reconciliation_required and payment.status == PaymentStatusEnum.PENDING
    assert payment.received_amount is None and payment.wallet_credit_minor == 0
    assert sub.credit_balance == 30_000


async def test_physical_bank_receipt_does_not_need_the_invoice_status_to_agree(
    db_session,
    create_payment,
    create_subscription,
    patch_wire_provider,
):
    patch_wire_provider(PaymentProviderEnum.TOCHKA_BUSINESS, {"Data": {"paymentStatus": "payment_expired"}})
    sub = await create_subscription(credit_balance=0)
    payment = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="physical-bank-proof-order",
    )
    event = bank_receipt(payment, "physical-bank-proof", 40_000, CurrencyEnum.RUB)
    await PaymentService(db_session).process_payment_webhook(event, payment.payment_provider)
    await db_session.refresh(sub)
    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.SUCCEEDED and payment.received_amount == 40_000
    assert sub.credit_balance == 40_000


async def test_resolving_receipt_reviews_moves_no_money_and_preserves_other_open_reviews(
    db_session,
    create_payment,
    create_subscription,
):
    sub = await create_subscription(credit_balance=30_000)
    payment = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="review-order",
    )
    service = PaymentService(db_session)
    for receipt_id, amount in ("funded", 100_000), ("extra-one", 40_000), ("extra-two", 50_000):
        await service.process_payment_webhook(
            bank_receipt(payment, receipt_id, amount, CurrencyEnum.RUB),
            payment.payment_provider,
            skip_cross_check=True,
        )
    money_before = (
        payment.amount,
        payment.received_amount,
        payment.wallet_credit_minor,
        payment.refunded_amount,
        payment.paid_at,
    )
    ledger_before = (
        await db_session.execute(
            select(func.count(BalanceEntry.id), func.sum(BalanceEntry.delta_minor)).where(
                BalanceEntry.workspace_id == payment.workspace_id,
            )
        )
    ).one()
    reviews = list(
        (
            await db_session.execute(
                select(PaymentReceipt)
                .where(
                    PaymentReceipt.payment_id == payment.id,
                    PaymentReceipt.resolved_at.is_(None),
                )
                .order_by(PaymentReceipt.provider_receipt_id)
            )
        ).scalars()
    )
    assert len(reviews) == 2 and payment.reconciliation_required
    resolved_at = utcnow()
    await resolve_receipt_review(db_session, reviews[0].id, " bank-case-one ", resolved_at)
    await db_session.commit()
    assert payment.reconciliation_required
    assert reviews[0].resolution_reference == "bank-case-one" and reviews[0].resolved_at == resolved_at
    await resolve_receipt_review(db_session, reviews[0].id, "different-reference", resolved_at + timedelta(days=1))
    assert reviews[0].resolution_reference == "bank-case-one" and reviews[0].resolved_at == resolved_at
    await resolve_receipt_review(db_session, reviews[1].id, "bank-case-two", resolved_at)
    await db_session.commit()
    await db_session.refresh(payment)
    await db_session.refresh(sub)
    assert not payment.reconciliation_required
    assert all(receipt.recognized_minor == 0 for receipt in reviews)
    assert sub.credit_balance == 130_000
    assert (
        payment.amount,
        payment.received_amount,
        payment.wallet_credit_minor,
        payment.refunded_amount,
        payment.paid_at,
    ) == money_before
    ledger_after = (
        await db_session.execute(
            select(func.count(BalanceEntry.id), func.sum(BalanceEntry.delta_minor)).where(
                BalanceEntry.workspace_id == payment.workspace_id,
            )
        )
    ).one()
    assert ledger_after == ledger_before


@pytest.mark.parametrize("reference", ["", " ", "\n"])
async def test_receipt_review_requires_an_evidence_reference(db_session, create_payment, reference):
    payment = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        reconciliation_required=True,
    )
    receipt = PaymentReceipt(
        payment_id=payment.id,
        payment_provider=payment.payment_provider,
        provider_receipt_id="reference-required",
        amount_minor=40_000,
        recognized_minor=0,
        currency=CurrencyEnum.RUB,
    )
    db_session.add(receipt)
    await db_session.flush()
    with pytest.raises(ValueError, match="receipt_resolution_reference_required"):
        await resolve_receipt_review(db_session, receipt.id, reference, utcnow())
    await db_session.refresh(receipt)
    assert receipt.resolved_at is None and receipt.resolution_reference is None
    assert payment.reconciliation_required


async def test_stale_receipt_identity_cannot_overwrite_an_earlier_resolution(db_session, create_payment):
    payment = await create_payment(
        amount=100_000,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        reconciliation_required=True,
    )
    receipt = PaymentReceipt(
        payment_id=payment.id,
        payment_provider=payment.payment_provider,
        provider_receipt_id="stale-resolution",
        amount_minor=40_000,
        recognized_minor=0,
        currency=CurrencyEnum.RUB,
    )
    db_session.add(receipt)
    await db_session.commit()
    await db_session.refresh(receipt)
    first_resolution = utcnow()
    await db_session.execute(
        update(PaymentReceipt)
        .where(PaymentReceipt.id == receipt.id)
        .values(
            resolved_at=first_resolution,
            resolution_reference="first-resolver",
        )
        .execution_options(synchronize_session=False)
    )
    await db_session.commit()
    assert receipt.resolved_at is None and receipt.resolution_reference is None
    stored_resolution = (
        await db_session.execute(
            select(PaymentReceipt.resolved_at, PaymentReceipt.resolution_reference).where(
                PaymentReceipt.id == receipt.id,
            )
        )
    ).one()
    assert stored_resolution == (first_resolution, "first-resolver")

    await resolve_receipt_review(db_session, receipt.id, "stale-second-resolver", first_resolution + timedelta(days=1))
    await db_session.commit()
    await db_session.refresh(receipt)
    assert receipt.resolved_at == first_resolution
    assert receipt.resolution_reference == "first-resolver"
