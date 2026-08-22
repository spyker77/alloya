import logging
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.infrastructure.storage import delete_file
from src.models.call import Call
from src.models.workspace import Workspace
from src.services.demo import DEMO_WORKSPACE_SLUG
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

PURGE_BATCH_SIZE = 500
DEMO_CALL_RETENTION_DAYS = 30


class RetentionService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def purge_expired_calls(self, retention_days: int) -> int:
        cutoff = utcnow() - timedelta(days=retention_days)
        purged = await self.purge_calls_before(cutoff)
        if purged:
            logger.info(f"Retention: purged {purged} calls older than {retention_days}d (152-ФЗ ст. 5)")
        return purged

    async def purge_demo_calls(self) -> int:
        workspace_id = (
            await self.db.execute(select(Workspace.id).where(Workspace.slug == DEMO_WORKSPACE_SLUG))
        ).scalar_one_or_none()
        if workspace_id is None:
            return 0
        cutoff = utcnow() - timedelta(days=DEMO_CALL_RETENTION_DAYS)
        purged = await self.purge_calls_before(cutoff, workspace_id=workspace_id)
        if purged:
            logger.info(f"Retention: purged {purged} demo calls older than {DEMO_CALL_RETENTION_DAYS}d")
        return purged

    async def purge_calls_before(self, cutoff: datetime, workspace_id: UUID | None = None) -> int:
        total = 0

        while True:
            query = select(Call.id, Call.recording_key).where(Call.created_at < cutoff).limit(PURGE_BATCH_SIZE)
            if workspace_id is not None:
                query = query.where(Call.workspace_id == workspace_id)
            rows = (await self.db.execute(query)).all()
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

        return total
