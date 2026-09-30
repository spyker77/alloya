import logging
import os
from datetime import timedelta
from uuid import UUID

from fastapi import Depends
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.enums.telephony import CallSessionStatusEnum, CallStatusEnum, EndCallReasonEnum
from src.infrastructure.db import get_db, lock_and_refresh
from src.models.call import Call
from src.models.call_session import CallSession
from src.services.call_state import terminalize_call
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_SECONDS = 30
HEARTBEAT_RETRY_SECONDS = 5
STALE_THRESHOLD_SECONDS = 150
HANDLER_ID = f"{os.getpid()}@{os.uname().nodename}"


class CallSessionService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def acquire_slot(
        self,
        call_id: UUID,
        phone_number_id: UUID | None,
        workspace_id: UUID,
        metadata: dict | None = None,
    ) -> CallSession:
        now = utcnow()
        inserted_id = (
            await self.db.execute(
                pg_insert(CallSession)
                .values(
                    call_id=call_id,
                    phone_number_id=phone_number_id,
                    workspace_id=workspace_id,
                    status=CallSessionStatusEnum.CONNECTING,
                    handler_id=None,
                    started_at=now,
                    last_heartbeat_at=now,
                    session_metadata=metadata,
                )
                .on_conflict_do_nothing(
                    index_elements=[CallSession.call_id],
                    index_where=text("status IN ('CONNECTING', 'ACTIVE')"),
                )
                .returning(CallSession.id)
            )
        ).scalar_one_or_none()
        await self.db.commit()

        if inserted_id is None:
            existing = (
                await self.db.execute(
                    select(CallSession).where(
                        CallSession.call_id == call_id,
                        CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
                    )
                )
            ).scalar_one()
            return existing

        session = await self.db.get_one(CallSession, inserted_id)

        logger.info(f"Acquired slot for call {call_id} (session {session.id})")
        return session

    async def count_active(self, workspace_id: UUID | None = None) -> int:
        stmt = select(func.count()).select_from(CallSession).where(CallSession.status == CallSessionStatusEnum.ACTIVE)
        if workspace_id is not None:
            stmt = stmt.where(CallSession.workspace_id == workspace_id)
        return (await self.db.execute(stmt)).scalar_one()

    async def activate_session(self, call_id: UUID, assistant_config: dict) -> CallSession | None:
        await self.db.flush()
        call = (
            await lock_and_refresh(
                self.db,
                select(Call).where(
                    Call.id == call_id,
                    Call.status == CallStatusEnum.PROCESSING,
                ),
            )
        ).scalar_one_or_none()
        if call is None:
            return None
        result = await self.db.execute(
            update(CallSession)
            .where(
                CallSession.call_id == call_id,
                CallSession.status == CallSessionStatusEnum.CONNECTING,
            )
            .values(
                status=CallSessionStatusEnum.ACTIVE,
                handler_id=HANDLER_ID,
                last_heartbeat_at=utcnow(),
            )
            .returning(CallSession)
        )
        session = result.scalar_one_or_none()
        if not session:
            return None

        call.assistant_config = assistant_config
        await self.db.commit()

        logger.info(f"Activated call session {session.id} for call {call_id}")
        return session

    async def heartbeat(self, call_id: UUID) -> bool:
        result = await self.db.execute(
            update(CallSession)
            .where(
                CallSession.call_id == call_id,
                CallSession.status == CallSessionStatusEnum.ACTIVE,
                CallSession.handler_id == HANDLER_ID,
            )
            .values(last_heartbeat_at=utcnow())
        )

        if result.rowcount > 0:
            await self.db.commit()
            return True

        return False

    async def end_session(
        self,
        call_id: UUID,
        disconnect_reason: EndCallReasonEnum | None = None,
        failed: bool = False,
    ) -> CallSession | None:
        result = await self.db.execute(
            update(CallSession)
            .where(
                CallSession.call_id == call_id,
                ((CallSession.status == CallSessionStatusEnum.CONNECTING) & CallSession.handler_id.is_(None))
                | ((CallSession.status == CallSessionStatusEnum.ACTIVE) & (CallSession.handler_id == HANDLER_ID)),
            )
            .values(
                status=CallSessionStatusEnum.FAILED if failed else CallSessionStatusEnum.ENDED,
                ended_at=utcnow(),
                disconnect_reason=disconnect_reason or EndCallReasonEnum.UNKNOWN,
            )
            .returning(CallSession)
        )
        session = result.scalar_one_or_none()
        if not session:
            return None

        await self.db.commit()

        logger.info(f"Ended call session {session.id} for call {call_id}: {session.status.value}")
        return session

    async def cleanup_stale_sessions(self) -> int:
        stale_threshold = utcnow() - timedelta(seconds=STALE_THRESHOLD_SECONDS)
        ended_at = utcnow()

        result = await self.db.execute(
            update(CallSession)
            .where(
                CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
                CallSession.last_heartbeat_at < stale_threshold,
            )
            .values(
                status=CallSessionStatusEnum.STALE,
                ended_at=ended_at,
                disconnect_reason=EndCallReasonEnum.HEARTBEAT_TIMEOUT,
            )
            .returning(CallSession.id, CallSession.call_id, CallSession.last_heartbeat_at)
        )
        stale_sessions = list(result.all())

        if not stale_sessions:
            return 0

        await self.db.commit()
        await self._terminalize_wedged_calls([session.call_id for session in stale_sessions])

        for session in stale_sessions:
            logger.warning(
                f"Marked call session {session.id} as stale "
                f"(call {session.call_id}, last heartbeat: {session.last_heartbeat_at})"
            )

        return len(stale_sessions)

    async def _terminalize_wedged_calls(self, call_ids: list[UUID]) -> None:
        result = await self.db.execute(select(Call.id, Call.started_at).where(Call.id.in_(call_ids)))
        for call_id, started_at in result.all():
            status = CallStatusEnum.COMPLETED if started_at is not None else CallStatusEnum.ERROR
            if await terminalize_call(self.db, call_id, status, EndCallReasonEnum.HEARTBEAT_TIMEOUT):
                logger.warning(f"Terminalized wedged call {call_id} as {status} — no heartbeat, handler is gone")

    async def get_all_active_sessions_with_call_data(self, workspace_id: UUID) -> list[dict]:
        stale_threshold = utcnow() - timedelta(seconds=STALE_THRESHOLD_SECONDS)
        result = await self.db.execute(
            select(CallSession, Call)
            .join(Call, CallSession.call_id == Call.id)
            .options(selectinload(Call.messages))
            .where(
                CallSession.workspace_id == workspace_id,
                CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
                CallSession.ended_at.is_(None),
                CallSession.last_heartbeat_at >= stale_threshold,
                Call.workspace_id == workspace_id,
                Call.status == CallStatusEnum.PROCESSING,
                Call.ended_at.is_(None),
            )
            .order_by(CallSession.started_at.desc())
        )

        sessions = []
        for session, call in result.all():
            db_messages = sorted(call.messages, key=lambda m: m.sequence)
            sessions.append(
                {
                    "call_id": str(call.id),
                    "workspace_id": str(session.workspace_id),
                    "called_number": call.called_number,
                    "outgoing_number": call.outgoing_number,
                    "direction": call.direction.value,
                    "assistant_id": str(call.assistant_id) if call.assistant_id else None,
                    "started_at": (call.started_at or session.started_at).isoformat(),
                    "status": session.status.value,
                    "messages": [
                        {
                            "speaker": m.speaker.value,
                            "kind": m.kind,
                            "message": m.content,
                            "sequence": m.sequence,
                            "created_at": m.created_at,
                            "updated_at": m.updated_at,
                            "audio_offset_ms": m.audio_offset_ms,
                            "action_outcome": m.action_outcome,
                            "interrupted": m.interrupted,
                        }
                        for m in db_messages
                    ],
                }
            )
        return sessions


async def get_call_session_service(db: AsyncSession = Depends(get_db)) -> CallSessionService:
    return CallSessionService(db)
