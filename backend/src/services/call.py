import logging
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from fastapi import Depends
from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt
from src.enums.campaign import ScheduleTypeEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallSessionStatusEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    InboundCallErrorEnum,
    PhoneNumberStatusEnum,
    SentimentEnum,
    TwilioCallStatusEnum,
)
from src.infrastructure.db import get_db
from src.infrastructure.twilio import get_twilio_client
from src.models.assistant import Assistant
from src.models.call import Call
from src.models.phone_number import PhoneNumber
from src.models.workspace import Workspace
from src.schemas.call import AssistantConfig, HangupResponse, QueueStatus, TeammateRef
from src.services.call_session import STALE_THRESHOLD_SECONDS, CallSessionService
from src.services.phone_number import PhoneNumberService
from src.utils.db_utils import paginate
from src.utils.time_utils import current_business_time, utcnow

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StatusCallbackResult:
    processed: bool
    previous_status: CallStatusEnum | None = None
    new_status: CallStatusEnum | None = None


@dataclass(frozen=True)
class InboundCallResult:
    success: bool
    call: Call | None = None
    error_code: InboundCallErrorEnum | None = None
    error_message: str | None = None
    phone_record: PhoneNumber | None = None


class CallService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.session_service = CallSessionService(db)
        self.phone_service = PhoneNumberService(db)

    async def get_call_by_id(self, call_id: UUID) -> Call | None:
        result = await self.db.execute(select(Call).options(selectinload(Call.messages)).where(Call.id == call_id))
        return result.scalar_one_or_none()

    async def get_call_for_workspace(self, call_id: UUID, workspace_id: UUID) -> Call | None:
        result = await self.db.execute(
            select(Call)
            .options(selectinload(Call.messages))
            .where(
                Call.id == call_id,
                Call.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_call_by_sid_for_workspace(self, call_sid: str, workspace_id: UUID) -> Call | None:
        result = await self.db.execute(
            select(Call)
            .options(selectinload(Call.messages))
            .where(
                Call.call_sid == call_sid,
                Call.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_call_by_sid(self, call_sid: str) -> Call | None:
        result = await self.db.execute(select(Call).where(Call.call_sid == call_sid))
        return result.scalar_one_or_none()

    async def hangup_call(self, call: Call) -> HangupResponse:
        call_sid = call.call_sid

        try:
            client = get_twilio_client()
            await client.calls(call_sid).update_async(status=TwilioCallStatusEnum.COMPLETED)
            logger.info(f"Twilio call {call_sid} terminated successfully")
            twilio_success = True
        except Exception as e:
            logger.warning(f"Failed to terminate Twilio call {call_sid}: {e}")
            twilio_success = False

        call.status = CallStatusEnum.COMPLETED
        call.ended_at = utcnow()
        call.end_call_reason = EndCallReasonEnum.USER_HANGUP
        await self.db.commit()

        logger.info(f"Call {call.call_sid} marked as completed")
        return HangupResponse(
            status=CallStatusEnum.COMPLETED,
            call_sid=call.call_sid,
            twilio_terminated=twilio_success,
        )

    async def cancel_call(self, call: Call) -> Call:
        call.status = CallStatusEnum.CANCELLED
        await self.db.commit()

        refreshed = await self.get_call_for_workspace(call.id, call.workspace_id)
        logger.info(f"Call {call.id} cancelled")
        return refreshed or call

    async def handle_status_callback(self, call: Call, call_status: str, call_duration: str) -> StatusCallbackResult:
        previous_status = call.status

        active_session = await self.session_service.get_active_session_for_call(call.id)
        if active_session and active_session.last_heartbeat_at:
            heartbeat_age = (utcnow() - active_session.last_heartbeat_at).total_seconds()
            if active_session.status == CallSessionStatusEnum.ACTIVE and heartbeat_age < STALE_THRESHOLD_SECONDS:
                logger.info(
                    f"Call {call.id} status callback received while session active "
                    f"(heartbeat {heartbeat_age:.1f}s ago); deferring finalization"
                )
                return StatusCallbackResult(processed=False, previous_status=previous_status)

        if call.status not in (CallStatusEnum.QUEUED, CallStatusEnum.PROCESSING):
            return StatusCallbackResult(processed=False, previous_status=previous_status)

        duration = int(call_duration) if call_duration.isdigit() else 0

        match call_status:
            case TwilioCallStatusEnum.FAILED:
                call.status = CallStatusEnum.ERROR
                call.error = "Twilio call failed"
                call.end_call_reason = EndCallReasonEnum.ERROR
            case TwilioCallStatusEnum.NO_ANSWER:
                call.status = CallStatusEnum.COMPLETED
                call.end_call_reason = EndCallReasonEnum.NO_ANSWER
            case TwilioCallStatusEnum.BUSY:
                call.status = CallStatusEnum.COMPLETED
                call.end_call_reason = EndCallReasonEnum.BUSY
            case TwilioCallStatusEnum.CANCELED:
                call.status = CallStatusEnum.CANCELLED
                call.end_call_reason = EndCallReasonEnum.USER_HANGUP
            case _:
                call.status = CallStatusEnum.COMPLETED
                call.end_call_reason = EndCallReasonEnum.USER_HANGUP

        call.ended_at = utcnow()
        call.duration = duration

        await self.db.commit()

        # Handles failed calls that died before the handler started.
        await self.session_service.end_session(
            call_id=call.id,
            disconnect_reason=call.end_call_reason,
            failed=(call.status == CallStatusEnum.ERROR),
        )

        if call.end_call_reason in (EndCallReasonEnum.NO_ANSWER, EndCallReasonEnum.BUSY):
            await self._maybe_schedule_auto_retry(call)

        logger.info(f"Call {call.id} finalized via Twilio callback (status={call_status})")

        return StatusCallbackResult(processed=True, previous_status=previous_status, new_status=call.status)

    async def _maybe_schedule_auto_retry(self, call: Call) -> None:
        if not call.assistant_config:
            return

        config = AssistantConfig(**call.assistant_config)
        if not config.auto_retry_enabled or call.retry_count >= config.auto_retry_max_attempts:
            return

        scheduled_at = utcnow() + timedelta(minutes=config.auto_retry_delay_minutes)

        if call.direction == CallDirectionEnum.INCOMING:
            called_number, outgoing_number = call.outgoing_number, call.called_number
        else:
            called_number, outgoing_number = call.called_number, call.outgoing_number

        retry_call = Call(
            direction=CallDirectionEnum.OUTGOING,
            called_number=called_number,
            outgoing_number=outgoing_number,
            workspace_id=call.workspace_id,
            assistant_id=call.assistant_id,
            team_id=call.team_id,
            assistant_config=call.assistant_config,
            campaign_id=call.campaign_id,
            call_variables=call.call_variables,
            parent_call_id=call.id,
            retry_count=call.retry_count + 1,
            phone_number_id=call.phone_number_id,
            schedule_type=ScheduleTypeEnum.SCHEDULED,
            scheduled_at=scheduled_at,
            status=CallStatusEnum.SCHEDULED,
            currency=call.currency,
        )
        self.db.add(retry_call)
        await self.db.commit()

        logger.info(
            f"Call {call.id} - Auto-retry scheduled for {scheduled_at} "
            f"(attempt {call.retry_count + 1}/{config.auto_retry_max_attempts})"
        )

    async def create_outbound_call(
        self,
        called_number: str,
        outgoing_number: str,
        assistant_id: UUID,
        assistant_config: AssistantConfig,
        phone_number_id: UUID | None,
    ) -> Call:
        billing_currency = (await self.db.get_one(Workspace, assistant_config.workspace_id)).billing_currency

        call = Call(
            direction=CallDirectionEnum.OUTGOING,
            called_number=called_number,
            outgoing_number=outgoing_number,
            assistant_id=assistant_id,
            team_id=assistant_config.team_id,
            assistant_config=assistant_config.model_dump(mode="json"),
            workspace_id=assistant_config.workspace_id,
            phone_number_id=phone_number_id,
            status=CallStatusEnum.QUEUED,
            currency=billing_currency,
        )
        self.db.add(call)
        await self.db.commit()

        # Test calls (no phone_number_id) use platform numbers and skip CallSession tracking.
        if phone_number_id:
            await self.session_service.acquire_slot(
                call_id=call.id,
                phone_number_id=phone_number_id,
                workspace_id=assistant_config.workspace_id,
            )

        logger.info(f"Created outbound call {call.id}")
        return call

    async def create_incoming_call(
        self,
        called_number: str,
        calling_number: str,
        call_sid: str,
        assistant_id: UUID,
        assistant_config: AssistantConfig,
        phone_number_id: UUID,
    ) -> Call:
        existing = (await self.db.execute(select(Call).where(Call.call_sid == call_sid))).scalar_one_or_none()
        if existing is not None:
            logger.info(f"Inbound webhook replay for call_sid {call_sid}; reusing call {existing.id}")
            return existing

        billing_currency = (await self.db.get_one(Workspace, assistant_config.workspace_id)).billing_currency

        call = Call(
            direction=CallDirectionEnum.INCOMING,
            called_number=called_number,
            outgoing_number=calling_number,
            assistant_id=assistant_id,
            team_id=assistant_config.team_id,
            assistant_config=assistant_config.model_dump(mode="json"),
            workspace_id=assistant_config.workspace_id,
            phone_number_id=phone_number_id,
            status=CallStatusEnum.PROCESSING,
            call_sid=call_sid,
            currency=billing_currency,
        )
        self.db.add(call)
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            existing = (await self.db.execute(select(Call).where(Call.call_sid == call_sid))).scalar_one()
            logger.info(f"Inbound webhook race for call_sid {call_sid}; reusing call {existing.id}")
            return existing

        await self.session_service.acquire_slot(
            call_id=call.id,
            phone_number_id=phone_number_id,
            workspace_id=assistant_config.workspace_id,
        )

        logger.info(f"Created incoming call {call.id}")
        return call

    async def process_inbound_call(self, called_number: str, calling_number: str, call_sid: str) -> InboundCallResult:
        phone_record = await self.phone_service.get_phone_number_by_number_any_status(called_number)

        if not phone_record:
            return InboundCallResult(
                success=False,
                error_code=InboundCallErrorEnum.UNKNOWN_NUMBER,
                error_message="К сожалению, этот номер не настроен. Пожалуйста, обратитесь в поддержку.",
            )

        if phone_record.status != PhoneNumberStatusEnum.ACTIVE:
            return InboundCallResult(
                success=False,
                error_code=InboundCallErrorEnum.INACTIVE_NUMBER,
                error_message="Сервис временно недоступен.",
            )

        if not phone_record.assistant_id:
            return InboundCallResult(
                success=False,
                error_code=InboundCallErrorEnum.NO_ASSISTANT,
                error_message="Сервис не настроен. Пожалуйста, обратитесь в поддержку.",
            )

        # Load before acquiring slot to fail fast.
        assistant_config = await self.load_assistant_config(phone_record.assistant_id, phone_record.workspace_id)

        if not assistant_config:
            return InboundCallResult(
                success=False,
                error_code=InboundCallErrorEnum.ASSISTANT_NOT_FOUND,
                error_message="Сервис недоступен. Пожалуйста, попробуйте позже.",
            )

        call = await self.create_incoming_call(
            called_number=called_number,
            calling_number=calling_number,
            call_sid=call_sid,
            assistant_id=phone_record.assistant_id,
            assistant_config=assistant_config,
            phone_number_id=phone_record.id,
        )

        return InboundCallResult(success=True, call=call)

    async def get_queue_stats(self, workspace_id: UUID) -> QueueStatus:
        counts_result = await self.db.execute(
            select(
                func.count(Call.id).label("total"),
                func.sum(case((Call.status == CallStatusEnum.QUEUED, 1), else_=0)).label("queued"),
                func.sum(case((Call.status == CallStatusEnum.PROCESSING, 1), else_=0)).label("processing"),
                func.sum(case((Call.status == CallStatusEnum.COMPLETED, 1), else_=0)).label("completed"),
                func.sum(case((Call.status == CallStatusEnum.ERROR, 1), else_=0)).label("error"),
            ).where(Call.workspace_id == workspace_id)
        )
        row = counts_result.one()

        active_result = await self.db.execute(
            select(Call.id).where(
                Call.workspace_id == workspace_id,
                Call.status == CallStatusEnum.PROCESSING,
            )
        )

        return QueueStatus(
            total_calls=row.total or 0,
            queued=int(row.queued or 0),
            processing=int(row.processing or 0),
            completed=int(row.completed or 0),
            error=int(row.error or 0),
            active_calls=[r[0] for r in active_result.fetchall()],
        )

    async def list_calls_for_workspace(
        self,
        workspace_id: UUID,
        page: int = 1,
        page_size: int = 10,
        search: str | None = None,
        status: CallStatusEnum | None = None,
        direction: CallDirectionEnum | None = None,
        assistant_id: UUID | None = None,
        sentiment: SentimentEnum | None = None,
    ) -> tuple[list[Call], int]:
        conditions = [Call.workspace_id == workspace_id]
        if search:
            pattern = f"%{search}%"
            conditions.append(or_(Call.called_number.ilike(pattern), Call.outgoing_number.ilike(pattern)))
        if status:
            conditions.append(Call.status == status)
        if direction:
            conditions.append(Call.direction == direction)
        if assistant_id:
            conditions.append(Call.assistant_id == assistant_id)
        if sentiment:
            conditions.append(Call.sentiment == sentiment)

        query = select(Call).where(*conditions).order_by(Call.created_at.desc())
        return await paginate(self.db, query, page=page, page_size=page_size)

    async def list_calls_for_assistant(
        self,
        workspace_id: UUID,
        assistant_id: UUID,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[Call], int]:
        query = (
            select(Call)
            .where(Call.workspace_id == workspace_id, Call.assistant_id == assistant_id)
            .order_by(Call.created_at.desc())
        )
        return await paginate(self.db, query, page=page, page_size=page_size)

    async def list_calls_for_campaign(
        self,
        workspace_id: UUID,
        campaign_id: UUID,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Call], int]:
        query = (
            select(Call)
            .where(Call.workspace_id == workspace_id, Call.campaign_id == campaign_id)
            .order_by(Call.created_at.desc())
        )
        return await paginate(self.db, query, page=page, page_size=page_size)

    async def _load_teammates(self, assistant_id: UUID, workspace_id: UUID) -> list[TeammateRef]:
        # The assistant's own team, minus self — the transfer_to_assistant roster.
        my_team_id = (
            await self.db.execute(select(Assistant.team_id).where(Assistant.id == assistant_id))
        ).scalar_one_or_none()
        if my_team_id is None:
            return []
        result = await self.db.execute(
            select(Assistant.id, Assistant.name, Assistant.description).where(
                Assistant.team_id == my_team_id,
                Assistant.id != assistant_id,
                Assistant.workspace_id == workspace_id,
            )
        )
        return [TeammateRef(assistant_id=row.id, name=row.name, description=row.description) for row in result.all()]

    async def load_assistant_config(self, assistant_id: UUID, workspace_id: UUID) -> AssistantConfig | None:
        query = (
            select(Assistant)
            .options(selectinload(Assistant.knowledge_documents))
            .where(Assistant.id == assistant_id, Assistant.workspace_id == workspace_id)
        )

        result = await self.db.execute(query)
        assistant = result.scalar_one_or_none()

        if not assistant:
            return None

        teammates = await self._load_teammates(assistant_id, workspace_id)

        user_prompt = assistant.enhanced_system_prompt or assistant.system_prompt

        final_prompt = assemble_system_prompt(
            user_prompt,
            assistant.enabled_builtin_tools,
            has_knowledge_base=len(assistant.knowledge_documents) > 0 and assistant.vector_store_id is not None,
            custom_tools=assistant.tools,
            mode=PromptModeEnum.VOICE,
            voice=assistant.voice,
            team_members=[{"name": t.name, "description": t.description} for t in teammates],
            now=current_business_time(),
        )

        return AssistantConfig(
            workspace_id=assistant.workspace_id,
            assistant_id=assistant.id,
            team_id=assistant.team_id,
            teammates=teammates,
            name=assistant.name,
            system_prompt=final_prompt,
            raw_system_prompt=user_prompt,
            language=assistant.language,
            tools=assistant.tools,
            voice=assistant.voice,
            amplua=assistant.amplua,
            llm_model=assistant.llm_model,
            vad_mode=assistant.vad_mode,
            silence_timeout_seconds=assistant.silence_timeout_seconds,
            enabled_builtin_tools=assistant.enabled_builtin_tools,
            first_message_mode=assistant.first_message_mode,
            first_message=assistant.first_message,
            max_duration_seconds=assistant.max_duration_seconds,
            recording_enabled=assistant.recording_enabled,
            recording_consent_message=assistant.recording_consent_message,
            role_type=assistant.role_type,
            transcript_email_recipients=assistant.transcript_email_recipients,
            forward_phone_number=assistant.forward_phone_number,
            self_improve_enabled=assistant.self_improve_enabled,
            auto_retry_enabled=assistant.auto_retry_enabled,
            auto_retry_max_attempts=assistant.auto_retry_max_attempts,
            auto_retry_delay_minutes=assistant.auto_retry_delay_minutes,
            enabled_integration_connection_ids=assistant.enabled_integration_connection_ids,
            enabled_mcp_connection_ids=assistant.enabled_mcp_connection_ids,
        )


async def get_call_service(db: AsyncSession = Depends(get_db)) -> CallService:
    return CallService(db)
