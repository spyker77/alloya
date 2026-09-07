import argparse
import asyncio
import logging
import sys
from uuid import UUID

from src.enums.common import CurrencyEnum
from src.infrastructure.db import db_context
from src.infrastructure.payments.base import WIRE_PROVIDERS, WebhookEvent, WebhookEventType
from src.services.financial_lock import lock_payment
from src.services.payment import PaymentService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("activate_wire_payment")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Record a confirmed bank receipt against an existing payment intent.")
    parser.add_argument("--payment-id", required=True, type=UUID, help="Existing payment UUID")
    parser.add_argument("--receipt-id", required=True, help="Unique operation identifier from the bank statement")
    parser.add_argument("--amount-kopecks", required=True, type=int, help="Actual received amount in minor units")
    parser.add_argument("--currency", required=True, choices=[currency.value for currency in CurrencyEnum])
    parser.add_argument("--dry-run", action="store_true", help="Validate and print the receipt without writing it")
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    if args.amount_kopecks <= 0 or not args.receipt_id.strip():
        logger.error("A positive received amount and nonempty bank receipt identifier are required")
        return 2
    async with db_context() as db:
        payment = await lock_payment(db, args.payment_id)
        if payment is None:
            logger.error(f"Payment {args.payment_id} not found")
            return 2
        if payment.payment_provider not in WIRE_PROVIDERS:
            logger.error(f"Payment {payment.id} is not a wire payment")
            return 2
        logger.info(
            f"Confirmed bank receipt: payment={payment.id} provider={payment.payment_provider.value} "
            f"receipt={args.receipt_id} received={args.amount_kopecks} {args.currency}"
        )
        if args.dry_run:
            logger.info("Dry run: no financial state changed")
            return 0
        await PaymentService(db).process_payment_webhook(
            WebhookEvent(
                event_type=WebhookEventType.PAYMENT_SUCCEEDED,
                provider_transaction_id=payment.provider_transaction_id or "",
                amount=args.amount_kopecks,
                currency=args.currency,
                metadata={"payment_id": str(payment.id), "provider_receipt_id": args.receipt_id.strip()},
            ),
            payment.payment_provider,
            skip_cross_check=True,
        )
        await db.refresh(payment)
        if payment.reconciliation_required:
            logger.warning(f"Receipt recorded for payment {payment.id}; financial reconciliation is required")
            return 3
        logger.info(f"Receipt recorded for payment {payment.id}: status={payment.status.value}")
        return 0


def main() -> None:
    sys.exit(asyncio.run(_run(_parse_args())))


if __name__ == "__main__":
    main()
