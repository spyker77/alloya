import logging
import re
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from uuid import UUID

from fastapi import Depends
from sqlalchemy import Float, and_, case, func, literal, null, or_, select, text, true, tuple_, union_all
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, selectinload

from src.ai.prompt_assembler import CALL_CONTEXT_VARIABLE, assemble_system_prompt
from src.enums.campaign import ScheduleTypeEnum
from src.enums.common import CurrencyEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallOutcomeEnum,
    CallSearchFieldEnum,
    CallSessionStatusEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    InboundCallErrorEnum,
    MessageKindEnum,
    PhoneNumberStatusEnum,
    SentimentEnum,
    SpeakerEnum,
)
from src.handlers.call_helpers.telephony.livekit_sip_trunks import outbound_call_id, outbound_room_name
from src.infrastructure.db import get_db, lock_and_refresh, lock_row_keys, lock_shared_rows
from src.models.assistant import Assistant
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.message import Message
from src.models.phone_number import PhoneNumber
from src.models.workspace import Workspace
from src.schemas.assistant import can_transfer_to_human
from src.schemas.call import (
    AssistantConfig,
    AssistantConfigSnapshot,
    CallMatch,
    CallSummaryResponse,
    HangupResponse,
    QueueStatus,
    TeammateRef,
)
from src.schemas.dial import DialRequestIdentity
from src.schemas.live_events import LiveCallEndedData, LiveCallEndedEvent
from src.services.billing import can_workspace_make_calls
from src.services.call_session import CallSessionService
from src.services.call_state import cancel_pending_call, terminalize_call
from src.services.dial_errors import NoPhoneNumber
from src.services.live import publish_workspace_event
from src.services.phone_number import PhoneNumberService, outbound_phones
from src.services.telephony_termination import terminate_call_leg
from src.services.webhook import kick_webhook_dispatch
from src.utils.db_utils import paginate
from src.utils.phone import normalize_to_e164
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

CALL_NEVER_CONNECTED = "Звонок не состоялся — соединение не было установлено."
CALL_SETUP_FAILED = "Звонок не удалось начать из-за технической ошибки."


class CallSetupError(Exception):
    pass


CALL_SEARCH_TIMEOUT_SECONDS = 3
QUERY_CANCELED_SQLSTATE = "57014"
SEARCH_SESSION_GUARDS = text(
    "SELECT set_config('plan_cache_mode', 'force_custom_plan', true),"
    " set_config('statement_timeout', :statement_timeout, true)"
)


class CallSearchTimeout(Exception):
    pass


def _fold_yo(s: str) -> str:
    return s.replace("ё", "е").replace("Ё", "Е")


def _fold_yo_sql(col):
    return func.replace(func.replace(col, "ё", "е"), "Ё", "Е")


def _search_tsquery(search: str):
    words = re.findall(r"\w+", _fold_yo(search))
    if not words:
        return func.to_tsquery("russian", "")
    *head, last = words
    return func.to_tsquery("russian", " & ".join([*head, f"{last}:*"]))


def _call_list_load():
    fields = [getattr(Call, name) for name in CallSummaryResponse.model_fields if hasattr(Call, name)]
    return load_only(*fields, Call.summary, raiseload=True)


@dataclass(frozen=True)
class InboundCallResult:
    success: bool
    call: Call | None = None
    error_code: InboundCallErrorEnum | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class OutboundCallCreation:
    call: Call
    created: bool


