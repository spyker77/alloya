import argparse
import asyncio
import logging
import sys

from src.enums.billing import PaymentProviderEnum
from src.infrastructure.db import db_context
from src.services.payment import PaymentService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("record_refund")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Record a refund against a payment (nets partner commission).")
    parser.add_argument("--provider", required=True, choices=list(PaymentProviderEnum))
    parser.add_argument("--provider-txn", required=True, help="Provider transaction id of the original payment")
    parser.add_argument("--refund-id", required=True, help="Stable identifier of the completed bank refund")
    parser.add_argument("--amount", required=True, type=int, help="Refunded amount in minor units (kopecks)")
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    async with db_context() as db:
        payment = await PaymentService(db).record_refund(
            PaymentProviderEnum(args.provider),
            args.provider_txn,
            args.amount,
            args.refund_id,
        )
    if payment is None:
        logger.error(f"No payment found for provider txn {args.provider_txn}")
        return 1
    logger.info(f"Recorded refund: payment {payment.id} refunded_amount={payment.refunded_amount} of {payment.amount}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_run(_parse_args())))
