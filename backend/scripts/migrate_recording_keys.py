import argparse
import asyncio
import logging
import sys

from src.infrastructure.db import db_context
from src.infrastructure.storage import RECORDING_PREFIX, close_storage
from src.services.retention import RetentionService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("migrate_recording_keys")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Move recordings written before the recordings/ prefix under the lifecycle rule: "
            "objects with a call row are copied to their canonical key and re-pointed, orphans are deleted."
        )
    )
    parser.add_argument("--apply", action="store_true", help="Perform the copy/update/delete; the default only reports")
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    try:
        async with db_context() as db:
            service = RetentionService(db)
            plan = await service.plan_legacy_recording_moves()
            logger.info(
                f"{len(plan.owned)} recordings outside {RECORDING_PREFIX!r} still have a call row, "
                f"{len(plan.orphans)} are orphans past their row"
            )
            if not args.apply:
                for key in plan.owned.values():
                    logger.info(f"  migrate: {key}")
                for key in plan.orphans:
                    logger.info(f"  delete orphan: {key}")
                logger.info("dry run — re-run with --apply to perform it")
                return 0
            moved, deleted = await service.move_legacy_recordings(plan)
            logger.info(f"done: migrated={moved} orphans_deleted={deleted}")
            return 0
    finally:
        await close_storage()


if __name__ == "__main__":
    sys.exit(asyncio.run(_run(_parse_args())))
