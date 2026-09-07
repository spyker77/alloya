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
from src.services.payment_metadata import FINANCIAL_REVIEW_ERRORS, RENTAL_COMPENSATION_PENDING_KEY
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
    await db.flush()
    unresolved = (
        await db.execute(
            select(PaymentReceipt.id)
            .where(
                PaymentReceipt.payment_id == payment_id,
                PaymentReceipt.resolved_at.is_(None),
            )
            .limit(1)
        )
    ).first()
    payment.reconciliation_required = (
        unresolved is not None
        or (payment.received_amount is not None and payment.refunded_amount > payment.received_amount)
        or (payment.provider_data or {}).get("error") in FINANCIAL_REVIEW_ERRORS
        or bool((payment.provider_data or {}).get(RENTAL_COMPENSATION_PENDING_KEY))
    )
    return receipt
