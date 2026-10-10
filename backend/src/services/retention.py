import logging
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, exists, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.compliance import ExternalObjectKindEnum
from src.enums.telephony import CALL_TERMINAL_STATUSES, CallSessionStatusEnum
from src.infrastructure.db import lock_rows
from src.infrastructure.storage import delete_file
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.workspace import Workspace
from src.services.assistant_learning import erase_call_guidelines
from src.services.compliance import defer_external_deletion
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
        purged = await self.purge_calls_before(cutoff, None)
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

    async def purge_calls_before(self, cutoff: datetime, workspace_id: UUID | None) -> int:
        total = 0
        failed_ids: set[UUID] = set()
        not_serving = ~exists().where(
            CallSession.call_id == Call.id,
            CallSession.workspace_id == Call.workspace_id,
            CallSession.status == CallSessionStatusEnum.ACTIVE,
        )

        while True:
            query = (
                select(Call.id, Call.workspace_id)
                .where(Call.created_at < cutoff, Call.status.in_(tuple(CALL_TERMINAL_STATUSES)), not_serving)
                .order_by(Call.created_at, Call.id)
                .limit(PURGE_BATCH_SIZE)
            )
            if workspace_id is not None:
                query = query.where(Call.workspace_id == workspace_id)
            if failed_ids:
                query = query.where(Call.id.notin_(failed_ids))
            rows = (await self.db.execute(query)).all()
            await self.db.commit()
            if not rows:
                break

            await lock_rows(
                self.db,
                select(Workspace.id).where(Workspace.id.in_({row.workspace_id for row in rows})).order_by(Workspace.id),
                Workspace,
            )
            eligible = (
                await lock_rows(
                    self.db,
                    select(Call.id, Call.workspace_id, Call.recording_key)
                    .where(
                        tuple_(Call.id, Call.workspace_id).in_([(row.id, row.workspace_id) for row in rows]),
                        Call.created_at < cutoff,
                        Call.status.in_(tuple(CALL_TERMINAL_STATUSES)),
                        not_serving,
                    )
                    .order_by(Call.id),
                    Call,
                )
            ).all()
            unrecorded = [(row.id, row.workspace_id) for row in eligible if row.recording_key is None]
            if unrecorded:
                await erase_call_guidelines(
                    self.db,
                    select(Call.id, Call.workspace_id).where(
                        tuple_(Call.id, Call.workspace_id).in_(unrecorded),
                        Call.created_at < cutoff,
                        Call.status.in_(tuple(CALL_TERMINAL_STATUSES)),
                        Call.recording_key.is_(None),
                        not_serving,
                    ),
                )
                removed = await self.db.execute(
                    delete(Call).where(
                        tuple_(Call.id, Call.workspace_id).in_(unrecorded),
                        Call.created_at < cutoff,
                        Call.status.in_(tuple(CALL_TERMINAL_STATUSES)),
                        Call.recording_key.is_(None),
                        not_serving,
                    ),
                    execution_options={"synchronize_session": False},
                )
                total += removed.rowcount
            await self.db.commit()

            recordings: list[tuple[UUID, UUID, str]] = []
            failures: dict[UUID, Exception] = {}
            for row in eligible:
                if row.recording_key is None:
                    continue
                recordings.append((row.id, row.workspace_id, row.recording_key))
                try:
                    await delete_file(row.recording_key)
                except Exception as exc:
                    failed_ids.add(row.id)
                    failures[row.id] = exc
                    logger.exception(f"Retention: recording deletion failed for call {row.id}")
                    if len(failed_ids) >= MAX_DELETE_FAILURES:
                        break

            if recordings:
                await lock_rows(
                    self.db,
                    select(Workspace.id)
                    .where(Workspace.id.in_({workspace for _, workspace, _ in recordings}))
                    .order_by(Workspace.id),
                    Workspace,
                )
                unchanged = (
                    tuple_(Call.id, Call.workspace_id, Call.recording_key).in_(recordings),
                    Call.created_at < cutoff,
                    Call.status.in_(tuple(CALL_TERMINAL_STATUSES)),
                    not_serving,
                )
                unchanged_ids = set(
                    (await lock_rows(self.db, select(Call.id).where(*unchanged).order_by(Call.id), Call)).scalars()
                )
                unchanged = (*unchanged, Call.id.in_(unchanged_ids))
                for call_id, workspace, key in recordings:
                    if call_id in unchanged_ids and call_id in failures:
                        await defer_external_deletion(
                            self.db,
                            ExternalObjectKindEnum.STORAGE_OBJECT,
                            key,
                            workspace,
                            failures[call_id],
                        )
                await erase_call_guidelines(self.db, select(Call.id, Call.workspace_id).where(*unchanged))
                removed = await self.db.execute(
                    delete(Call).where(*unchanged),
                    execution_options={"synchronize_session": False},
                )
                await self.db.commit()
                total += removed.rowcount

            if len(failed_ids) >= MAX_DELETE_FAILURES:
                break

        return total