class CallService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.session_service = CallSessionService(db)
        self.phone_service = PhoneNumberService(db)

    async def get_call_for_workspace(self, call_id: UUID, workspace_id: UUID) -> Call | None:
        result = await self.db.execute(
            select(Call)
            .options(selectinload(Call.messages.and_(Message.kind != MessageKindEnum.INTERNAL)))
            .execution_options(populate_existing=True)
            .where(
                Call.id == call_id,
                Call.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_call_evidence_for_workspace(
        self,
        call_id: UUID,
        workspace_id: UUID,
        include_transcript: bool,
        transcript_sequences: list[int] | None,
    ) -> Call | None:
        messages = and_(Message.speaker == SpeakerEnum.SYSTEM, Message.kind == MessageKindEnum.ACTION)
        if include_transcript or transcript_sequences is not None:
            speech = and_(
                Message.kind == MessageKindEnum.SPEECH,
                Message.speaker.in_((SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT, SpeakerEnum.OPERATOR)),
            )
            if transcript_sequences is not None:
                speech = and_(speech, Message.sequence.in_(transcript_sequences))
            messages = or_(messages, speech)
        result = await self.db.execute(
            select(Call)
            .where(Call.id == call_id, Call.workspace_id == workspace_id)
            .options(
                load_only(
                    Call.id,
                    Call.direction,
                    Call.called_number,
                    Call.status,
                    Call.duration,
                    Call.created_at,
                    Call.summary,
                    Call.client_reference,
                    Call.end_call_reason,
                    Call.outcome,
                    Call.outcome_extracted_data,
                    Call.sentiment,
                    Call.recording_key,
                    raiseload=True,
                ),
                selectinload(Call.messages.and_(messages)).load_only(
                    Message.sequence,
                    Message.created_at,
                    Message.speaker,
                    Message.kind,
                    Message.action_outcome,
                    Message.content,
                    Message.interrupted,
                    raiseload=True,
                ),
            )
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_outbound_call_for_bridge(self, session_id: str) -> Call | None:
        call_id = outbound_call_id(session_id)
        if call_id is None:
            return None
        call = (
            await lock_and_refresh(
                self.db,
                select(Call).where(
                    Call.id == call_id,
                    Call.direction == CallDirectionEnum.OUTGOING,
                    Call.status == CallStatusEnum.PROCESSING,
                ),
            )
        ).scalar_one_or_none()
        if call is not None and not call.call_sid:
            call.call_sid = outbound_room_name(call_id)
        await self.db.commit()
        return call

    async def hangup_call(self, call: Call) -> HangupResponse:
        terminated = await terminate_call_leg(call)
        if not terminated:
            logger.warning(f"Provider did not confirm termination of call {call.call_sid}")

        if await terminalize_call(self.db, call.id, CallStatusEnum.COMPLETED, EndCallReasonEnum.USER_HANGUP):
            logger.info(f"Call {call.call_sid} marked as completed")
        else:
            logger.info(f"Call {call.call_sid} already terminal — leaving the finalizer's record intact")
        return HangupResponse(
            status=CallStatusEnum.COMPLETED,
            call_sid=call.call_sid,
            provider_terminated=terminated,
        )

    async def cancel_call(self, call: Call) -> Call:
        await cancel_pending_call(self.db, call.id)
        await self.db.refresh(call, attribute_names=["status"])

        refreshed = await self.get_call_for_workspace(call.id, call.workspace_id)
        logger.info(f"Call {call.id} cancellation resolved as {call.status}")
        return refreshed or call

    @staticmethod
    def build_outbound_call(
        called_number: str,
        outgoing_number: str,
        assistant_id: UUID,
        team_id: UUID | None,
        assistant_config: dict,
        workspace_id: UUID,
        currency: CurrencyEnum,
        scheduled_at: datetime | None = None,
        schedule_type: ScheduleTypeEnum | None = None,
        phone_number_id: UUID | None = None,
        campaign_id: UUID | None = None,
        call_variables: dict | None = None,
        parent_call_id: UUID | None = None,
        retry_count: int = 0,
        client_reference: str | None = None,
    ) -> Call:
        if schedule_type is None:
            schedule_type = ScheduleTypeEnum.SCHEDULED if scheduled_at else ScheduleTypeEnum.IMMEDIATE
        return Call(
            direction=CallDirectionEnum.OUTGOING,
            called_number=normalize_to_e164(called_number),
            outgoing_number=normalize_to_e164(outgoing_number),
            assistant_id=assistant_id,
            team_id=team_id,
            assistant_config=assistant_config,
            workspace_id=workspace_id,
            currency=currency,
            phone_number_id=phone_number_id,
            client_reference=client_reference,
            campaign_id=campaign_id,
            call_variables=call_variables,
            parent_call_id=parent_call_id,
            retry_count=retry_count,
            schedule_type=schedule_type,
            scheduled_at=scheduled_at,
            status=CallStatusEnum.SCHEDULED if scheduled_at else CallStatusEnum.QUEUED,
        )

    @staticmethod
    async def finalize_unanswered_outbound(db: AsyncSession, call_id: UUID, end_reason: EndCallReasonEnum) -> bool:
        call = (
            await lock_and_refresh(
                db,
                select(Call).where(
                    Call.id == call_id,
                    Call.direction == CallDirectionEnum.OUTGOING,
                    Call.started_at.is_(None),
                    or_(
                        Call.status == CallStatusEnum.PROCESSING,
                        and_(
                            Call.status == CallStatusEnum.ERROR,
                            Call.end_call_reason == EndCallReasonEnum.HEARTBEAT_TIMEOUT,
                        ),
                    ),
                ),
            )
        ).scalar_one_or_none()
        if call is None or await db.scalar(
            select(CallSession.id).where(
                CallSession.call_id == call_id,
                CallSession.status == CallSessionStatusEnum.ACTIVE,
            )
        ):
            await db.commit()
            return False
        workspace_id = call.workspace_id
        call.status = CallStatusEnum.COMPLETED
        call.end_call_reason = end_reason
        call.call_sid = call.call_sid or outbound_room_name(call_id)
        call.error = None
        call.outcome = CallOutcomeEnum.NO_CONNECTION
        call.duration = 0
        call.ended_at = call.ended_at or utcnow()
        await CallSessionService(db).end_session(call_id, end_reason)
        await db.commit()
        await kick_webhook_dispatch()
        await publish_workspace_event(
            workspace_id,
            LiveCallEndedEvent(
                call_id=str(call_id),
                data=LiveCallEndedData(
                    status=CallStatusEnum.COMPLETED,
                    end_call_reason=end_reason,
                    duration=0,
                    outcome=CallOutcomeEnum.NO_CONNECTION,
                ),
            ),
        )
        return True

    async def find_by_client_reference(self, workspace_id: UUID, client_reference: str) -> Call | None:
        result = await self.db.execute(
            select(Call)
            .where(
                Call.workspace_id == workspace_id,
                Call.client_reference == client_reference,
            )
            .execution_options(populate_existing=True)
        )
        return result.scalars().first()

    async def create_outbound_call(
        self,
        called_number: str,
        outgoing_number: str,
        assistant_id: UUID,
        assistant_config: AssistantConfig,
        phone_number_id: UUID | None,
        scheduled_at: datetime | None = None,
        client_reference: str | None = None,
        call_variables: dict | None = None,
    ) -> OutboundCallCreation:
        workspace_id = assistant_config.workspace_id
        billing_currency = (
            await lock_row_keys(self.db, select(Workspace.billing_currency).where(Workspace.id == workspace_id))
        ).scalar_one()
        if phone_number_id is not None:
            source = outbound_phones(workspace_id).where(
                PhoneNumber.id == phone_number_id,
                PhoneNumber.phone_number == outgoing_number,
            )
            if (await lock_shared_rows(self.db, source)).scalar_one_or_none() is None:
                raise NoPhoneNumber()

        call = self.build_outbound_call(
            called_number=called_number,
            outgoing_number=outgoing_number,
            assistant_id=assistant_id,
            team_id=assistant_config.team_id,
            assistant_config=assistant_config.model_dump(mode="json"),
            workspace_id=assistant_config.workspace_id,
            currency=billing_currency,
            scheduled_at=scheduled_at,
            phone_number_id=phone_number_id,
            client_reference=client_reference,
            call_variables=call_variables,
        )
        values = {
            column.key: getattr(call, column.key) for column in Call.__table__.columns if column.key in vars(call)
        }
        if client_reference is not None:
            values["dial_request"] = DialRequestIdentity(
                called_number=call.called_number,
                assistant_id=assistant_id,
                phone_number_id=phone_number_id,
                scheduled_at=scheduled_at,
                context=(call_variables or {}).get(CALL_CONTEXT_VARIABLE),
            ).model_dump(mode="json")
        inserted = (
            await self.db.execute(
                pg_insert(Call)
                .values(values)
                .on_conflict_do_nothing(
                    index_elements=[Call.workspace_id, Call.client_reference],
                    index_where=Call.client_reference.is_not(None),
                )
                .returning(Call)
            )
        ).scalar_one_or_none()
        if inserted is None:
            await self.db.commit()
            existing = await self.find_by_client_reference(assistant_config.workspace_id, client_reference)
            if existing is None:
                raise CallSetupError()
            return OutboundCallCreation(existing, False)
        call = inserted
        if not scheduled_at:
            await self.session_service.acquire_slot(
                call_id=call.id,
                phone_number_id=phone_number_id,
                workspace_id=assistant_config.workspace_id,
            )
        else:
            await self.db.commit()

        logger.info(f"Created outbound call {call.id}" + (f", scheduled for {scheduled_at}" if scheduled_at else ""))
        return OutboundCallCreation(call, True)

    async def record_rejected_call(
        self,
        called_number: str,
        calling_number: str,
        call_sid: str,
        assistant_id: UUID,
        assistant_config: AssistantConfig,
        phone_number_id: UUID,
        reason: str,
    ) -> Call | None:
        existing = (await self.db.execute(select(Call).where(Call.call_sid == call_sid))).scalar_one_or_none()
        if existing is not None:
            return existing
        call = Call(
            direction=CallDirectionEnum.INCOMING,
            called_number=normalize_to_e164(called_number),
            outgoing_number=normalize_to_e164(calling_number),
            assistant_id=assistant_id,
            team_id=assistant_config.team_id,
            assistant_config=assistant_config.model_dump(mode="json"),
            workspace_id=assistant_config.workspace_id,
            phone_number_id=phone_number_id,
            status=CallStatusEnum.REJECTED,
            call_sid=call_sid,
            currency=(await self.db.get_one(Workspace, assistant_config.workspace_id)).billing_currency,
            duration=0,
            error=reason,
        )
        self.db.add(call)
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            return None
        logger.warning(f"Inbound call from {calling_number} to {called_number} REJECTED: {reason}")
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
        call = await self.db.scalar(
            pg_insert(Call)
            .values(
                direction=CallDirectionEnum.INCOMING,
                called_number=normalize_to_e164(called_number),
                outgoing_number=normalize_to_e164(calling_number),
                assistant_id=assistant_id,
                team_id=assistant_config.team_id,
                assistant_config=assistant_config.model_dump(mode="json"),
                workspace_id=assistant_config.workspace_id,
                phone_number_id=phone_number_id,
                status=CallStatusEnum.PROCESSING,
                call_sid=call_sid,
                currency=billing_currency,
            )
            .on_conflict_do_nothing(index_elements=[Call.call_sid], index_where=Call.call_sid.is_not(None))
            .returning(Call)
        )
        if call is None:
            return (await self.db.scalars(select(Call).where(Call.call_sid == call_sid))).one()

        await self.session_service.acquire_slot(
            call_id=call.id,
            phone_number_id=phone_number_id,
            workspace_id=assistant_config.workspace_id,
        )

        logger.info(f"Created incoming call {call.id}")
        return call

    async def process_inbound_call(
        self,
        called_number: str,
        calling_number: str,
        call_sid: str,
        trunk_id: str,
        platform_ingress: bool,
    ) -> InboundCallResult:
        phone_record = await self.phone_service.get_inbound_phone(called_number)

        if phone_record and (phone_record.sip_uri or phone_record.sip_inbound_trunk_id):
            admitted = bool(trunk_id and trunk_id == phone_record.sip_inbound_trunk_id)
        else:
            admitted = bool(trunk_id and platform_ingress)
        if not phone_record or not admitted:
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

        if not phone_record.workspace_id:
            return InboundCallResult(
                success=False,
                error_code=InboundCallErrorEnum.UNKNOWN_NUMBER,
                error_message="К сожалению, этот номер не настроен. Пожалуйста, обратитесь в поддержку.",
            )

        if not phone_record.assistant_id:
            return InboundCallResult(
                success=False,
                error_code=InboundCallErrorEnum.NO_ASSISTANT,
                error_message="Сервис не настроен. Пожалуйста, обратитесь в поддержку.",
            )

        assistant_config = await self.load_assistant_config(phone_record.assistant_id, phone_record.workspace_id)

        if not assistant_config:
            return InboundCallResult(
                success=False,
                error_code=InboundCallErrorEnum.ASSISTANT_NOT_FOUND,
                error_message="Сервис недоступен. Пожалуйста, попробуйте позже.",
            )

        allowed, block_reason = await can_workspace_make_calls(self.db, phone_record.workspace_id)
        if not allowed:
            await self.record_rejected_call(
                called_number=called_number,
                calling_number=calling_number,
                call_sid=call_sid,
                assistant_id=phone_record.assistant_id,
                assistant_config=assistant_config,
                phone_number_id=phone_record.id,
                reason=block_reason,
            )
            return InboundCallResult(
                success=False,
                error_code=InboundCallErrorEnum.BILLING_INACTIVE,
                error_message="Сервис временно недоступен.",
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
        updated_after: datetime | None = None,
        updated_after_id: UUID | None = None,
        created_after: datetime | None = None,
    ) -> tuple[list[Call], int]:
        filters = [Call.workspace_id == workspace_id]
        if created_after:
            filters.append(Call.created_at >= created_after)
        if status:
            filters.append(Call.status == status)
        if direction:
            filters.append(Call.direction == direction)
        if assistant_id:
            filters.append(Call.assistant_id == assistant_id)
        if sentiment:
            filters.append(Call.sentiment == sentiment)
        if updated_after is not None:
            if updated_after_id is not None:
                filters.append(tuple_(Call.updated_at, Call.id) > tuple_(updated_after, updated_after_id))
            else:
                filters.append(Call.updated_at > updated_after)
            query = (
                select(Call).options(_call_list_load()).where(*filters).order_by(Call.updated_at.asc(), Call.id.asc())
            )
            calls, total = await paginate(self.db, query, page=page, page_size=page_size)
            for c in calls:
                c.match = None
            return calls, total

        if not search or not search.strip():
            query = (
                select(Call).options(_call_list_load()).where(*filters).order_by(Call.created_at.desc(), Call.id.desc())
            )
            calls, total = await paginate(self.db, query, page=page, page_size=page_size)
            for c in calls:
                c.match = None
            return calls, total

        started = monotonic()
        try:
            calls, total = await self._search_calls(filters, search.strip(), page, page_size)
            return calls, total
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) != QUERY_CANCELED_SQLSTATE:
                raise
            elapsed = monotonic() - started
            await self.db.rollback()
            if elapsed < CALL_SEARCH_TIMEOUT_SECONDS:
                logger.warning(f"call_search_cancelled workspace_id={workspace_id} elapsed={elapsed:.2f}")
                raise
            logger.warning(f"call_search_timeout workspace_id={workspace_id} elapsed={elapsed:.2f}")
            raise CallSearchTimeout() from exc

    async def _search_calls(
        self,
        filters: list,
        search: str,
        page: int,
        page_size: int,
    ) -> tuple[list[Call], int]:
        await self.db.execute(SEARCH_SESSION_GUARDS, {"statement_timeout": f"{CALL_SEARCH_TIMEOUT_SECONDS}s"})
        ts_q = _search_tsquery(search)
        like_pat = f"%{search}%"
        phone_match = or_(Call.called_number.ilike(like_pat), Call.outgoing_number.ilike(like_pat))
        assistant_match = Call.assistant_config["name"].astext.ilike(like_pat)
        summary_match = Call.search_vector.bool_op("@@")(ts_q)
        msg_match = Message.search_vector.bool_op("@@")(ts_q)
        public_speech = and_(
            Message.kind == MessageKindEnum.SPEECH,
            Message.speaker.in_([SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT, SpeakerEnum.OPERATOR]),
        )

        summary_rank = func.ts_rank(Call.search_vector, ts_q)
        msg_rank = func.ts_rank(Message.search_vector, ts_q)
        unranked = literal(0.0, Float)

        branches = [
            select(
                Call.id.label("id"),
                Call.created_at.label("created_at"),
                (summary_rank * 2.0).label("rank"),
            ).where(*filters, summary_match),
            select(
                Message.call_id.label("id"),
                Call.created_at.label("created_at"),
                func.max(msg_rank).label("rank"),
            )
            .join(Call, Call.id == Message.call_id)
            .where(*filters, msg_match, public_speech)
            .group_by(Message.call_id, Call.created_at),
            select(
                Call.id.label("id"),
                Call.created_at.label("created_at"),
                unranked.label("rank"),
            ).where(*filters, assistant_match),
        ]
        if re.fullmatch(r"[\d\s+()\-]+", search):
            branches.append(
                select(
                    Call.id.label("id"),
                    Call.created_at.label("created_at"),
                    unranked.label("rank"),
                ).where(*filters, phone_match)
            )
        cand = union_all(*branches).subquery("cand")

        rank_sum = func.sum(cand.c.rank)
        ranked = (
            select(
                cand.c.id.label("id"),
                rank_sum.label("rank"),
                func.count().over().label("total"),
            )
            .group_by(cand.c.id, cand.c.created_at)
            .order_by(rank_sum.desc(), cand.c.created_at.desc(), cand.c.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
            .subquery("ranked")
        )

        best_msg = (
            select(Message.content.label("t_content"), Message.audio_offset_ms.label("t_offset"))
            .where(Message.call_id == Call.id, msg_match, public_speech)
            .order_by(msg_rank.desc(), Message.sequence.asc())
            .limit(1)
            .lateral("best_msg")
        )
        hl = "StartSel=<em>, StopSel=</em>, MaxFragments=1, MaxWords=14, MinWords=5, ShortWord=0"
        summary_text = func.coalesce(Call.summary, "").concat(" ").concat(func.coalesce(Call.outcome_summary, ""))
        summary_snippet = func.ts_headline("russian", _fold_yo_sql(summary_text), ts_q, hl)
        transcript_snippet = func.ts_headline("russian", _fold_yo_sql(best_msg.c.t_content), ts_q, hl)
        transcript_matched = best_msg.c.t_content.is_not(None)
        is_transcript = and_(~phone_match, ~summary_match, transcript_matched)
        match_field = case(
            (phone_match, literal(CallSearchFieldEnum.PHONE.value)),
            (summary_match, literal(CallSearchFieldEnum.SUMMARY.value)),
            (is_transcript, literal(CallSearchFieldEnum.TRANSCRIPT.value)),
            else_=literal(CallSearchFieldEnum.ASSISTANT.value),
        )
        match_snippet = case(
            (phone_match, null()),
            (summary_match, summary_snippet),
            (is_transcript, transcript_snippet),
            else_=null(),
        )
        match_offset = case((is_transcript, best_msg.c.t_offset), else_=null())

        final = (
            select(
                Call,
                match_field.label("m_field"),
                match_snippet.label("m_snippet"),
                match_offset.label("m_offset"),
                ranked.c.total.label("total"),
            )
            .options(_call_list_load())
            .join(ranked, ranked.c.id == Call.id)
            .outerjoin(best_msg, true())
            .where(*filters)
            .order_by(ranked.c.rank.desc(), Call.created_at.desc(), Call.id)
        )
        rows = (await self.db.execute(final)).all()
        if not rows:
            return [], 0 if page == 1 else await self._count_search_matches(cand)

        calls: list[Call] = []
        for call, m_field, m_snippet, m_offset, _ in rows:
            call.match = CallMatch(field=m_field, snippet=m_snippet, audio_offset_ms=m_offset)
            calls.append(call)
        return calls, rows[0].total

    async def _count_search_matches(self, cand) -> int:
        distinct_ids = select(cand.c.id).group_by(cand.c.id).subquery("distinct_ids")
        return (await self.db.execute(select(func.count()).select_from(distinct_ids))).scalar() or 0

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
        my_team_id = (
            await self.db.execute(select(Assistant.team_id).where(Assistant.id == assistant_id))
        ).scalar_one_or_none()
        if my_team_id is None:
            return []
        result = await self.db.execute(
            select(Assistant.id, Assistant.name, Assistant.description, Assistant.specialty)
            .where(
                Assistant.team_id == my_team_id,
                Assistant.id != assistant_id,
                Assistant.workspace_id == workspace_id,
            )
            .order_by(Assistant.name, Assistant.id)
        )
        return [
            TeammateRef(
                assistant_id=row.id,
                name=row.name,
                description=row.description,
                specialty=row.specialty,
            )
            for row in result.all()
        ]

    async def load_assistant_config(self, assistant_id: UUID, workspace_id: UUID) -> AssistantConfig | None:
        query = select(Assistant).where(Assistant.id == assistant_id, Assistant.workspace_id == workspace_id)

        result = await self.db.execute(query)
        assistant = result.scalar_one_or_none()

        if not assistant:
            return None

        teammates = await self._load_teammates(assistant_id, workspace_id)

        user_prompt = assistant.enhanced_system_prompt or assistant.system_prompt
        snapshot = AssistantConfigSnapshot(
            workspace_id=assistant.workspace_id,
            assistant_id=assistant.id,
            team_id=assistant.team_id,
            teammates=teammates,
            name=assistant.name,
            description=assistant.description,
            specialty=assistant.specialty,
            raw_system_prompt=user_prompt,
            voice=assistant.voice,
            amplua=assistant.amplua,
            enabled_builtin_tools=assistant.enabled_builtin_tools,
            first_message_mode=assistant.first_message_mode,
            first_message=assistant.first_message,
            recording_enabled=assistant.recording_enabled,
            recording_consent_message=assistant.recording_consent_message,
            role_type=assistant.role_type,
            transcript_email_recipients=assistant.transcript_email_recipients,
            forward_phone_number=assistant.forward_phone_number,
            self_improve_enabled=assistant.self_improve_enabled,
            enabled_integration_connection_ids=assistant.enabled_integration_connection_ids,
            enabled_mcp_connection_ids=assistant.enabled_mcp_connection_ids,
        )
        return await self.prepare_assistant_config(snapshot)

    async def prepare_assistant_config(self, snapshot: AssistantConfigSnapshot) -> AssistantConfig:
        has_knowledge_base = bool(
            await self.db.scalar(
                select(Assistant.id).where(
                    Assistant.id == snapshot.assistant_id,
                    Assistant.workspace_id == snapshot.workspace_id,
                    Assistant.vector_store_id.is_not(None),
                    Assistant.knowledge_documents.any(),
                )
            )
        )
        callback_allowed, _ = await can_workspace_make_calls(self.db, snapshot.workspace_id)
        prompt = assemble_system_prompt(
            snapshot.raw_system_prompt,
            has_knowledge_base=has_knowledge_base,
            can_transfer_to_human=can_transfer_to_human(snapshot.enabled_builtin_tools, snapshot.forward_phone_number),
            can_schedule_callback=callback_allowed,
            voice=snapshot.voice,
        )
        return AssistantConfig(**snapshot.model_dump(), system_prompt=prompt)


async def get_call_service(db: AsyncSession = Depends(get_db)) -> CallService:
    return CallService(db)
