import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.infrastructure.storage import RECORDING_PREFIX, copy_file, delete_file, list_files, recording_storage_key
from src.models.call import Call
from src.models.workspace import Workspace
from src.services.demo import DEMO_WORKSPACE_SLUG
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

PURGE_BATCH_SIZE = 500
MAX_DELETE_FAILURES = 10
DEMO_CALL_RETENTION_DAYS = 30


def legacy_recording_call_id(key: str) -> UUID | None:
    if "/" in key or not key.endswith(".mp3"):
        return None
    try:
        return UUID(key.removesuffix(".mp3"))
    except ValueError:
        return None


@dataclass
class LegacyRecordingPlan:
    owned: dict[UUID, str] = field(default_factory=dict)
    orphans: list[str] = field(default_factory=list)


class RetentionService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def plan_legacy_recording_moves(self) -> LegacyRecordingPlan:
        legacy = {
            call_id: key for key in await list_files("") if (call_id := legacy_recording_call_id(key)) is not None
        }
        plan = LegacyRecordingPlan()
        if not legacy:
            return plan
        owned_ids = set((await self.db.execute(select(Call.id).where(Call.id.in_(list(legacy))))).scalars())
        for call_id, key in legacy.items():
            if call_id in owned_ids:
                plan.owned[call_id] = key
            else:
                plan.orphans.append(key)
        return plan

    async def move_legacy_recordings(self, plan: LegacyRecordingPlan) -> tuple[int, int]:
        for call_id, source in plan.owned.items():
            target = recording_storage_key(call_id)
            await copy_file(source, target)
            await self.db.execute(update(Call).where(Call.id == call_id).values(recording_key=target))
            await self.db.commit()
            await delete_file(source)
            logger.info(f"Retention: moved {source} under {RECORDING_PREFIX}")
        for key in plan.orphans:
            await delete_file(key)
            logger.info(f"Retention: deleted orphaned recording {key} (its call row is already gone)")
        return len(plan.owned), len(plan.orphans)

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
