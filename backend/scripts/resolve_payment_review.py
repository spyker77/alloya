import argparse
import asyncio
import logging
import sys
from uuid import UUID

from sqlalchemy import select

from src.enums.billing import PaymentReviewVerdictEnum
from src.infrastructure.db import db_context
from src.models.billing import Payment
from src.services.payment import PaymentService
from src.services.payment_metadata import retain_financial_metadata

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("resolve_payment_review")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Record the verdict on a failed payment held for review (amount, currency or plan mismatch)."
    )
    parser.add_argument("--payment-id", required=True, type=UUID, help="Payment UUID from the ops digest")
    parser.add_argument(
        "--verdict",
        required=True,
        type=PaymentReviewVerdictEnum,
        choices=list(PaymentReviewVerdictEnum),
        help="refunded: the captured cash went back to the payer; applied_to_wallet: it becomes the customer's "
        "balance; not_captured: the bank took nothing",
    )
    parser.add_argument(
        "--refund-id",
        default="",
        help="The bank refund's identifier; required with refunded unless the refund is already recorded",
    )
    parser.add_argument("--reference", required=True, help="Where the verdict is recorded (ticket, cabinet screenshot)")
    parser.add_argument("--dry-run", action="store_true", help="Show the payment without resolving it")
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    if not args.reference.strip():
        logger.error("A nonempty resolution reference is required")
        return 2
    async with db_context() as db:
        payment = (await db.execute(select(Payment).where(Payment.id == args.payment_id))).scalar_one_or_none()
        if payment is None:
            logger.error(f"Payment {args.payment_id} not found")
            return 2
        logger.info(
            f"Payment {payment.id}: provider={payment.payment_provider} status={payment.status} "
            f"amount={payment.amount} {payment.currency} refunded={payment.refunded_amount} "
            f"provider_data={retain_financial_metadata(payment.provider_data or {})}"
        )
        if args.dry_run:
            logger.info("Dry run: no financial state changed")
            return 0
        try:
            resolved = await PaymentService(db).resolve_payment_review(
                payment.id,
                args.verdict,
                args.refund_id,
                args.reference,
            )
        except ValueError as error:
            logger.error(f"Payment {payment.id} cannot be resolved: {error}")
            return 3
        logger.info(
            f"Payment {resolved.id} review closed as {args.verdict.value}: status={resolved.status} "
            f"refunded={resolved.refunded_amount} wallet_credit={resolved.wallet_credit_minor}"
        )
        return 0


def main() -> None:
    sys.exit(asyncio.run(_run(_parse_args())))


if __name__ == "__main__":
    main()
