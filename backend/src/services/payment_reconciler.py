import asyncio
import logging
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select, update

from src.enums.billing import PaymentProviderEnum, PaymentStatusEnum
from src.enums.telephony import CallStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.payments.base import (
    CARD_PROVIDERS,
    WIRE_PROVIDERS,
    WebhookEvent,
    WebhookEventType,
    poll_wire_payment,
)
from src.infrastructure.payments.factory import create_payment_provider, create_wire_provider
from src.models.billing import Payment
from src.models.call import Call
from src.services.billing import SETTLEMENT_FAILED_KEY, CallUsage, settle_call_usage
from src.services.payment import PaymentService
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(minutes=10)
LOOKBACK = timedelta(days=7)
BATCH_SIZE = 100
# A card payment older than this with no provider record is a crashed-mid-charge
# orphan (or abandoned checkout) — fail it out so it stops blocking renewal idempotency.
CARD_MAX_AGE = timedelta(hours=24)

WIRE_RECONCILE_AGE = timedelta(days=3)
WIRE_MAX_AGE = timedelta(days=21)  # 14d T-API dueDate + 7d grace
WIRE_BATCH_SIZE = 200
WIRE_RECONCILE_CONCURRENCY = 10

BILLABLE_TERMINAL_STATUSES = (CallStatusEnum.COMPLETED, CallStatusEnum.ERROR)


