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
MAX_DELETE_FAILURES = 10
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
        failed_ids: set[UUID] = set()

        while True:
            query = select(Call.id, Call.recording_key).where(Call.created_at < cutoff).limit(PURGE_BATCH_SIZE)
            if workspace_id is not None:
                query = query.where(Call.workspace_id == workspace_id)
            if failed_ids:
                query = query.where(Call.id.notin_(failed_ids))
            rows = (await self.db.execute(query)).all()
            if not rows:
                break

            ids = []
            for row in rows:
                if row.recording_key:
                    try:
                        await delete_file(row.recording_key)
                    except Exception:
                        failed_ids.add(row.id)
                        logger.exception(f"Retention: keeping call {row.id}; recording deletion failed")
                        if len(failed_ids) >= MAX_DELETE_FAILURES:
                            break
                        continue
                ids.append(row.id)

            if ids:
                await self.db.execute(delete(Call).where(Call.id.in_(ids)))
                await self.db.commit()
                total += len(ids)

            if len(failed_ids) >= MAX_DELETE_FAILURES:
                break

        return total
