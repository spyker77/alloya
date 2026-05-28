import logging
from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from twilio.twiml.voice_response import VoiceResponse

from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt
from src.enums.telephony import (
    AMDActionEnum,
    AnsweredByEnum,
    CallDirectionEnum,
    CallSessionStatusEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    InboundCallErrorEnum,
    PhoneNumberStatusEnum,
    SentimentEnum,
    TwilioCallStatusEnum,
    VoicemailActionEnum,
)
from src.infrastructure.db import get_db
from src.infrastructure.twilio import get_twilio_client
from src.models.assistant import Assistant
from src.models.call import Call
from src.models.phone_number import PhoneNumber
from src.models.workspace import Workspace
from src.schemas.call import AssistantConfig, HangupResponse, QueueStatus
from src.services.call_session import STALE_THRESHOLD_SECONDS, CallSessionService
from src.services.phone_number import PhoneNumberService
from src.utils.db_utils import paginate
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AMDResult:
    is_voicemail: bool
    action_taken: AMDActionEnum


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

    async def handle_amd_callback(self, call: Call, answered_by_raw: str) -> AMDResult:
        try:
            answered_by = AnsweredByEnum(answered_by_raw.lower().replace("-", "_"))
        except ValueError:
            answered_by = AnsweredByEnum.UNKNOWN

        call.answered_by = answered_by

        is_voicemail = answered_by in (
            AnsweredByEnum.MACHINE_START,
            AnsweredByEnum.MACHINE_END_BEEP,
            AnsweredByEnum.MACHINE_END_SILENCE,
        )

        if not is_voicemail:
            await self.db.commit()
            return AMDResult(is_voicemail=False, action_taken=AMDActionEnum.NONE)

        if not call.assistant_config:
            await self.db.commit()
            return AMDResult(is_voicemail=True, action_taken=AMDActionEnum.NONE)

        config = AssistantConfig(**call.assistant_config)
        action_taken = AMDActionEnum.NONE

        match config.voicemail_action:
            case VoicemailActionEnum.HANGUP:
                action_taken = await self._handle_voicemail_hangup(call)
            case VoicemailActionEnum.LEAVE_MESSAGE:
                action_taken = await self._handle_voicemail_leave_message(call, config.voicemail_message)
            case VoicemailActionEnum.CONTINUE:
                action_taken = AMDActionEnum.CONTINUE
                logger.info(f"Voicemail detected for call {call.id}, continuing with AI")

        await self.db.commit()

        return AMDResult(is_voicemail=True, action_taken=action_taken)

    async def _handle_voicemail_hangup(self, call: Call) -> AMDActionEnum:
        logger.info(f"Voicemail detected for call {call.id}, hanging up")
        try:
            client = get_twilio_client()
            await client.calls(call.call_sid).update_async(status=TwilioCallStatusEnum.COMPLETED)
        except Exception:
            logger.exception(f"Failed to hang up call {call.id}")
            return AMDActionEnum.HANGUP_FAILED

        call.status = CallStatusEnum.COMPLETED
        call.end_call_reason = EndCallReasonEnum.VOICEMAIL_DETECTED
        call.ended_at = utcnow()
        return AMDActionEnum.HANGUP

    async def _handle_voicemail_leave_message(self, call: Call, voicemail_message: str | None) -> AMDActionEnum:
        message = voicemail_message or "Hello, please call us back at your convenience."
        logger.info(f"Leaving voicemail message for call {call.id}")

        try:
            client = get_twilio_client()
            response = VoiceResponse()
            response.say(message)
            response.hangup()
            await client.calls(call.call_sid).update_async(twiml=str(response))
            return AMDActionEnum.LEFT_MESSAGE
        except Exception:
            logger.exception(f"Failed to leave voicemail for call {call.id}")
            return AMDActionEnum.LEAVE_MESSAGE_FAILED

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

        if call_status == TwilioCallStatusEnum.FAILED:
            call.status = CallStatusEnum.ERROR
            call.error = "Twilio call failed"
            call.end_call_reason = EndCallReasonEnum.ERROR
        else:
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

        logger.info(f"Call {call.id} finalized via Twilio callback (status={call_status})")

        return StatusCallbackResult(processed=True, previous_status=previous_status, new_status=call.status)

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
        billing_currency = (await self.db.get_one(Workspace, assistant_config.workspace_id)).billing_currency

        call = Call(
            direction=CallDirectionEnum.INCOMING,
            called_number=called_number,
            outgoing_number=calling_number,
            assistant_id=assistant_id,
            assistant_config=assistant_config.model_dump(mode="json"),
            workspace_id=assistant_config.workspace_id,
            phone_number_id=phone_number_id,
            status=CallStatusEnum.PROCESSING,
            call_sid=call_sid,
            currency=billing_currency,
        )
        self.db.add(call)
        await self.db.commit()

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

        query = select(Call).options(selectinload(Call.messages)).where(*conditions).order_by(Call.created_at.desc())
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
            .options(selectinload(Call.messages))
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
            .options(selectinload(Call.messages))
            .where(Call.workspace_id == workspace_id, Call.campaign_id == campaign_id)
            .order_by(Call.created_at.desc())
        )
        return await paginate(self.db, query, page=page, page_size=page_size)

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

        user_prompt = assistant.enhanced_system_prompt or assistant.system_prompt

        final_prompt = assemble_system_prompt(
            user_prompt,
            assistant.enabled_builtin_tools,
            has_knowledge_base=len(assistant.knowledge_documents) > 0,
            custom_tools=assistant.tools,
            mode=PromptModeEnum.VOICE,
            voice=assistant.voice,
        )

        return AssistantConfig(
            workspace_id=assistant.workspace_id,
            name=assistant.name,
            system_prompt=final_prompt,
            raw_system_prompt=user_prompt,
            language=assistant.language,
            tools=assistant.tools,
            voice=assistant.voice,
            llm_model=assistant.llm_model,
            temperature=assistant.temperature,
            vad_mode=assistant.vad_mode,
            silence_timeout_seconds=assistant.silence_timeout_seconds,
            enabled_builtin_tools=assistant.enabled_builtin_tools,
            first_message_mode=assistant.first_message_mode,
            first_message=assistant.first_message,
            max_duration_seconds=assistant.max_duration_seconds,
            voicemail_detection=assistant.voicemail_detection,
            voicemail_action=assistant.voicemail_action,
            voicemail_message=assistant.voicemail_message,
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
        )


async def get_call_service(db: AsyncSession = Depends(get_db)) -> CallService:
    return CallService(db)