class PaymentReconciler:
    async def reconcile(self) -> dict[str, int]:
        stats = {
            "checked": 0,
            "succeeded": 0,
            "failed": 0,
            "still_pending": 0,
            "expired_to_failed": 0,
            "errors": 0,
        }

        now = utcnow()
        stale_cutoff = now - STALE_AFTER
        lookback_cutoff = now - LOOKBACK
        max_age_cutoff = now - CARD_MAX_AGE

        async with db_context() as db:
            result = await db.execute(
                select(Payment.id, Payment.payment_provider, Payment.created_at)
                .where(
                    Payment.status == PaymentStatusEnum.PENDING,
                    Payment.created_at <= stale_cutoff,
                    Payment.created_at >= lookback_cutoff,
                    Payment.payment_provider.in_(CARD_PROVIDERS),
                )
                .order_by(Payment.created_at.asc())
                .limit(BATCH_SIZE)
            )
            work = list(result.all())

        if not work:
            return stats

        for payment_id, provider_enum, created_at in work:
            stats["checked"] += 1
            try:
                provider = create_payment_provider(provider_enum)
                event = await provider.get_status(str(payment_id))
                if event is None:
                    if created_at <= max_age_cutoff:
                        await mark_payment_failed(payment_id, reason="reconcile_exhausted")
                        stats["expired_to_failed"] += 1
                    else:
                        stats["still_pending"] += 1
                    continue

                async with db_context() as db:
                    service = PaymentService(db)
                    # Reconciler already fetched the status via get_status; skip
                    # the wire defense-in-depth re-check inside the handler.
                    await service.process_payment_webhook(event, provider_enum, skip_cross_check=True)

                if event.event_type == WebhookEventType.PAYMENT_SUCCEEDED:
                    stats["succeeded"] += 1
                elif event.event_type == WebhookEventType.PAYMENT_FAILED:
                    stats["failed"] += 1

            except Exception:
                stats["errors"] += 1
                logger.exception(f"Payment reconciliation failed for payment_id={payment_id}")

        if stats["succeeded"] or stats["failed"] or stats["expired_to_failed"] or stats["errors"]:
            logger.info(f"Payment reconciliation: {stats}")

        return stats

    async def reconcile_failed_settlements(self) -> dict[str, int]:
        stats = {"settlements_recovered": 0, "settlement_errors": 0}
        cutoff = utcnow() - LOOKBACK

        async with db_context() as db:
            result = await db.execute(
                select(Call.id, Call.workspace_id, Call.duration)
                .where(
                    Call.status.in_(BILLABLE_TERMINAL_STATUSES),
                    Call.cost_details[SETTLEMENT_FAILED_KEY].as_boolean().is_(True),
                    Call.ended_at >= cutoff,
                )
                .limit(BATCH_SIZE)
            )
            work = list(result.all())

        for call_id, workspace_id, duration in work:
            try:
                billed = await settle_call_usage(
                    CallUsage(
                        workspace_id=workspace_id,
                        call_id=call_id,
                        seconds=duration,
                    )
                )
            except Exception:
                stats["settlement_errors"] += 1
                logger.exception(f"Settlement retry failed for call {call_id}")
                continue

            async with db_context() as db:
                await db.execute(
                    update(Call)
                    .where(Call.id == call_id)
                    .values(
                        billed_cost=billed,
                        cost_details=Call.cost_details.op("-")(SETTLEMENT_FAILED_KEY),
                    )
                )
                await db.commit()
            stats["settlements_recovered"] += 1

        if stats["settlements_recovered"] or stats["settlement_errors"]:
            logger.info(f"Failed-settlement recovery: {stats}")
        return stats

    async def reconcile_wire_invoices(self) -> dict[str, int]:
        stats = {
            "checked": 0,
            "succeeded": 0,
            "failed": 0,
            "still_pending": 0,
            "expired_to_failed": 0,
            "errors": 0,
        }

        now = utcnow()
        min_age_cutoff = now - WIRE_RECONCILE_AGE
        max_age_cutoff = now - WIRE_MAX_AGE

        async with db_context() as db:
            result = await db.execute(
                select(
                    Payment.id,
                    Payment.provider_transaction_id,
                    Payment.created_at,
                    Payment.payment_provider,
                    Payment.provider_data,
                )
                .where(
                    Payment.payment_provider.in_(WIRE_PROVIDERS),
                    Payment.status == PaymentStatusEnum.PENDING,
                    Payment.provider_transaction_id.isnot(None),
                    Payment.created_at <= min_age_cutoff,
                )
                .order_by(Payment.created_at.asc())
                .limit(WIRE_BATCH_SIZE)
            )
            work = list(result.all())

        if not work:
            return stats

        providers = {prov: create_wire_provider(prov) for _, _, _, prov, _ in work}

        sem = asyncio.Semaphore(WIRE_RECONCILE_CONCURRENCY)

        async def fetch_status(
            provider_txn_id: str,
            provider_enum: PaymentProviderEnum,
            pdata: dict[str, Any] | None,
        ) -> WebhookEvent | None:
            async with sem:
                return await poll_wire_payment(providers[provider_enum], provider_txn_id, pdata)

        events = await asyncio.gather(
            *(fetch_status(txn, prov, pdata) for _, txn, _, prov, pdata in work),
            return_exceptions=True,
        )

        for (payment_id, invoice_id, created_at, provider_enum, _), event in zip(work, events, strict=True):
            stats["checked"] += 1
            try:
                if isinstance(event, BaseException):
                    raise event

                if isinstance(event, WebhookEvent) and provider_enum == PaymentProviderEnum.TOCHKA_BUSINESS:
                    event = replace(event, provider_transaction_id=invoice_id)

                if event is None:
                    if created_at <= max_age_cutoff:
                        await mark_payment_failed(payment_id, reason="reconcile_exhausted")
                        stats["expired_to_failed"] += 1
                    else:
                        stats["still_pending"] += 1
                    continue

                if event.event_type in (WebhookEventType.PAYMENT_SUCCEEDED, WebhookEventType.PAYMENT_FAILED):
                    async with db_context() as db:
                        service = PaymentService(db)
                        await service.process_payment_webhook(event, provider_enum, skip_cross_check=True)
                    key = "succeeded" if event.event_type == WebhookEventType.PAYMENT_SUCCEEDED else "failed"
                    stats[key] += 1
                elif created_at <= max_age_cutoff:
                    await mark_payment_failed(payment_id, reason="grace_exceeded")
                    stats["expired_to_failed"] += 1
                else:
                    stats["still_pending"] += 1

            except Exception:
                stats["errors"] += 1
                logger.exception(
                    f"Wire reconciliation failed: payment={payment_id} provider={provider_enum.value} "
                    f"invoice={invoice_id}"
                )

        if stats["succeeded"] or stats["failed"] or stats["expired_to_failed"] or stats["errors"]:
            logger.info(f"Wire reconciliation: {stats}")

        return stats


async def mark_payment_failed(payment_id: UUID, reason: str) -> None:
    async with db_context() as db:
        result = await db.execute(select(Payment).where(Payment.id == payment_id).with_for_update())
        payment = result.scalar_one_or_none()
        if not payment or payment.status != PaymentStatusEnum.PENDING:
            return

        payment.status = PaymentStatusEnum.FAILED
        merged = dict(payment.provider_data or {})
        merged["reconcile_reason"] = reason
        payment.provider_data = merged
        await db.commit()
    logger.warning(f"Wire payment {payment_id} marked FAILED via reconciler (reason={reason})")
