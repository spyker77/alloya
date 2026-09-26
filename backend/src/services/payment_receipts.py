from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, case, cast, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.billing import PaymentStatusEnum
from src.enums.common import CurrencyEnum
from src.infrastructure.payments.base import WIRE_PROVIDERS, WebhookEvent
from src.models.billing import Payment, PaymentReceipt
from src.services.financial_lock import lock_payment
from src.services.payment_metadata import RENTAL_COMPENSATION_PENDING_KEY, awaiting_payment_review
from src.utils.time_utils import utcnow


def received_amount(payment: Payment) -> int:
    if payment.received_amount is not None:
        return payment.received_amount
    legacy = str((payment.provider_data or {}).get("amount_paid", ""))
    return int(legacy) if legacy.isascii() and legacy.isdigit() and len(legacy) <= 10 else payment.amount


def received_amount_expression():
    legacy = Payment.provider_data["amount_paid"].as_string()
    return func.coalesce(
        Payment.received_amount,
        case((legacy.regexp_match(r"^[0-9]{1,10}$"), cast(legacy, BigInteger))),
        Payment.amount,
    )


async def collected_receipts(db: AsyncSession, payment: Payment) -> int:
    return int(
        (
            await db.execute(
                select(func.coalesce(func.sum(PaymentReceipt.amount_minor), 0)).where(
                    PaymentReceipt.payment_id == payment.id,
                    PaymentReceipt.currency == payment.currency,
                )
            )
        ).scalar_one()
    )


async def recognize_payment_receipts(db: AsyncSession, payment: Payment, now: datetime) -> None:
    receipts = (
        await db.execute(
            select(PaymentReceipt).where(
                PaymentReceipt.payment_id == payment.id,
                PaymentReceipt.currency == payment.currency,
                PaymentReceipt.resolved_at.is_(None),
            )
        )
    ).scalars()
    for receipt in receipts:
        receipt.recognized_minor = receipt.amount_minor
        receipt.resolved_at = now


async def observe_bank_receipt(
    db: AsyncSession,
    payment: Payment,
    event: WebhookEvent,
) -> tuple[PaymentReceipt | None, bool]:
    if payment.payment_provider not in WIRE_PROVIDERS or event.amount <= 0:
        return None, False
    receipt_id = event.metadata.get("provider_receipt_id")
    if not receipt_id:
        if payment.status != PaymentStatusEnum.SUCCEEDED or event.amount <= received_amount(payment):
            return None, False
        receipt_id = f"unidentified:{event.provider_transaction_id}:{event.amount}"
    inserted = (
        await db.execute(
            pg_insert(PaymentReceipt)
            .values(
                payment_id=payment.id,
                payment_provider=payment.payment_provider,
                provider_receipt_id=str(receipt_id),
                amount_minor=event.amount,
                currency=CurrencyEnum(event.currency.upper()),
                recognized_minor=0,
                resolved_at=None,
                resolution_reference=None,
            )
            .on_conflict_do_nothing(index_elements=["payment_provider", "provider_receipt_id"])
            .returning(PaymentReceipt),
        )
    ).scalar_one_or_none()
    if inserted is None:
        existing = (
            await db.execute(
                select(PaymentReceipt).where(
                    PaymentReceipt.payment_provider == payment.payment_provider,
                    PaymentReceipt.provider_receipt_id == str(receipt_id),
                )
            )
        ).scalar_one()
        if (
            existing.payment_id != payment.id
            or existing.amount_minor != event.amount
            or existing.currency.value != event.currency.upper()
        ):
            raise ValueError("conflicting_bank_receipt_identity")
        return existing, True
    if payment.status == PaymentStatusEnum.SUCCEEDED:
        recognized = (
            await db.execute(
                select(func.coalesce(func.sum(PaymentReceipt.recognized_minor), 0)).where(
                    PaymentReceipt.payment_id == payment.id,
                )
            )
        ).scalar_one()
        if inserted.currency == payment.currency and (
            payment.service_period_start is not None or payment.wallet_credit_minor > 0
        ):
            inserted.recognized_minor = min(event.amount, max(0, received_amount(payment) - recognized))
        if inserted.recognized_minor == inserted.amount_minor:
            inserted.resolved_at = utcnow()
        else:
            payment.reconciliation_required = True
    return inserted, False


async def resolve_receipt_review(db: AsyncSession, receipt_id: UUID, reference: str, now: datetime) -> PaymentReceipt:
    if not reference.strip():
        raise ValueError("receipt_resolution_reference_required")
    payment_id = (
        await db.execute(select(PaymentReceipt.payment_id).where(PaymentReceipt.id == receipt_id))
    ).scalar_one()
    payment = await lock_payment(db, payment_id)
    receipt = (
        await db.execute(
            select(PaymentReceipt).where(PaymentReceipt.id == receipt_id).execution_options(populate_existing=True)
        )
    ).scalar_one()
    if receipt.resolved_at is not None:
        return receipt
    receipt.resolved_at = now
    receipt.resolution_reference = reference.strip()
    payment.reconciliation_required = await payment_needs_reconciliation(db, payment)
    return receipt


async def payment_needs_reconciliation(db: AsyncSession, payment: Payment) -> bool:
    await db.flush()
    unresolved = (
        await db.execute(
            select(PaymentReceipt.id)
            .where(
                PaymentReceipt.payment_id == payment.id,
                PaymentReceipt.resolved_at.is_(None),
            )
            .limit(1)
        )
    ).first()
    return (
        unresolved is not None
        or (payment.received_amount is not None and payment.refunded_amount > payment.received_amount)
        or awaiting_payment_review(payment.provider_data or {})
        or bool((payment.provider_data or {}).get(RENTAL_COMPENSATION_PENDING_KEY))
    )


async def review_captured_cash(db: AsyncSession, payment: Payment) -> tuple[int, str]:
    data = payment.provider_data or {}
    if data.get("error") == "amount_currency_mismatch":
        return int(data.get("received_amount") or 0), str(data.get("received_currency") or payment.currency).upper()
    if payment.payment_provider in WIRE_PROVIDERS:
        return await collected_receipts(db, payment), payment.currency.value
    return payment.amount, payment.currency.value
