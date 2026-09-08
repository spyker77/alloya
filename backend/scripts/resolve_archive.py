import argparse
import asyncio
import logging
import sys
from uuid import UUID

from src.infrastructure.db import db_context
from src.services.financial_retention import FinancialObligationsUnresolved, resolve_archive_obligations
from src.utils.time_utils import utcnow

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("resolve_archive")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Close the financial obligations of an archived workspace so retention can proceed."
    )
    parser.add_argument("--workspace-id", required=True, type=UUID, help="Workspace UUID from the ops digest")
    parser.add_argument("--reference", required=True, help="Where the settlement is recorded (ticket, payout, act)")
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    if not args.reference.strip():
        logger.error("A nonempty resolution reference is required")
        return 2
    async with db_context() as db:
        try:
            archive = await resolve_archive_obligations(db, args.workspace_id, args.reference, utcnow())
        except FinancialObligationsUnresolved:
            logger.error(
                f"Workspace {args.workspace_id} still has unsettled financial rows; settle them before resolving"
            )
            return 3
        await db.commit()
        logger.info(
            f"Archive for workspace {archive.workspace_id} resolved at {archive.obligations_resolved_at} "
            f"({archive.resolution_reference}); retain_until={archive.retain_until.date().isoformat()}"
        )
        return 0


def main() -> None:
    sys.exit(asyncio.run(_run(_parse_args())))


if __name__ == "__main__":
    main()
