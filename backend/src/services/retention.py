import logging
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.infrastructure.storage import delete_file
from src.models.call import Call
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

PURGE_BATCH_SIZE = 500


class RetentionService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def purge_expired_calls(self, retention_days: int) -> int:
        cutoff = utcnow() - timedelta(days=retention_days)
        total = 0

        while True:
            rows = (
                await self.db.execute(
                    select(Call.id, Call.recording_key).where(Call.created_at < cutoff).limit(PURGE_BATCH_SIZE)
                )
            ).all()
            if not rows:
                break

            ids = [r.id for r in rows]
            recording_keys = [r.recording_key for r in rows if r.recording_key]

            await self.db.execute(delete(Call).where(Call.id.in_(ids)))
            await self.db.commit()

            for key in recording_keys:
                try:
                    await delete_file(key)
                except Exception as e:
                    logger.warning(f"Retention: failed to delete recording {key}: {e}")

            total += len(ids)

        if total:
            logger.info(f"Retention: purged {total} calls older than {retention_days}d (152-ФЗ ст. 5)")
        return total
