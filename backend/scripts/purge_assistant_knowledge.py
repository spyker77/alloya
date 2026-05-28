# Drop + rebuild an assistant's Yandex VS from M2M edges; files in storage untouched.
# Usage: docker compose exec backend python -m scripts.purge_assistant_knowledge --assistant-id <uuid>

import argparse
import asyncio
import logging
import sys
from uuid import UUID

from src.infrastructure.db import db_context
from src.services.knowledge import KnowledgeService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s — %(message)s")
logger = logging.getLogger("purge_assistant_knowledge")


async def _run(assistant_id: UUID, reindex: bool) -> int:
    async with db_context() as db:
        service = KnowledgeService(db)
        result = await service.purge_assistant_index(assistant_id, reindex=reindex)
    if result is None:
        logger.info(f"Purge complete for assistant {assistant_id}. No reindex was requested or assistant has no docs.")
        return 0
    logger.info(
        f"Purge + reindex complete for assistant {assistant_id}: "
        f"processed={result.processed}, failed={result.failed}, status={result.status.value}"
    )
    return 0 if result.failed == 0 else 2


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Drop + rebuild an assistant's Yandex VS from M2M edges; files in storage untouched."
    )
    parser.add_argument("--assistant-id", type=UUID, required=True, help="Assistant whose index should be purged.")
    parser.add_argument(
        "--no-reindex",
        action="store_true",
        help="Skip the re-attach step; the assistant will have no KB until the next link or manual reindex.",
    )
    args = parser.parse_args()
    sys.exit(asyncio.run(_run(args.assistant_id, reindex=not args.no_reindex)))


if __name__ == "__main__":
    main()
