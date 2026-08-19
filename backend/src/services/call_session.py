import logging
import os
from datetime import timedelta
from uuid import UUID

from fastapi import Depends
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.enums.telephony import CallSessionStatusEnum, CallStatusEnum, EndCallReasonEnum
from src.infrastructure.db import get_db
from src.models.call import Call
from src.models.call_session import CallSession
from src.services.call_state import terminalize_call
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_SECONDS = 30
STALE_THRESHOLD_SECONDS = 90
HANDLER_ID = f"{os.getpid()}@{os.uname().nodename}"  # per-process identifier


class CallSessionService:
    # Lifecycle: acquire_slot → activate_session → heartbeat → end_session.
    # cleanup_stale_sessions salvages sessions whose heartbeat stopped (crashed worker / lost connection).
    def __init__(self, db: AsyncSession):
        self.db = db

    async def acquire_slot(
        self,
        call_id: UUID,
        phone_number_id: UUID,
        workspace_id: UUID,
        metadata: dict | None = None,
    ) -> CallSession:
        # No per-WORKSPACE concurrency cap — pricing = included_minutes, not concurrency. We rely on the
        # carrier's per-ACCOUNT channel limit (the Exolve SIP trunk) to bound simultaneous calls. Safe
        # at low volume, but a gap for large OUTBOUND campaigns: the rate limiter (RateLimitConfig) caps
        # calls/sec, not concurrent calls, so a campaign can overrun the trunk's channels -> carrier
        # rejections + wasted retries. TODO(scale): a trunk-level concurrency semaphore on outbound
        # origination. See backend/README.md "Outbound concurrency".
        session = CallSession(
            call_id=call_id,
            phone_number_id=phone_number_id,
            workspace_id=workspace_id,
            status=CallSessionStatusEnum.CONNECTING,
            handler_id=HANDLER_ID,
            started_at=utcnow(),
            last_heartbeat_at=utcnow(),
            session_metadata=metadata,
        )
        self.db.add(session)
        await self.db.commit()

        logger.info(f"Acquired slot for call {call_id} (session {session.id})")
        return session

    async def count_active(self, workspace_id: UUID | None = None) -> int:
        stmt = select(func.count()).select_from(CallSession).where(CallSession.status == CallSessionStatusEnum.ACTIVE)
        if workspace_id is not None:
            stmt = stmt.where(CallSession.workspace_id == workspace_id)
        return (await self.db.execute(stmt)).scalar_one()

    async def activate_session(self, call_id: UUID) -> CallSession | None:
        result = await self.db.execute(
            select(CallSession).where(
                CallSession.call_id == call_id,
                CallSession.status == CallSessionStatusEnum.CONNECTING,
            )
        )
        session = result.scalar_one_or_none()
        if not session:
            return None

        session.status = CallSessionStatusEnum.ACTIVE
        session.handler_id = HANDLER_ID
        session.last_heartbeat_at = utcnow()
        await self.db.commit()

        logger.info(f"Activated call session {session.id} for call {call_id}")
        return session

    async def heartbeat(self, call_id: UUID) -> bool:
        result = await self.db.execute(
            update(CallSession)
            .where(
                CallSession.call_id == call_id,
                CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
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
            select(CallSession).where(
                CallSession.call_id == call_id,
                CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
            )
        )
        session = result.scalar_one_or_none()
        if not session:
            return None

        session.status = CallSessionStatusEnum.FAILED if failed else CallSessionStatusEnum.ENDED
        session.ended_at = utcnow()
        reason = disconnect_reason or EndCallReasonEnum.UNKNOWN
        session.disconnect_reason = reason

        await self.db.commit()

        logger.info(f"Ended call session {session.id} for call {call_id}: {session.status.value}")
        return session

    async def get_active_sessions_for_workspace(self, workspace_id: UUID) -> list[CallSession]:
        result = await self.db.execute(
            select(CallSession)
            .where(
                CallSession.workspace_id == workspace_id,
                CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
            )
            .order_by(CallSession.started_at.desc())
        )
        return list(result.scalars().all())

    async def get_active_session_for_call(self, call_id: UUID) -> CallSession | None:
        result = await self.db.execute(
            select(CallSession).where(
                CallSession.call_id == call_id,
                CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
            )
        )
        return result.scalar_one_or_none()

    async def cleanup_stale_sessions(self) -> int:
        stale_threshold = utcnow() - timedelta(seconds=STALE_THRESHOLD_SECONDS)

        result = await self.db.execute(
            select(CallSession).where(
                CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
                CallSession.last_heartbeat_at < stale_threshold,
            )
        )
        stale_sessions = list(result.scalars().all())

        if not stale_sessions:
            return 0

        await self._terminalize_wedged_calls([session.call_id for session in stale_sessions])

        for session in stale_sessions:
            session.status = CallSessionStatusEnum.STALE
            session.ended_at = utcnow()
            session.disconnect_reason = EndCallReasonEnum.HEARTBEAT_TIMEOUT
            logger.warning(
                f"Marked call session {session.id} as stale "
                f"(call {session.call_id}, last heartbeat: {session.last_heartbeat_at})"
            )

        await self.db.commit()
        return len(stale_sessions)

    async def _terminalize_wedged_calls(self, call_ids: list[UUID]) -> None:
        result = await self.db.execute(select(Call.id, Call.started_at).where(Call.id.in_(call_ids)))
        for call_id, started_at in result.all():
            status = CallStatusEnum.COMPLETED if started_at is not None else CallStatusEnum.ERROR
            if await terminalize_call(self.db, call_id, status, EndCallReasonEnum.HEARTBEAT_TIMEOUT):
                logger.warning(f"Terminalized wedged call {call_id} as {status} — no heartbeat, handler is gone")

    async def get_all_active_sessions_with_call_data(self, workspace_id: UUID) -> list[dict]:
        result = await self.db.execute(
            select(CallSession, Call)
            .join(Call, CallSession.call_id == Call.id)
            .options(selectinload(Call.messages))
            .where(
                CallSession.workspace_id == workspace_id,
                CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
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
                        }
                        for m in db_messages
                    ],
                }
            )
        return sessions


async def get_call_session_service(db: AsyncSession = Depends(get_db)) -> CallSessionService:
    return CallSessionService(db)
