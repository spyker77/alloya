import argparse
import asyncio
import logging
import sys
from uuid import UUID

from sqlalchemy import select

from src.infrastructure.db import db_context
from src.models.billing import Payment
from src.services.payment import PaymentService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("resolve_unknown_charge")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Record the provider cabinet's verdict on a saved-card charge whose outcome stayed unknown."
    )
    parser.add_argument("--payment-id", required=True, type=UUID, help="Payment UUID from the ops digest")
    verdict = parser.add_mutually_exclusive_group(required=True)
    verdict.add_argument("--charged", action="store_true", help="The cabinet shows the charge went through")
    verdict.add_argument("--not-charged", action="store_true", help="The cabinet has no such charge")
    parser.add_argument(
        "--provider-transaction-id",
        default="",
        help="The charge's transaction id in the provider cabinet; required with --charged",
    )
    parser.add_argument("--reference", required=True, help="Where the verdict is recorded (ticket, cabinet screenshot)")
    parser.add_argument("--dry-run", action="store_true", help="Show the payment without resolving it")
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    if not args.reference.strip():
        logger.error("A nonempty resolution reference is required")
        return 2
    if args.charged and not args.provider_transaction_id.strip():
        logger.error("--charged needs the provider transaction id from the cabinet")
        return 2
    async with db_context() as db:
        payment = (await db.execute(select(Payment).where(Payment.id == args.payment_id))).scalar_one_or_none()
        if payment is None:
            logger.error(f"Payment {args.payment_id} not found")
            return 2
        logger.info(
            f"Payment {payment.id}: provider={payment.payment_provider} status={payment.status} "
            f"amount={payment.amount} {payment.currency} provider_data={payment.provider_data}"
        )
        if args.dry_run:
            logger.info("Dry run: no financial state changed")
            return 0
        try:
            resolved = await PaymentService(db).resolve_unknown_charge(
                payment.id,
                args.charged,
                args.provider_transaction_id,
                args.reference,
            )
        except ValueError as error:
            logger.error(f"Payment {payment.id} cannot be resolved: {error}")
            return 3
        logger.info(f"Payment {resolved.id} is now {resolved.status}")
        return 0


def main() -> None:
    sys.exit(asyncio.run(_run(_parse_args())))


if __name__ == "__main__":
    main()
