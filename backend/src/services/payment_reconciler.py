# Fallback poller for stale PENDING payments when provider webhooks drop.
# Terminal events are replayed through the regular webhook handler.

import logging
from datetime import timedelta

from sqlalchemy import select

from src.enums.billing import PaymentStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.payments import create_payment_provider
from src.models.billing import Payment
from src.services.payment import PaymentService
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class PaymentReconciler:
    _STALE_AFTER = timedelta(minutes=10)
    _LOOKBACK = timedelta(days=7)
    _BATCH_SIZE = 100

    async def reconcile(self) -> dict[str, int]:
        stats = {
            "checked": 0,
            "succeeded": 0,
            "failed": 0,
            "refunded": 0,
            "still_pending": 0,
            "errors": 0,
        }

        now = utcnow()
        stale_cutoff = now - self._STALE_AFTER
        lookback_cutoff = now - self._LOOKBACK

        async with db_context() as db:
            result = await db.execute(
                select(Payment.id, Payment.payment_provider)
                .where(
                    Payment.status == PaymentStatusEnum.PENDING,
                    Payment.created_at <= stale_cutoff,
                    Payment.created_at >= lookback_cutoff,
                )
                .order_by(Payment.created_at.asc())
                .limit(self._BATCH_SIZE)
            )
            work = [(payment_id, provider) for payment_id, provider in result.all()]

        if not work:
            return stats

        for payment_id, provider_enum in work:
            stats["checked"] += 1
            try:
                provider = create_payment_provider(provider_enum)
                event = await provider.get_payment_status(str(payment_id))
                if event is None:
                    stats["still_pending"] += 1
                    continue

                async with db_context() as db:
                    service = PaymentService(db)
                    await service.process_payment_webhook(event, provider_enum)

                if event.event_type == "payment.succeeded":
                    stats["succeeded"] += 1
                elif event.event_type == "payment.failed":
                    stats["failed"] += 1
                elif event.event_type == "refund.succeeded":
                    stats["refunded"] += 1

            except Exception:
                stats["errors"] += 1
                logger.exception("Payment reconciliation failed for payment_id=%s", payment_id)

        if stats["succeeded"] or stats["failed"] or stats["refunded"] or stats["errors"]:
            logger.info("Payment reconciliation: %s", stats)

        return stats
