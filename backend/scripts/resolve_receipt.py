import argparse
import asyncio
import logging
import sys
from uuid import UUID

from sqlalchemy import select

from src.infrastructure.db import db_context
from src.models.billing import PaymentReceipt
from src.services.payment_receipts import resolve_receipt_review
from src.utils.time_utils import utcnow

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("resolve_receipt")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Close a bank receipt that the daily financial review flagged.")
    parser.add_argument("--receipt-id", required=True, type=UUID, help="PaymentReceipt UUID from the ops digest")
    parser.add_argument("--reference", required=True, help="Where the decision is recorded (ticket, statement line)")
    parser.add_argument("--dry-run", action="store_true", help="Show the receipt without resolving it")
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    if not args.reference.strip():
        logger.error("A nonempty resolution reference is required")
        return 2
    async with db_context() as db:
        receipt = (
            await db.execute(select(PaymentReceipt).where(PaymentReceipt.id == args.receipt_id))
        ).scalar_one_or_none()
        if receipt is None:
            logger.error(f"Receipt {args.receipt_id} not found")
            return 2
        logger.info(
            f"Receipt {receipt.id}: payment={receipt.payment_id} provider={receipt.payment_provider} "
            f"amount={receipt.amount_minor} {receipt.currency} recognised={receipt.recognized_minor} "
            f"resolved={receipt.resolved_at}"
        )
        if receipt.resolved_at is not None:
            logger.info("Already resolved; nothing to do")
            return 0
        if args.dry_run:
            logger.info("Dry run: no financial state changed")
            return 0
        resolved = await resolve_receipt_review(db, receipt.id, args.reference, utcnow())
        await db.commit()
        logger.info(f"Receipt {resolved.id} resolved at {resolved.resolved_at} ({resolved.resolution_reference})")
        return 0


def main() -> None:
    sys.exit(asyncio.run(_run(_parse_args())))


if __name__ == "__main__":
    main()
