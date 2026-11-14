import logging
import os
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from fastapi import Depends
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.enums.campaign import CampaignStatusEnum
from src.enums.telephony import (
    CallSessionStatusEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    MessageKindEnum,
    PhoneNumberSourceEnum,
)
from src.infrastructure.db import get_db, lock_and_refresh, lock_row_keys, lock_rows, lock_shared_rows
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.campaign import Campaign
from src.models.message import Message
from src.models.phone_number import PhoneNumber
from src.models.workspace import Workspace
from src.schemas.call import MessageResponse
from src.services.call_state import terminalize_call
from src.services.do_not_call import DO_NOT_CALL_DETAIL, is_do_not_call
from src.services.phone_number import is_platform_number, outbound_phones
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_SECONDS = 30
HEARTBEAT_RETRY_SECONDS = 5
STALE_THRESHOLD_SECONDS = 150
HANDLER_ID = f"{os.getpid()}@{os.uname().nodename}"


@dataclass(frozen=True)
class OutboundDial:
    called_number: str
    outgoing_number: str
    trunk_id: str | None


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
        inserted = (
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
                .returning(CallSession)
            )
        ).scalar_one_or_none()
        await self.db.commit()

        if inserted is None:
            existing = (
                await self.db.execute(
                    select(CallSession).where(
                        CallSession.call_id == call_id,
                        CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
                    )
                )
            ).scalar_one()
            return existing

        logger.info(f"Acquired slot for call {call_id} (session {inserted.id})")
        return inserted

    async def claim_outbound_dial(
        self,
        call_id: UUID,
        workspace_id: UUID,
        campaign_id: UUID | None,
        outgoing_number: str,
    ) -> OutboundDial | None:
        workspace = await lock_row_keys(self.db, select(Workspace.id).where(Workspace.id == workspace_id))
        if workspace.scalar_one_or_none() is None:
            return None
        campaign_status = None
        if campaign_id is not None:
            campaign_status = (
                await lock_rows(self.db, select(Campaign.status).where(Campaign.id == campaign_id))
            ).scalar_one_or_none()
        phone = (
            await lock_shared_rows(
                self.db, outbound_phones(workspace_id).where(PhoneNumber.phone_number == outgoing_number)
            )
        ).scalar_one_or_none()
        call = (
            await lock_and_refresh(
                self.db,
                select(Call).where(
                    Call.id == call_id,
                    Call.workspace_id == workspace_id,
                    Call.status == CallStatusEnum.PROCESSING,
                    Call.started_at.is_(None),
                    Call.call_sid.is_(None),
                    Call.dial_claimed_at.is_(None),
                ),
            )
        ).scalar_one_or_none()
        if call is None:
            return None
        if campaign_status in (CampaignStatusEnum.PAUSED, CampaignStatusEnum.STOPPED):
            call.status = (
                CallStatusEnum.QUEUED if campaign_status == CampaignStatusEnum.PAUSED else CallStatusEnum.CANCELLED
            )
            await self.db.commit()
            return None
        slot = (
            await lock_and_refresh(
                self.db,
                select(CallSession)
                .where(CallSession.call_id == call_id)
                .order_by(CallSession.started_at.desc())
                .limit(1),
            )
        ).scalar_one_or_none()
        if slot is not None and slot.status != CallSessionStatusEnum.CONNECTING:
            return None
        platform = call.phone_number_id is None and is_platform_number(call.outgoing_number)
        if call.outgoing_number != outgoing_number or (
            not platform and (phone is None or call.phone_number_id not in (None, phone.id))
        ):
            call.status = CallStatusEnum.ERROR
            call.error = "Номер недоступен для исходящих звонков. Проверьте подключение номера и исходящий SIP-транк"
            call.ended_at = utcnow()
            call.end_call_reason = EndCallReasonEnum.ERROR
            if slot is not None:
                await self.end_session(call.id, EndCallReasonEnum.ERROR, failed=True)
            await self.db.commit()
            return None
        trunk_id = None
        if not platform:
            call.phone_number_id = phone.id
            if phone.source == PhoneNumberSourceEnum.BYOC_SIP:
                trunk_id = phone.sip_provider_resource_id
        if await is_do_not_call(self.db, workspace_id, call.called_number):
            call.status = CallStatusEnum.CANCELLED
            call.error = DO_NOT_CALL_DETAIL
            call.ended_at = utcnow()
            if slot is not None:
                await self.end_session(call.id)
            await self.db.commit()
            return None
        route = OutboundDial(call.called_number, call.outgoing_number, trunk_id)
        call.dial_claimed_at = utcnow()
        if slot is None:
            await self.acquire_slot(call.id, call.phone_number_id, call.workspace_id)
        else:
            slot.last_heartbeat_at = call.dial_claimed_at
            await self.db.commit()
        return route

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
            .options(selectinload(Call.messages.and_(Message.kind != MessageKindEnum.INTERNAL)))
            .execution_options(populate_existing=True)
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
            db_messages = [MessageResponse.model_validate(m) for m in sorted(call.messages, key=lambda m: m.sequence)]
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
                            "message": m.content,
                            **m.model_dump(exclude={"content"}),
                        }
                        for m in db_messages
                    ],
                }
            )
        return sessions


async def get_call_session_service(db: AsyncSession = Depends(get_db)) -> CallSessionService:
    return CallSessionService(db)
