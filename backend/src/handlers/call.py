import asyncio
import base64
import contextlib
import logging
from collections.abc import Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, assert_never
from uuid import UUID

from fastapi import WebSocket
from fastapi.websockets import WebSocketDisconnect
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.ai.call_analyst import analyze_post_call
from src.ai.models import (
    POST_CALL_MODEL,
    STREAMING_STT_MODEL,
    Unit,
)
from src.ai.prompt_assembler import (
    CALL_CONTEXT_VARIABLE,
    DTMF_CAPTURE_HINT,
    DTMF_IVR_HINT,
    call_context_block,
    callback_context_block,
)
from src.enums.billing import CostCategoryEnum
from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.enums.compliance import ExternalObjectKindEnum
from src.enums.conversion import ConversionGoalEnum
from src.enums.live import WhisperDeliveryStatusEnum
from src.enums.telephony import (
    AudioSourceEnum,
    CallDirectionEnum,
    CallOutcomeEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    MessageKindEnum,
    SideActionEnum,
    SpeakerEnum,
    TurnPlacementEnum,
)
from src.handlers.call_helpers.audio import CallRecorder
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.constants import AUDIO, LIMITS, TIMEOUTS
from src.handlers.call_helpers.control_plane import ControlPlaneMixin
from src.handlers.call_helpers.dtmf import CallDTMFHandler
from src.handlers.call_helpers.events import EventDispatcher
from src.handlers.call_helpers.handover_transcript import HandoverTranscriber
from src.handlers.call_helpers.lifecycle import CallLifecycleManager
from src.handlers.call_helpers.lines import PROVIDER_STALLED_LINE
from src.handlers.call_helpers.messages import (
    MessageBuilder,
    MessageInput,
    TranscriptAction,
    is_meaningful_transcript,
    transcript_action,
)
from src.handlers.call_helpers.pcm_audio import PcmResampler, lin2ulaw, resample_pcm16, ulaw2lin
from src.handlers.call_helpers.persistence import persist_call_record, persist_recording, persist_turn_tape
from src.handlers.call_helpers.provider import WHISPER_PREFIX, provider_event
from src.handlers.call_helpers.realtime_provider import get_voice_provider
from src.handlers.call_helpers.response_lifecycle import ResponseCompletion
from src.handlers.call_helpers.response_output import CompletionStatusEnum, ResponseOrigin, ResponsePurposeEnum
from src.handlers.call_helpers.session import TELEPHONY_BYTES_PER_MS, build_opening_line
from src.handlers.call_helpers.state import (
    CallState,
    Handover,
    HangupState,
    HeardSourceEnum,
    TaskState,
)
from src.handlers.call_helpers.telephony.base import TelephonyControlClient, TelephonyProvider
from src.handlers.call_helpers.telephony.events import (
    TelephonyCallerVadEvent,
    TelephonyDTMFReceived,
    TelephonyMarkReceived,
    TelephonyMediaReceived,
    TelephonyPlayoutEvent,
    TelephonyStreamStarted,
)
from src.handlers.call_helpers.telephony.livekit_bridge import WS_CLOSE_CALLER_LEFT
from src.handlers.call_helpers.tool_runner import ToolCallRunner
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.handlers.call_helpers.turn_engine import (
    Intent,
    TruncateResponse,
    TurnEngine,
    send_truncate,
)
from src.infrastructure.db import db_context, lock_row_keys, lock_rows, lock_shared_rows
from src.infrastructure.storage import delete_file, get_file, recording_storage_key, save_file
from src.infrastructure.transcription import TranscriptUpdate, get_speech_transcriber
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.campaign import Campaign
from src.models.message import Message
from src.models.pending_external_deletion import PendingExternalDeletion
from src.models.phone_number import PhoneNumber
from src.models.workspace import Workspace
from src.schemas.assistant import can_transfer_to_human
from src.schemas.call import ACTION_RESULT_UNAVAILABLE, AssistantConfig, public_action_outcome
from src.schemas.live_events import (
    LiveCallEndedData,
    LiveCallEndedEvent,
    LiveCallStartedData,
    LiveCallStartedEvent,
    LiveCallStatusUpdateData,
    LiveCallStatusUpdateEvent,
    LiveTranscriptMessage,
    LiveTranscriptUpdateEvent,
)
from src.services.billing import (
    SETTLEMENT_FAILED_KEY,
    CallUsage,
    capture_call_billing,
    price_running_total,
    settle_call_usage,
)
from src.services.call_session import HEARTBEAT_INTERVAL_SECONDS, HEARTBEAT_RETRY_SECONDS, CallSessionService
from src.services.compliance import defer_external_deletion, recording_deletion_is_blocked
from src.services.conversion import emit_attributed_conversion
from src.services.cost_tracking import CostService
from src.services.demo import DEMO_WORKSPACE_SLUG
from src.services.live import LiveConnectionManager, publish_whisper_availability, publish_workspace_event
from src.services.phone_number import is_platform_number, outbound_phones
from src.services.telephony_cost import TransferLeg
from src.services.webhook import kick_webhook_dispatch
from src.taskiq.tasks.email import send_transcript_email_task
from src.taskiq.tasks.fraud import detect_fraud_task
from src.taskiq.tasks.notification import notify_workspace_new_call_task
from src.taskiq.tasks.reflection import reflect_on_call_task
from src.utils.phone import counterparty_number
from src.utils.text_utils import substitute_variables
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

RECORDING_STORAGE_TIMEOUT_SECONDS = 60

PROVIDER_SESSION_CLOSED_MESSAGE = "Сессия разговора закрыта — завершаем звонок"


def call_system_message(config: AssistantConfig, call: Call) -> str:
    variables = call.call_variables or {}
    system_prompt = config.system_prompt
    if variables:
        system_prompt = substitute_variables(system_prompt, variables)
    if call.parent_call_id is not None:
        system_prompt += callback_context_block(variables.get("callback_notes"))
    system_prompt += call_context_block(variables.get(CALL_CONTEXT_VARIABLE))
    system_prompt += DTMF_CAPTURE_HINT
    if call.direction == CallDirectionEnum.OUTGOING:
        system_prompt += DTMF_IVR_HINT
    return system_prompt


class CallWebSocketHandler(ControlPlaneMixin):
    state: CallState
    _cp_audio_rate = 8000
    _cp_bytes_per_ms = TELEPHONY_BYTES_PER_MS
    _cp_chunk_seconds = 0.02
    _cp_playback_lead_seconds = 0.0
    _cp_supports_dtmf = True
    _caller_resampler: PcmResampler | None = None
    _assistant_resampler: PcmResampler | None = None
    _call_end_monotonic: float | None = None

    def __init__(
        self,
        call_id: str,
        call: Call,
        websocket: WebSocket,
        assistant_config: AssistantConfig,
        telephony: TelephonyProvider,
        telephony_control: TelephonyControlClient,
        call_session: CallSession,
        live_manager: LiveConnectionManager | None = None,
    ) -> None:
        self.call_id = call_id
        self.call = call
        self.websocket = websocket
        self.assistant_config = assistant_config
        self.owning_config = assistant_config
        self.telephony = telephony
        self.telephony_control = telephony_control
        self.call_session = call_session
        self.live_manager = live_manager

        self.system_message = call_system_message(assistant_config, call)

        self.state = CallState()
        self._transcript_write_lock = asyncio.Lock()
        self.hangup_state = HangupState()
        self.tasks = TaskState()

        self.recorder: CallRecorder | None = None
        self.provider_ws: Any | None = None
        self.realtime = get_voice_provider()
        self.active_assistant_id = call.assistant_id
        self.pcm_mirror_warned: set[AudioSourceEnum] = set()
        self.handover_transcriber: HandoverTranscriber | None = None
        self.handover_offsets: dict[SpeakerEnum, tuple[int, int | None]] = {}
        self.clock = ConversationClock()
        self.turn = TurnEngine(self.clock.now)

        self.tools_executor = CallToolsExecutor(self)
        self.tool_runner = ToolCallRunner(
            self.handle_tool_call,
            f"Call {self.call_id}",
            self._cp_tool_generation,
            self._cp_capture_tool_authority,
        )
        self.lifecycle_manager = CallLifecycleManager(self)
        self.dtmf_handler = CallDTMFHandler(self)
        self._cp_init_caller_turns()

        self.event_dispatcher = EventDispatcher("Conversation")
        self._setup_event_handlers()

    def _setup_event_handlers(self) -> None:

        self.event_dispatcher.register(
            "conversation.item.input_audio_transcription.completed", self._handle_transcription
        )
        self.event_dispatcher.register("response.done", self.handle_response_done)
        self.event_dispatcher.register("response.output_text.delta", self._handle_output_text_delta_event)
        self.event_dispatcher.register("response.output_audio.delta", self._handle_audio_delta_event)
        self.event_dispatcher.register("session.updated", self._handle_session_debug_event)

    @asynccontextmanager
    async def _call_resources(self):
        try:
            if self.assistant_config.recording_enabled:
                self.recorder = CallRecorder()
                self.recorder.start()

            yield

        finally:
            self._capture_call_end()
            await self.unregister_whisper_listener()
            await self.finalize_call_once()
            self.tasks.cancel_all(False)
            self._cp_cancel_caller_turn_tasks()
            self._cancel_pending_control()
            self._cancel_control_tail()

    async def handle_call(self) -> None:
        logger.info(f"Starting WebSocket handler for call {self.call_id}")
        self.tasks.session_heartbeat = asyncio.create_task(self._session_heartbeat_loop())

        try:
            event = self.telephony.parse_event(await self.websocket.receive_text())
            if not isinstance(event, TelephonyStreamStarted):
                raise ValueError("Media stream must begin with its start frame")
            await self._handle_start_event(event)
            self.provider_ws = await self._cp_connect_fresh_session()
            self._cp_provider_task = asyncio.create_task(self.receive_from_provider())
            await self.initialize_session(self.provider_ws)
            await self._cp_provider_availability_changed()

            async with self._call_resources():
                await asyncio.gather(self.receive_from_caller(), self._cp_provider_drained())

        except Exception as e:
            logger.exception(f"Error in call handler for {self.call_id}")
            await self.finalize_call_with_error(str(e))
        finally:
            try:
                await self._cp_close_provider()
            finally:
                self.tasks.cancel_all(False)

    async def initialize_session(self, provider_ws) -> None:
        await self._cp_open_session(provider_ws)

    def _own_row_since_handover(self, speaker: SpeakerEnum) -> Message | None:
        for m in reversed(self.state.messages):
            if m.kind is MessageKindEnum.HANDOVER:
                return None
            if m.speaker == speaker:
                return m
        return None

    async def update_call_messages(self, message: MessageInput) -> bool:
        return await self._update_call_messages(message, None)

    async def _update_call_messages(self, message: MessageInput, origin: ResponseOrigin | None) -> bool:
        reserved = self._reserve_call_message(message, origin)
        if reserved is None:
            return False
        await self._cp_owned_history_write(self._write_reserved_call_message(message, reserved))
        return True

    async def _write_reserved_call_message(self, message: MessageInput, reserved: tuple[Message, bool]) -> None:
        row, replaces_open_turn = reserved
        async with self._transcript_write_lock:
            _, updated_at, _ = await self._persist_reserved_call_message(row, message, replaces_open_turn)
        await self._publish_live_transcript(row, message, updated_at, replaces_open_turn=replaces_open_turn)

    def _reserve_call_message(
        self,
        message: MessageInput,
        origin: ResponseOrigin | None,
    ) -> tuple[Message, bool] | None:
        open_turn = None
        if origin is not None and origin.history_sequence is not None:
            open_turn = self.state.messages[origin.history_sequence]
            if (
                open_turn.content == message.content
                and open_turn.citations == message.citations
                and open_turn.interrupted == message.interrupted
            ):
                return None
        elif self.state.messages and message.kind is MessageKindEnum.SPEECH:
            last_msg = self.state.messages[-1]
            match message.turn:
                case TurnPlacementEnum.INFERRED:
                    action = transcript_action(last_msg, message.speaker, message.content)
                    if action is TranscriptAction.DROP:
                        return None
                    open_turn = last_msg if action is TranscriptAction.REPLACE else None
                case TurnPlacementEnum.OPEN_TURN:
                    open_turn = self._own_row_since_handover(message.speaker)
                    if origin is None and open_turn is not None and open_turn.content == message.content:
                        return None
                case TurnPlacementEnum.NEW_TURN:
                    pass
                case _:
                    assert_never(message.turn)
        if open_turn is not None:
            open_turn.content = message.content
            open_turn.citations = message.citations
            open_turn.interrupted = message.interrupted
            if origin is not None:
                origin.history_sequence = open_turn.sequence
                origin.history = message
            return open_turn, True

        sequence = len(self.state.messages)
        row = Message(
            call_id=self.call.id,
            speaker=message.speaker,
            kind=message.kind,
            content=message.content,
            interrupted=message.interrupted,
            sequence=sequence,
            audio_offset_ms=message.audio_offset_ms,
            citations=message.citations,
            action_outcome=message.action_outcome.model_dump(mode="json") if message.action_outcome else None,
            created_at=utcnow(),
        )
        self.state.messages.append(row)
        if origin is not None:
            origin.history_sequence = sequence
            origin.history = message
        return row, False

    async def _persist_reserved_call_message(
        self,
        row: Message,
        message: MessageInput,
        replaces_open_turn: bool,
    ) -> tuple[Message, datetime | None, bool]:
        committed_at = None
        try:
            async with db_context() as db:
                if replaces_open_turn:
                    result = await db.execute(
                        update(Message)
                        .where(Message.id == row.id)
                        .values(
                            content=message.content,
                            interrupted=message.interrupted,
                            citations=message.citations,
                            updated_at=func.greatest(Message.updated_at + timedelta(microseconds=1), utcnow()),
                        )
                        .returning(Message.updated_at),
                        execution_options={"synchronize_session": False},
                    )
                    updated_at = result.scalar_one()
                else:
                    persisted = Message(
                        call_id=row.call_id,
                        speaker=message.speaker,
                        kind=message.kind,
                        content=message.content,
                        interrupted=message.interrupted,
                        sequence=row.sequence,
                        audio_offset_ms=message.audio_offset_ms,
                        citations=message.citations,
                        action_outcome=row.action_outcome,
                        created_at=row.created_at,
                    )
                    db.add(persisted)
                    await db.flush()
                    row.id = persisted.id
                await db.commit()
                if not replaces_open_turn:
                    updated_at = persisted.updated_at
                committed_at = updated_at
                row.updated_at = updated_at
        except Exception:
            logger.exception(f"Call {self.call_id} - transcript row not persisted; the call continues")
        return row, committed_at, replaces_open_turn

    def _cp_reserve_audio_history(self, message: MessageInput, origin: ResponseOrigin) -> Coroutine[Any, Any, None]:
        reserved = self._reserve_call_message(message, origin)
        return self._cp_persist_audio_history(message, reserved)

    async def _cp_persist_audio_history(
        self,
        message: MessageInput,
        reserved: tuple[Message, bool] | None,
    ) -> None:
        if reserved is None:
            return
        await self._write_reserved_call_message(message, reserved)

    async def _publish_live_transcript(
        self,
        msg: Message,
        message: MessageInput,
        updated_at: datetime | None,
        replaces_open_turn: bool,
    ) -> None:
        if not self.call.workspace_id or msg.kind is MessageKindEnum.INTERNAL:
            return
        outcome = public_action_outcome(msg.action_outcome)
        content = message.content
        if msg.kind is MessageKindEnum.ACTION:
            content = outcome.summary if outcome is not None else ACTION_RESULT_UNAVAILABLE
        event = LiveTranscriptUpdateEvent(
            call_id=str(self.call.id),
            message=LiveTranscriptMessage(
                speaker=msg.speaker.value,
                kind=msg.kind,
                message=content,
                interrupted=message.interrupted,
                audio_offset_ms=msg.audio_offset_ms,
                sequence=msg.sequence,
                replaces_open_turn=replaces_open_turn,
                created_at=msg.created_at,
                updated_at=updated_at,
                action_outcome=outcome,
            ),
        )
        self._cp_track_history(asyncio.create_task(publish_workspace_event(self.call.workspace_id, event)))

    async def swap_active_assistant(
        self,
        target_config: AssistantConfig,
        reason: str | None = None,
        confidence: float | None = None,
    ) -> None:
        self.assistant_config = target_config
        self.system_message = call_system_message(target_config, self.call)
        self.realtime = get_voice_provider()
        self.active_assistant_id = target_config.assistant_id
        self.tools_executor.retarget()
        self._cp_introduction_generation = self._cp_tool_generation()

        await self._record_config_segment(target_config, reason, confidence)
        await self._cp_push_active_config()
        await self.update_call_messages(MessageBuilder.handoff_message(target_config.name))

    def _callback_owner(self) -> tuple[Any, dict | None]:
        segments = self.call.assistant_config_history or []
        if not segments:
            return self.call.assistant_id, self.call.assistant_config
        return self.active_assistant_id, segments[-1]["config"]

    async def _record_config_segment(
        self,
        target_config: AssistantConfig,
        reason: str | None = None,
        confidence: float | None = None,
    ) -> None:
        history = list(self.call.assistant_config_history or [])
        if not history:
            history.append(
                {
                    "assistant_id": str(self.call.assistant_id) if self.call.assistant_id else None,
                    "name": (self.call.assistant_config or {}).get("name"),
                    "config": self.call.assistant_config,
                    "at": (self.call.started_at or utcnow()).isoformat(),
                }
            )
        history.append(
            {
                "assistant_id": str(target_config.assistant_id) if target_config.assistant_id else None,
                "name": target_config.name,
                "config": target_config.model_dump(mode="json"),
                "at": utcnow().isoformat(),
                "reason": reason,
                "confidence": confidence,
            }
        )
        self.call.assistant_config_history = history
        await persist_call_record(self.call)

    async def receive_from_caller(self) -> None:
        try:
            while True:
                try:
                    message = await self.websocket.receive_text()
                except RuntimeError:
                    self.hangup_state.media_lost = True
                    if not (self.hangup_state.own_teardown or self.state.finalized):
                        logger.warning(f"Media leg died before attach completed for call {self.call_id}")
                    self._capture_call_end()
                    await self.finalize_call_once()
                    return
                event = self.telephony.parse_event(message)
                if event is None:
                    continue

                match event:
                    case TelephonyStreamStarted():
                        await self._handle_start_event(event)
                    case TelephonyMediaReceived():
                        await self._handle_media_event(event)
                    case TelephonyMarkReceived():
                        await self._handle_mark_event(event)
                    case TelephonyDTMFReceived():
                        await self._handle_dtmf_event(event)
                    case TelephonyCallerVadEvent():
                        await self._cp_caller_vad_event(event.event)
                    case TelephonyPlayoutEvent():
                        await self._cp_own_playout(event.active)

        except WebSocketDisconnect as disconnect:
            if disconnect.code != WS_CLOSE_CALLER_LEFT:
                self.hangup_state.media_lost = True
                if self.hangup_state.own_teardown or self.state.finalized:
                    logger.info(f"Media stream closed after our own teardown for call {self.call_id}")
                else:
                    logger.warning(f"Media leg lost for call {self.call_id} (code {disconnect.code})")
            else:
                logger.info(f"Client disconnected for call {self.call_id}")
            self._capture_call_end()
            await self.finalize_call_once()

        except Exception:
            if not self.state.finalized:
                logger.exception(f"Error in receive_from_caller for call {self.call_id}")
                self._capture_call_end()
                await self.finalize_call_once()

    async def _handle_media_event(self, event: TelephonyMediaReceived) -> None:
        if event.track == "operator":
            await self._mirror_pcm(event.audio_payload, AudioSourceEnum.OPERATOR)
            return

        ws = self.provider_ws
        if (ws is not None and ws.state.name == "OPEN") or self._cp_session_suspended:
            self.state.latest_media_timestamp = event.timestamp

            await self._cp_caller_turns_frame(ulaw2lin(base64.b64decode(event.audio_payload)), 8000)

        await self._mirror_pcm(event.audio_payload, AudioSourceEnum.CALLER)

    async def _handle_start_event(self, event: TelephonyStreamStarted) -> None:
        if self.state.call_start_time is not None:
            return
        logger.info(f"Telephony stream started for call {self.call_id}: stream_id={event.stream_id}")
        async with db_context() as db:
            started_at = await capture_call_billing(db, self.call)
            await db.commit()
        self.state.call_start_time = started_at
        self.call.status = CallStatusEnum.PROCESSING
        await persist_call_record(self.call)
        await self._cp_negotiate_caller_voice_source(event.voice_events, event.echo_free_input, event.reference_voice)
        await kick_webhook_dispatch()

        try:
            if self.call.workspace_id:
                await publish_workspace_event(
                    self.call.workspace_id,
                    LiveCallStartedEvent(
                        call_id=str(self.call.id),
                        data=LiveCallStartedData(
                            called_number=self.call.called_number,
                            outgoing_number=self.call.outgoing_number,
                            direction=self.call.direction.value,
                            assistant_id=str(self.call.assistant_id) if self.call.assistant_id else None,
                            started_at=self.state.call_start_time.isoformat(),
                        ),
                    ),
                )
        except Exception:
            logger.warning(f"Failed to broadcast call started for {self.call_id}")

        self.tasks.call_timeout = asyncio.create_task(
            self.lifecycle_manager.enforce_max_call_length(LIMITS.MAX_CALL_LENGTH)
        )
        self.tasks.silence_monitor = asyncio.create_task(self._silence_monitor_loop())
        await self.register_whisper_listener()

        failsafe_delay = LIMITS.MAX_CALL_LENGTH + LIMITS.MASTER_FAILSAFE_BUFFER
        self.tasks.master_failsafe = asyncio.create_task(
            self.lifecycle_manager.master_failsafe_termination(failsafe_delay)
        )

    async def _session_heartbeat_loop(self) -> None:
        try:
            delay = HEARTBEAT_INTERVAL_SECONDS
            while True:
                await self.clock.wait(delay)
                try:
                    async with db_context() as db:
                        owned = await CallSessionService(db).heartbeat(self.call.id)
                except Exception:
                    delay = HEARTBEAT_RETRY_SECONDS
                    logger.info(f"Failed to send session heartbeat for call {self.call_id}, retrying in {delay}s")
                    continue
                delay = HEARTBEAT_INTERVAL_SECONDS
                if not owned:
                    if self.state.finalized:
                        return
                    logger.error(f"Call {self.call_id} lost its media-session lease")
                    self.hangup_state.media_lost = True
                    with contextlib.suppress(Exception):
                        await self.lifecycle_manager.terminate_call()
                    await self.lifecycle_manager.close_connections()
                    return
        except asyncio.CancelledError:
            pass

    async def register_whisper_listener(self) -> None:
        if not self.live_manager or not self.call.workspace_id:
            logger.warning(f"Call {self.call_id} - no live manager, supervisor whisper is unavailable")
            return
        await self.live_manager.add_whisper_listener(
            self.call.id,
            self.deliver_whisper,
            self.whisper_available,
            self.call.workspace_id,
        )
        if self.call.workspace_id:
            await publish_whisper_availability(self.call.workspace_id, self.call.id, self.whisper_available())

    async def unregister_whisper_listener(self) -> None:
        if not self.live_manager:
            return
        await self.live_manager.remove_whisper_listener(self.call.id, self.deliver_whisper)
        if self.call.workspace_id:
            await publish_whisper_availability(self.call.workspace_id, self.call.id, False)

    def whisper_available(self) -> bool:
        return (
            not self.state.finalized
            and not self.state.monitoring
            and self.provider_ws is not None
            and self.provider_ws.state.name == "OPEN"
        )

    async def _cp_provider_availability_changed(self) -> None:
        if self.call.workspace_id:
            await publish_whisper_availability(self.call.workspace_id, self.call.id, self.whisper_available())

    async def deliver_whisper(self, text: str) -> WhisperDeliveryStatusEnum:
        if not self.whisper_available():
            return WhisperDeliveryStatusEnum.UNAVAILABLE

        logger.info(f"Call {self.call_id} - Whisper received ({len(text)} chars)")

        if not await self._cp_inject_context(self.provider_ws, f"{WHISPER_PREFIX} {text}"):
            return WhisperDeliveryStatusEnum.FAILED
        await self.update_call_messages(MessageBuilder.whisper_message(text))
        return WhisperDeliveryStatusEnum.DELIVERED

    async def _cp_leg_speech_started(self) -> None:
        await self.handle_speech_started_event()

    async def _cp_leg_speech_stopped(self) -> None:
        await self.handle_speech_stopped_event()

    async def _cp_reset_caller_voice_source(self) -> None:
        await self.telephony.send_reset_vad(self.websocket)

    async def _cp_leg_forward_caller_pcm(self, pcm: bytes, rate: int) -> None:
        ws = self.provider_ws
        if ws is None or ws.state.name != "OPEN":
            return
        pcm24k = self._caller_upsampler().push(pcm) if rate == 8000 else resample_pcm16(pcm, rate, 24000)
        await self.realtime.send_audio(ws, pcm24k)

    async def _handle_mark_event(self, event: TelephonyMarkReceived) -> None:
        if self.state.marks_pending:
            self.state.marks_pending -= 1

    async def _handle_dtmf_event(self, event: TelephonyDTMFReceived) -> None:
        await self.dtmf_handler.handle_digit(event.digit, self.provider_ws)

    async def receive_from_provider(self) -> None:
        await self._cp_pump_provider()

    async def _cp_dispatch_provider_event(self, raw_message: str | bytes | dict) -> None:
        response = provider_event(raw_message)
        self.tape.note_provider(self.clock.now(), self._cp_caller_turns, response)
        kind = response.get("type", "")
        if not self._cp_response_event_is_current(response):
            return
        if kind == "response.audio.unit_done":
            self._cp_on_audio_unit_done(response)
            return
        if kind == "response.created":
            self._assistant_downsampler().reset()
            await self._cp_on_response_created(response)
        if kind in ("response.audio.delta", "response.output_audio.delta") and (
            self.state.finalized or self._cp_ending or self.turn.is_audio_dropped(response.get("item_id"))
        ):
            return
        if kind != "response.done":
            self.turn.mark_provider_event(kind)
        response = await self._normalize_conversation_event(response)
        await self.event_dispatcher.dispatch(response.get("type", ""), response)

    async def _cp_on_receive_fatal(self) -> None:
        if self.hangup_state.requested or self.hangup_state.closing:
            return
        await self.update_call_messages(MessageBuilder.system_message(PROVIDER_SESSION_CLOSED_MESSAGE))
        self.hangup_state.provider_error = True
        await self.request_hangup()

    def _caller_upsampler(self) -> PcmResampler:
        if self._caller_resampler is None:
            self._caller_resampler = PcmResampler(8000, 24000)
        return self._caller_resampler

    def _assistant_downsampler(self) -> PcmResampler:
        if self._assistant_resampler is None:
            self._assistant_resampler = PcmResampler(24000, 8000)
        return self._assistant_resampler

    async def _normalize_conversation_event(self, msg: dict) -> dict:
        event_type = msg.get("type", "")
        response_id = (msg.get("response") or {}).get("id") if event_type == "response.done" else msg.get("response_id")
        if self._cp_active_response_id and response_id and response_id != self._cp_active_response_id:
            return (
                {**msg, "delta": ""} if event_type in ("response.audio.delta", "response.output_audio.delta") else msg
            )
        if event_type == "response.done":
            try:
                self._assistant_downsampler().finish()
            except ValueError:
                self.turn.release_failed = True
            if self.turn.release_failed:
                return {**msg, "response": {**msg["response"], "status": CompletionStatusEnum.FAILED}}

        if event_type in ("response.audio.delta", "response.output_audio.delta"):
            audio_b64 = msg.get("delta", "")
            if audio_b64:
                try:
                    pcm_data = base64.b64decode(audio_b64, validate=True)
                    pcm8k = self._assistant_downsampler().push(pcm_data)
                    mulaw = lin2ulaw(pcm8k)
                    return {
                        **msg,
                        "type": "response.output_audio.delta",
                        "delta": base64.b64encode(mulaw).decode(),
                    }
                except Exception as e:
                    logger.warning(f"PCM→μ-law conversion failed for call {self.call_id}: {e}")
                    self.turn.release_failed = True
                    self.turn.suppress_audio()
                    return {**msg, "type": "response.output_audio.delta", "delta": ""}

        return msg

    async def _handle_transcription(self, response: dict[str, Any]) -> None:
        await self._cp_ingest_caller_transcript(response)

    async def _cp_commit_caller_turn(
        self,
        text: str,
        placement: TurnPlacementEnum,
        started_at: float | None,
        revision: bool,
    ) -> None:
        logger.info(f"Call {self.call_id} - User transcript ({len(text)} chars)")
        audio_offset = self.state.speech.last_speech_start_offset_ms
        if audio_offset is None and self.recorder:
            audio_offset = self.recorder.get_offset_ms()
        message = MessageBuilder.caller_message(text, audio_offset_ms=audio_offset, turn=placement)
        reserved = self._reserve_call_message(message, None)
        if reserved is not None:
            row, _ = reserved
            self._cp_conversation_context().remember_caller_start(row.sequence, started_at, revision)
            await self._cp_owned_history_write(self._write_reserved_call_message(message, reserved))

    async def _clear_carrier_queue(self) -> None:
        if not self.state.finalized:
            await self.telephony.send_clear(self.websocket)
        self.state.marks_pending = 0

    async def _cp_discard_queued_playback(self) -> None:
        await self._clear_carrier_queue()

    async def _handle_output_text_delta_event(self, response: dict[str, Any]) -> None:
        self.turn.on_text_delta(response.get("delta", ""))

    async def _handle_audio_delta_event(self, response: dict[str, Any]) -> None:
        if "delta" in response:
            await self._cp_caller_turns_reply_started()
            if self.turn.audio_suppressed:
                return
            await self.handle_audio_delta(response)

    def _cp_leg_note_confirmed_talk_over(self, spoke_at: float) -> None:
        self.state.speech.started_count += 1
        if self.recorder:
            since_ms = int((self.clock.now() - spoke_at) * 1000)
            self.state.speech.last_speech_start_offset_ms = max(0, self.recorder.get_offset_ms() - since_ms)

    @property
    def _cp_call_direction(self) -> CallDirectionEnum:
        return self.call.direction

    @property
    def _cp_leg_echo_free_input(self) -> bool:
        return False

    async def handle_speech_stopped_event(self) -> None:
        now = self.clock.now()
        self.turn.on_speech_stopped()
        self.state.speech.last_speech_end_monotonic = now
        self.clock.mark_activity()

    async def _handle_session_debug_event(self, response: dict[str, Any]) -> None:
        await self._cp_on_session_updated()

    async def handle_response_done(self, response: dict[str, Any]) -> None:
        await self._cp_finish_response(response)

    @property
    def _cp_tools(self):
        return self.tools_executor.tools

    def _cp_injected_message(self, text: str) -> MessageInput:
        offset = self.recorder.get_offset_ms() if self.recorder else None
        return MessageBuilder.assistant_message(text, audio_offset_ms=offset)

    async def _cp_commit_assistant_turn(self, text: str, citations: list | None, interrupted: bool) -> None:
        logger.info(f"Call {self.call_id} - Assistant response ({len(text)} chars)")
        audio_offset = self.state.response_start_offset_ms
        if audio_offset is None and self.recorder:
            audio_offset = self.recorder.get_offset_ms()
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        await self._cp_record_response_history(
            replace(
                MessageBuilder.assistant_message(text, audio_offset_ms=audio_offset, citations=citations),
                interrupted=interrupted,
            ),
            origin,
        )

    async def _cp_commit_response_history(self, message: MessageInput, origin: ResponseOrigin | None) -> None:
        if origin is None:
            await self.update_call_messages(message)
        else:
            await self._update_call_messages(message, origin)

    async def _cp_record_response_usage(self, completion: ResponseCompletion) -> None:
        now_mono = self.clock.now()
        if (
            not self.state.finalized
            and self.call.workspace_id
            and (now_mono - self.state.last_running_cost_monotonic >= TIMEOUTS.RUNNING_COST_BROADCAST_INTERVAL)
            and (self.tasks.running_cost is None or self.tasks.running_cost.done())
        ):
            self.state.last_running_cost_monotonic = now_mono
            elapsed = (utcnow() - self.state.call_start_time).total_seconds() if self.state.call_start_time else 0
            self.tasks.running_cost = asyncio.create_task(self._publish_running_cost(self._usage(int(elapsed))))

    async def _publish_running_cost(self, usage: CallUsage) -> None:
        try:
            running_cost = await price_running_total(usage)
            if not self.state.finalized:
                await publish_workspace_event(
                    self.call.workspace_id,
                    LiveCallStatusUpdateEvent(
                        call_id=str(self.call.id),
                        data=LiveCallStatusUpdateData(billed_cost=running_cost, currency=self.call.currency),
                    ),
                )
        except Exception as e:
            logger.info(f"Failed to broadcast running cost for call {self.call_id}: {e}")

    async def handle_tool_call(self, item: dict[str, Any], is_current: Callable[[], bool]) -> None:
        await self.tools_executor.handle_tool_call(item, is_current)

    @property
    def _cp_conversation_cost_category(self) -> CostCategoryEnum:
        return CostCategoryEnum.REALTIME_TOKENS

    @property
    def _cp_vector_store_id(self) -> str | None:
        dispatcher = self.tools_executor.dispatcher
        return dispatcher.vector_store_id if dispatcher else None

    async def _cp_create_callback(
        self,
        callback_dt: datetime,
        notes: str | None,
        target_number: str | None,
        rescheduling: bool,
    ) -> bool:
        try:
            call = self.call
            if call.direction == CallDirectionEnum.INCOMING:
                called_number, outgoing_number = call.outgoing_number, call.called_number
            else:
                called_number, outgoing_number = call.called_number, call.outgoing_number
            if target_number is not None:
                called_number = target_number
            variables = dict(call.call_variables or {})
            if notes:
                variables["callback_notes"] = notes
            owner_id, owner_config = self._callback_owner()
            async with db_context() as db:
                if (
                    await lock_row_keys(db, select(Workspace.id).where(Workspace.id == call.workspace_id))
                ).scalar_one_or_none() is None:
                    return False
                if call.campaign_id is not None:
                    campaign = select(Campaign.status).where(
                        Campaign.id == call.campaign_id,
                        Campaign.workspace_id == call.workspace_id,
                    )
                    if (await lock_shared_rows(db, campaign)).scalar_one_or_none() in (
                        None,
                        CampaignStatusEnum.STOPPED,
                    ):
                        return False
                phone_id = call.phone_number_id
                if phone_id is not None or not is_platform_number(outgoing_number):
                    candidates = (
                        outbound_phones(call.workspace_id)
                        .order_by(
                            (PhoneNumber.phone_number == outgoing_number).desc(), PhoneNumber.created_at, PhoneNumber.id
                        )
                        .limit(1)
                    )
                    phone = (await lock_shared_rows(db, candidates)).scalar_one_or_none()
                    if phone is None:
                        return False
                    phone_id, outgoing_number = phone.id, phone.phone_number
                if rescheduling and await self._move_scheduled_callback(
                    db,
                    called_number,
                    callback_dt,
                    variables,
                    phone_id,
                    outgoing_number,
                ):
                    logger.info(f"Call {self.call_id} - Callback moved to {callback_dt:%Y-%m-%d %H:%M}")
                    return True
                db.add(
                    Call(
                        direction=CallDirectionEnum.OUTGOING,
                        called_number=called_number,
                        outgoing_number=outgoing_number,
                        workspace_id=call.workspace_id,
                        assistant_id=owner_id,
                        team_id=call.team_id,
                        assistant_config=owner_config,
                        campaign_id=call.campaign_id,
                        call_variables=variables,
                        parent_call_id=call.id,
                        retry_count=0,
                        phone_number_id=phone_id,
                        schedule_type=ScheduleTypeEnum.SCHEDULED,
                        scheduled_at=callback_dt,
                        status=CallStatusEnum.SCHEDULED,
                        currency=call.currency,
                    )
                )
                await db.commit()
            logger.info(f"Call {self.call_id} - Callback scheduled for {callback_dt:%Y-%m-%d %H:%M}")
            return True
        except Exception:
            logger.exception(f"Call {self.call_id} - Failed to schedule callback")
            return False

    async def _cp_drop_callback(self) -> bool:
        try:
            async with db_context() as db:
                pending = (
                    await lock_rows(
                        db,
                        select(Call).where(
                            Call.parent_call_id == self.call.id,
                            Call.status == CallStatusEnum.SCHEDULED,
                            Call.schedule_type == ScheduleTypeEnum.SCHEDULED,
                        ),
                        Call,
                    )
                ).scalar_one_or_none()
                if pending is None:
                    return False
                pending.status = CallStatusEnum.CANCELLED
                await db.commit()
            return True
        except Exception:
            logger.exception(f"Call {self.call_id} - Failed to cancel the scheduled callback")
            return False

    async def _move_scheduled_callback(
        self,
        db: AsyncSession,
        called_number: str,
        callback_dt: datetime,
        variables: dict[str, Any],
        phone_id: UUID | None,
        outgoing_number: str,
    ) -> bool:
        pending = (
            await lock_rows(
                db,
                select(Call).where(
                    Call.parent_call_id == self.call.id,
                    Call.status == CallStatusEnum.SCHEDULED,
                    Call.schedule_type == ScheduleTypeEnum.SCHEDULED,
                ),
                Call,
            )
        ).scalar_one_or_none()
        if pending is None:
            return False
        pending.scheduled_at = callback_dt
        pending.phone_number_id = phone_id
        pending.outgoing_number = outgoing_number
        pending.called_number = called_number
        pending.call_variables = {**(pending.call_variables or {}), **variables}
        await db.commit()
        return True

    @property
    def _cp_label(self) -> str:
        return f"Call {self.call_id}"

    @property
    def _cp_ending(self) -> bool:
        return self.hangup_state.requested

    @property
    def _cp_cost_call_id(self):
        return self.call.id

    async def _cp_swap(
        self,
        target_config: AssistantConfig,
        reason: str | None = None,
        confidence: float | None = None,
    ) -> None:
        await self.swap_active_assistant(target_config, reason, confidence)

    async def _cp_supersede_playback(self) -> None:
        self._cp_stop_self_speech()
        item = self.turn.discard_active()
        if item is None:
            await self._clear_carrier_queue()
            return
        await self._truncate_and_clear(item)

    def _cp_tool_generation(self) -> int:
        return self.tools_executor.generation

    @property
    def _cp_tool_dispatcher(self):
        return self.tools_executor._ensure_dispatcher()

    async def _cp_record_tool_message(self, message: MessageInput) -> None:
        await self.update_call_messages(message)

    async def _cp_prewarm_tools(self, target_config: AssistantConfig) -> None:
        await self.tools_executor.prewarm(target_config)

    async def _cp_tick_input_channels(self) -> None:
        await self.dtmf_handler.tick(self.provider_ws)

    def _cp_opening_line(self) -> str | None:
        return build_opening_line(self.assistant_config, self.call.call_variables, self.call.parent_call_id is not None)

    async def _cp_push_session_update(
        self,
        ws,
        system_message: str,
    ) -> None:
        tools = await self.tools_executor.build_tools_list()
        session_update = self.realtime.build_session_update(
            config=self.assistant_config,
            system_message=system_message,
            tools=tools,
        )
        await self.realtime.send(ws, session_update)

    @property
    def _cp_call_over(self) -> bool:
        return self.state.finalized or self.hangup_state.requested or self.hangup_state.closing

    async def _cp_end_for_silence(self, silence_timeout: int) -> None:
        logger.info(f"Call {self.call_id} - Silence timeout reached ({silence_timeout}s)")
        await self.update_call_messages(
            MessageBuilder.system_message(f"Silence timeout ({silence_timeout}s) - ending call")
        )
        self.hangup_state.silence_timeout = True
        await self.request_hangup()

    async def _silence_monitor_loop(self) -> None:
        await self._cp_silence_monitor_loop()

    async def _cp_apply_end(self) -> None:
        logger.info(f"Call {self.call_id} - *** CONTROL END ***")
        await self.request_hangup()

    @property
    def _cp_can_escalate(self) -> bool:
        config = self.assistant_config
        return can_transfer_to_human(config.enabled_builtin_tools, config.forward_phone_number)

    async def _cp_apply_escalate(self) -> None:
        ws = self.provider_ws
        origin = (self._cp_tool_generation(), self._cp_caller_turns)
        playback_generation = self._cp_playback_generation
        config = self.assistant_config
        phone = config.forward_phone_number
        if not can_transfer_to_human(config.enabled_builtin_tools, phone):
            logger.warning(f"Call {self.call_id} - escalation requested but human transfer is unavailable")
            await self.update_call_messages(
                MessageBuilder.transfer_failed_message(
                    "Перевод на человека отключён" if phone else "Номер для переадресации не настроен."
                )
            )
            return
        logger.info(f"Call {self.call_id} - *** CONTROL ESCALATE -> operator ***")
        await self.lifecycle_manager.drain_playback()
        if playback_generation != self._cp_playback_generation or not self._cp_side_action_current(ws, origin):
            return
        await self.tools_executor.execute_transfer(phone)

    @property
    def _cp_caller_number(self) -> str | None:
        call = self.call
        return counterparty_number(call.direction, call.called_number, call.outgoing_number)

    async def _cp_on_reopen_failure(self) -> None:
        self.hangup_state.provider_error = True
        await self.finalize_call_once()

    async def _cp_send_audio_chunk(self, pcm: bytes, rate: int, item_id: str | None) -> bool:
        return await self._emit_audio_frame(base64.b64encode(lin2ulaw(pcm)).decode())

    async def _mirror_pcm(self, mulaw_b64: str, source: AudioSourceEnum) -> None:
        try:
            pcm16 = ulaw2lin(base64.b64decode(mulaw_b64))
            if self.recorder:
                self.recorder.enqueue(source, pcm16)
            if self.handover_transcriber:
                self.handover_transcriber.feed(source, pcm16)
            if self.live_manager:
                await self.live_manager.publish_audio(self.call.id, base64.b64encode(pcm16).decode())
        except Exception as e:
            if source not in self.pcm_mirror_warned:
                self.pcm_mirror_warned.add(source)
                logger.warning(
                    f"{source} audio frame dropped for call {self.call_id}: {e} (further drops this call suppressed)"
                )

    async def _emit_audio_frame(self, delta: str) -> bool:
        if not await self.telephony.send_audio(self.websocket, delta):
            return False
        with contextlib.suppress(Exception):
            self.hangup_state.last_audio_out_monotonic = self.clock.now()
        await self._mirror_pcm(delta, AudioSourceEnum.ASSISTANT)
        with contextlib.suppress(Exception):
            await self.send_mark()
        return True

    async def handle_audio_delta(self, response: dict[str, Any]) -> None:
        if self.state.finalized or self._cp_ending:
            return
        item_id = response.get("item_id")
        if item_id and item_id == self.turn.discarded_item_id:
            return
        gated = self._cp_gate_response_audio(item_id, response["delta"])
        if gated is not None:
            for intent in gated:
                if isinstance(intent, TruncateResponse):
                    await self._send_zero_truncate(intent.item_id)
            return
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        offset = self.recorder.get_offset_ms() if self.recorder else None
        if origin is not None:
            origin.audio_admitted = True
        if not await self._emit_audio_frame(response["delta"]):
            return
        if self.state.finalized or (origin is not None and not self._cp_response_origin_is_current(origin)):
            self._cp_record_delivered_interruption(origin, offset)
            return
        if self.turn.is_audio_dropped(item_id):
            return

        self._cp_note_audio_delivery(origin, ulaw2lin(base64.b64decode(response["delta"])), AUDIO.SAMPLE_RATE, item_id)

        self.clock.mark_activity()

        if self.turn.account_audio_out(item_id, response["delta"]):
            self.state.response_start_timestamp = self.state.latest_media_timestamp
            self.state.response_start_offset_ms = self.recorder.get_offset_ms() if self.recorder else None
        self._cp_hold_through_playback()

    async def handle_speech_started_event(self) -> None:
        self.state.speech.started_count += 1
        self.state.speech.last_speech_start_offset_ms = self.recorder.get_offset_ms() if self.recorder else None
        if self._cp_hold_unheard_generation():
            return
        origin = self._cp_on_caller_speech()
        cut = next((i for i in self.turn.on_speech_started() if isinstance(i, TruncateResponse)), None)
        if cut is None:
            await self._clear_carrier_queue()
        elif cut.audio_end_ms == 0 and not self.turn.audio_forwarded:
            await self._send_zero_truncate(cut.item_id)
            await self._clear_carrier_queue()
        else:
            await self._truncate_and_clear(cut.item_id)
        await self._cp_amend_interrupted_history(origin)

    async def _send_zero_truncate(self, item: str) -> None:
        await send_truncate(self.provider_ws, TruncateResponse(item, 0), self._cp_label, self.realtime.send)

    async def _deliver_released_audio(self, released: list[Intent]) -> tuple[bool, int | None]:
        if self.state.finalized or self._cp_ending:
            return False, None
        self.state.response_start_timestamp = self.state.latest_media_timestamp
        offset = self.recorder.get_offset_ms() if self.recorder else None
        self.state.response_start_offset_ms = offset
        return await self._cp_deliver_released_audio(released, offset)

    async def _cp_send_response_audio(self, delta: str) -> bool:
        return await self._emit_audio_frame(delta)

    def _cp_response_pcm(self, delta: str) -> bytes:
        return ulaw2lin(base64.b64decode(delta))

    async def _truncate_and_clear(self, item: str) -> None:
        started = self.state.response_start_timestamp
        self.turn.heard_ms = max(0, self.state.latest_media_timestamp - started) if started is not None else 0
        if self.provider_ws:
            await send_truncate(
                self.provider_ws,
                TruncateResponse(item, self.turn.heard_ms),
                self._cp_label,
                self.realtime.send,
            )

        await self._clear_carrier_queue()
        self.state.response_start_timestamp = None

    async def send_mark(self) -> None:
        if (
            self.telephony.stream_id
            and not self.state.finalized
            and await self.telephony.send_mark(self.websocket, "responsePart")
        ):
            self.state.marks_pending += 1

    async def enter_monitor_mode(self, to_number: str) -> None:
        if self.state.monitoring:
            return
        self.state.monitoring = True
        self.state.handover = Handover(
            to=to_number,
            started_monotonic=self.clock.now(),
            recording_offset_ms=self.recorder.get_offset_ms() if self.recorder else None,
        )
        await self.unregister_whisper_listener()
        if self.tasks.silence_monitor and not self.tasks.silence_monitor.done():
            self.tasks.silence_monitor.cancel()
        provider_ws, self.provider_ws = self.provider_ws, None
        if provider_ws is not None:
            with contextlib.suppress(Exception):
                await provider_ws.close()
        self.handover_transcriber = HandoverTranscriber(
            call_id=self.call_id,
            sample_rate=AUDIO.SAMPLE_RATE,
            on_update=self._commit_handover_transcript,
            transcriber=get_speech_transcriber(),
        )
        logger.info(f"Call {self.call_id} - *** MONITORING *** AI silent, transcribing the human conversation")

    async def _record_transcription_cost(self, billed_seconds: float) -> None:
        if billed_seconds <= 0:
            return
        try:
            await CostService.record_cost(
                workspace_id=self.call.workspace_id,
                call_id=self.call.id,
                category=CostCategoryEnum.HANDOVER_TRANSCRIPTION,
                model=STREAMING_STT_MODEL,
                units={Unit.INPUT_AUDIO_SECOND: billed_seconds},
            )
        except Exception:
            logger.warning(f"Call {self.call_id} - {billed_seconds}s of transcription went unmetered", exc_info=True)

    async def _commit_handover_transcript(self, speaker: SpeakerEnum, stream_id: int, update: TranscriptUpdate) -> None:
        if not is_meaningful_transcript(update.text):
            return
        previous = self.handover_offsets.get(speaker)
        if previous is not None and previous[0] == stream_id:
            turn_open = True
            offset = previous[1]
        else:
            turn_open = False
            offset = self.recorder.get_offset_ms() if self.recorder else None
        written = await self.update_call_messages(
            MessageBuilder.live_speech_message(
                speaker=speaker,
                content=update.text,
                audio_offset_ms=offset,
                turn=TurnPlacementEnum.OPEN_TURN if turn_open else TurnPlacementEnum.NEW_TURN,
            )
        )
        if update.is_final:
            self.handover_offsets.pop(speaker, None)
        elif written:
            self.handover_offsets[speaker] = (stream_id, offset)

    async def request_hangup(self) -> None:
        if self.hangup_state.requested or self.hangup_state.closing:
            return
        self.hangup_state.closing = True
        await self.lifecycle_manager.request_hangup()

    async def _persist_call_safe(self) -> None:
        try:
            await persist_call_record(self.call)
        except Exception:
            logger.exception(f"Failed to persist call record for {self.call_id}")

    async def _persist_turn_tape_safe(self) -> None:
        try:
            await persist_turn_tape(self.call.id, self.tape.to_list())
        except Exception:
            logger.exception(f"Failed to persist the turn tape for {self.call_id}")

    def _usage(self, seconds: int) -> CallUsage:
        return CallUsage(workspace_id=self.call.workspace_id, call_id=self.call.id, seconds=seconds)

    async def _bill_and_settle(self) -> None:
        try:
            self.call.billed_cost = await settle_call_usage(self._usage(self.call.duration))
        except Exception:
            logger.exception(f"Failed to settle call {self.call_id} — left unbilled for review")
            self.call.billed_cost = None
            self.call.cost_details[SETTLEMENT_FAILED_KEY] = True
        await self._persist_call_safe()

    async def _drain_call_work(self) -> None:
        if self.recorder:
            self.recorder.finish()
        self._cp_stop_self_speech()
        self.tasks.cancel_all(True)
        if self.tasks.running_cost is not None:
            await asyncio.gather(self.tasks.running_cost, return_exceptions=True)
        self._cp_cancel_caller_turn_tasks()
        self._cancel_pending_control()
        self._cancel_control_tail()
        await self._cp_close_provider()
        if self.handover_transcriber:
            await self.handover_transcriber.aclose()
            await self._record_transcription_cost(self.handover_transcriber.billed_seconds())
            self.handover_transcriber = None
        await self._cp_settle_consented_callback()
        await self.tool_runner.drain()
        await self._cp_drain_history()
        await self._cp_drain_costs()

    def _capture_call_end(self) -> None:
        if self.state.call_end_time is None:
            self.state.call_end_time = utcnow()
        if self._call_end_monotonic is None:
            self._call_end_monotonic = self.clock.now()

    async def finalize_call_once(self) -> None:
        if self.state.finalized:
            return

        self.state.finalized = True
        self._capture_call_end()
        await self._drain_call_work()

        logger.info(f"Finalizing call {self.call_id}")

        end_call_reason = self._determine_end_call_reason()
        self.tape.note_end(self.clock.now(), self._cp_caller_turns, end_call_reason.value)
        self._update_call_record(end_call_reason)

        await self._persist_call_safe()
        await self._persist_turn_tape_safe()

        latency_summary = self.state.turn_latency.to_summary()
        if latency_summary.get("turn_count"):
            i = latency_summary["inference"]
            latency_info = (
                f", Inference: median={i['median']}ms mean={i['mean']}ms [{latency_summary['turn_count']} turns]"
            )
        else:
            latency_info = ""

        await self._save_recording()
        await self._bill_and_settle()

        logger.info(
            f"Call {self.call_id} completed - Duration: {self.call.duration}s, "
            f"Cost: {self.call.billed_cost} {self.call.currency}{latency_info}"
        )
        caller_audio = (self.call.cost_details or {}).get("caller_audio")
        if caller_audio and not caller_audio["transcripts"]:
            logger.warning(
                f"Call {self.call_id} - caller never transcribed: frames={caller_audio['frames']} "
                f"speech={caller_audio['speech']} duration={self.call.duration}s"
            )

        await self._run_post_call_analysis(end_call_reason)
        await kick_webhook_dispatch()
        await self._broadcast_and_notify(end_call_reason)
        await self.lifecycle_manager.close_connections()
        await self._end_call_session(end_call_reason)

    def _determine_end_call_reason(self) -> EndCallReasonEnum:
        start_ts = self.state.call_start_time or self.state.call_end_time
        end_ts = self.state.call_end_time
        duration = max(0.0, (end_ts - start_ts).total_seconds()) if start_ts and end_ts else 0.0

        if self.hangup_state.provider_error:
            return EndCallReasonEnum.ERROR
        if self.hangup_state.silence_timeout:
            return EndCallReasonEnum.SILENCE_TIMEOUT
        if self.hangup_state.requested:
            return EndCallReasonEnum.ASSISTANT_REQUEST
        if duration >= (LIMITS.MAX_CALL_LENGTH - 1):
            return EndCallReasonEnum.MAX_DURATION_REACHED
        if self.hangup_state.media_lost:
            return EndCallReasonEnum.MEDIA_LOST
        return EndCallReasonEnum.USER_HANGUP

    def _update_call_record(self, end_call_reason: EndCallReasonEnum) -> None:
        start_ts = self.state.call_start_time or self.state.call_end_time
        end_ts = self.state.call_end_time
        wallclock_seconds = max(0.0, (end_ts - start_ts).total_seconds()) if start_ts and end_ts else 0.0

        self.call.status = CallStatusEnum.COMPLETED
        self.call.started_at = start_ts
        self.call.ended_at = end_ts
        self.call.end_call_reason = end_call_reason
        self.call.duration = int(wallclock_seconds)
        self.call.cost_details = {
            "wallclock_seconds": round(wallclock_seconds, 2),
            **self.state.turn_summary(),
            "stages": self.tape.stages(),
            "concurrency": self.state.concurrency,
            "caller_audio": {
                "frames": self.telephony.frames_received,
                "speech": self.state.speech.started_count,
                "transcripts": sum(1 for m in self.state.messages if m.speaker is SpeakerEnum.CALLER),
            },
            "compensations": self._cp_drain_compensations(),
            "tools": self.tools_executor.drain_tool_metrics(),
        }
        self._record_transfer_leg()

    def _record_transfer_leg(self) -> None:
        handover = self.state.handover
        if handover is not None:
            if self._call_end_monotonic is None:
                raise RuntimeError("Call transport end not captured")
            held = round(self._call_end_monotonic - handover.started_monotonic)
            self.call.cost_details["transfer_leg"] = TransferLeg(
                to=handover.to,
                seconds=max(0, held),
                at_ms=handover.recording_offset_ms,
            ).to_summary()

    async def _save_recording(self) -> None:
        if not self.recorder or self.call.recording_key:
            return

        try:
            recording = await asyncio.to_thread(self.recorder.stop)
            if recording.mp3:
                recording_key = recording_storage_key(self.call.id)
                async with db_context() as db:
                    await defer_external_deletion(
                        db,
                        ExternalObjectKindEnum.STORAGE_OBJECT,
                        recording_key,
                        self.call.workspace_id,
                        RuntimeError("Recording upload pending adoption"),
                    )
                    await db.commit()
                try:
                    async with asyncio.timeout(RECORDING_STORAGE_TIMEOUT_SECONDS):
                        await save_file(recording_key, recording.mp3, content_type="audio/mpeg")
                except Exception:
                    async with asyncio.timeout(RECORDING_STORAGE_TIMEOUT_SECONDS):
                        stored = await get_file(recording_key)
                    if stored != recording.mp3:
                        await self._discard_recording(recording_key)
                        raise
                try:
                    adopted = await persist_recording(self.call, recording_key, recording.peaks, recording.duration)
                except Exception:
                    adopted = await persist_recording(self.call, recording_key, recording.peaks, recording.duration)
                if not adopted:
                    await self._discard_recording(recording_key)
                    return
                self.call.recording_key = recording_key
                self.call.recording_peaks = recording.peaks
                self.call.recording_duration = recording.duration
                logger.info(f"Recording saved to storage for call {self.call_id} ({len(recording.mp3)} bytes)")
            else:
                logger.warning(f"No recording data for call {self.call_id} (no mp3 produced)")
        except Exception:
            logger.exception(f"Error saving recording for call {self.call_id}")

    async def _discard_recording(self, recording_key: str) -> None:
        async with db_context() as db:
            blocked = await recording_deletion_is_blocked(db, recording_key, self.call.workspace_id)
            await db.commit()
        if blocked:
            return
        try:
            await delete_file(recording_key)
        except Exception as exc:
            logger.exception(f"Unadopted recording for call {self.call_id} could not be deleted; deferring cleanup")
            async with db_context() as db:
                await defer_external_deletion(
                    db,
                    ExternalObjectKindEnum.STORAGE_OBJECT,
                    recording_key,
                    self.call.workspace_id,
                    exc,
                )
                await db.commit()
        else:
            async with db_context() as db:
                await db.execute(
                    delete(PendingExternalDeletion).where(
                        PendingExternalDeletion.kind == ExternalObjectKindEnum.STORAGE_OBJECT,
                        PendingExternalDeletion.reference == recording_key,
                    )
                )
                await db.commit()

    async def _run_post_call_analysis(self, end_call_reason: EndCallReasonEnum) -> None:
        messages = list(self.state.messages)
        callback = self._cp_callback_result_notice

        analysis = None
        try:
            analysis = await analyze_post_call(
                messages,
                end_call_reason,
                system_prompt=self.system_message,
                completed_actions={
                    action: callback.terms if callback and action is SideActionEnum.SCHEDULE_CALLBACK else None
                    for action in self._completed_side_actions
                },
            )
            self.call.outcome = analysis.outcome
            self.call.outcome_summary = analysis.outcome_summary
            self.call.outcome_extracted_data = analysis.extracted_data
            self.call.summary = analysis.summary
            self.call.sentiment = analysis.sentiment
            self.call.sentiment_score = analysis.sentiment_score
            self.call.mood_curve = (
                [{"score": p.score, "caller_turn_index": p.caller_turn_index} for p in analysis.mood_curve]
                if analysis.sentiment is not None
                else None
            )
            logger.info(
                f"Call {self.call_id} outcome: {analysis.outcome.value}"
                + (f", sentiment: {analysis.sentiment.value}" if analysis.sentiment is not None else "")
            )
        except Exception:
            logger.exception(f"Post-call analysis failed for call {self.call_id}")

        if callback is not None:
            self.call.outcome_extracted_data = {
                **(self.call.outcome_extracted_data or {}),
                "scheduled_callback_at": callback.terms.callback_dt.isoformat(),
            }

        if analysis and analysis.usage:
            await CostService.record_chat_completion(
                self.call.workspace_id,
                self.call.id,
                CostCategoryEnum.POST_CALL_ANALYSIS,
                POST_CALL_MODEL,
                analysis.usage.input_tokens,
                analysis.usage.output_tokens,
                cached_tokens=analysis.usage.cache_read_tokens,
            )

        try:
            await persist_call_record(self.call)
        except Exception:
            logger.warning(f"Failed to persist analysis results for call {self.call_id}", exc_info=True)
        else:
            if analysis is not None and analysis.outcome is CallOutcomeEnum.RESOLVED:
                await self._emit_first_resolved_call()

        try:
            recipients = self.owning_config.transcript_email_recipients
            if recipients:
                await send_transcript_email_task.kiq(str(self.call.id), recipients)
                logger.info(f"Call {self.call_id} - Post-call email queued for {len(recipients)} recipient(s)")
        except Exception:
            logger.warning(f"Failed to dispatch post-call emails for call {self.call_id}", exc_info=True)

        if self.call.assistant_id and self.owning_config.self_improve_enabled:
            try:
                await reflect_on_call_task.kiq(str(self.call.id))
            except Exception:
                logger.warning(f"Failed to enqueue reflection for call {self.call_id}", exc_info=True)

        if self.call.assistant_id:
            try:
                await detect_fraud_task.kiq(str(self.call.id))
            except Exception:
                logger.warning(f"Failed to enqueue fraud detection for call {self.call_id}", exc_info=True)

    async def _emit_first_resolved_call(self) -> None:
        try:
            async with db_context() as db:
                resolved_call = (
                    await db.execute(
                        select(Call.workspace_id, Call.ended_at)
                        .join(Workspace, Workspace.id == Call.workspace_id)
                        .where(
                            Call.id == self.call.id,
                            Call.workspace_id == self.call.workspace_id,
                            Call.status == CallStatusEnum.COMPLETED,
                            Call.outcome == CallOutcomeEnum.RESOLVED,
                            Call.end_call_reason.in_(
                                (
                                    EndCallReasonEnum.USER_HANGUP,
                                    EndCallReasonEnum.ASSISTANT_HANGUP,
                                    EndCallReasonEnum.ASSISTANT_REQUEST,
                                )
                            ),
                            Call.ended_at.is_not(None),
                            Call.call_sid.is_not(None),
                            Call.error.is_(None),
                            Workspace.slug != DEMO_WORKSPACE_SLUG,
                        )
                    )
                ).one_or_none()
                if resolved_call is None:
                    return
                workspace_id, ended_at = resolved_call
                speech = await db.execute(
                    select(Message.speaker, Message.content, Message.interrupted)
                    .where(Message.call_id == self.call.id, Message.kind == MessageKindEnum.SPEECH)
                    .order_by(Message.sequence)
                )
                caller_spoke = False
                for speaker, content, interrupted in speech:
                    if not is_meaningful_transcript(content):
                        continue
                    if speaker is SpeakerEnum.CALLER:
                        caller_spoke = True
                    elif caller_spoke and speaker in (SpeakerEnum.ASSISTANT, SpeakerEnum.OPERATOR) and not interrupted:
                        if await emit_attributed_conversion(
                            db, workspace_id, ConversionGoalEnum.FIRST_RESOLVED_CALL, ended_at
                        ):
                            await db.commit()
                        return
        except Exception:
            logger.exception(f"Failed to emit first resolved call conversion for call {self.call_id}")

    async def _end_call_session(self, end_call_reason: EndCallReasonEnum) -> None:
        try:
            async with db_context() as db:
                session_service = CallSessionService(db)
                await session_service.end_session(
                    call_id=self.call.id,
                    disconnect_reason=end_call_reason or EndCallReasonEnum.UNKNOWN,
                    failed=self.call.status == CallStatusEnum.ERROR,
                )
        except Exception:
            logger.warning(f"Failed to end call session for {self.call_id}")
        finally:
            heartbeat = self.tasks.session_heartbeat
            if heartbeat is not None and heartbeat is not asyncio.current_task():
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)

    async def _broadcast_and_notify(self, end_call_reason: EndCallReasonEnum) -> None:
        if self.call.workspace_id:
            await publish_workspace_event(
                self.call.workspace_id,
                LiveCallEndedEvent(
                    call_id=str(self.call.id),
                    data=LiveCallEndedData(
                        status=self.call.status.value,
                        end_call_reason=self.call.end_call_reason,
                        duration=self.call.duration,
                        billed_cost=self.call.billed_cost,
                        currency=self.call.currency,
                        messages_count=len(self.state.messages),
                        sentiment=self.call.sentiment.value if self.call.sentiment else None,
                        summary=self.call.summary,
                        sentiment_score=self.call.sentiment_score,
                        mood_curve=self.call.mood_curve,
                        outcome=self.call.outcome.value if self.call.outcome else None,
                        recording_peaks=self.call.recording_peaks,
                        recording_duration=self.call.recording_duration,
                    ),
                ),
            )

            try:
                await notify_workspace_new_call_task.kiq(str(self.call.id))
            except Exception:
                logger.warning(f"Failed to dispatch post-call notifications for call {self.call_id}", exc_info=True)

    async def finalize_call_with_error(self, error_message: str) -> None:
        if self.state.finalized:
            return

        if self.state.call_start_time is not None:
            with contextlib.suppress(Exception):
                await self._cp_play_reengagement(
                    PROVIDER_STALLED_LINE,
                    HeardSourceEnum.NOTICE,
                    ResponsePurposeEnum.CONTROL,
                )

        if self.state.finalized:
            return

        self.state.finalized = True
        self._capture_call_end()
        await self._drain_call_work()

        logger.error(f"Call {self.call_id} failed: {error_message}")

        self.call.status = CallStatusEnum.ERROR
        self.call.error = error_message
        self.call.started_at = self.state.call_start_time
        self.call.ended_at = self.state.call_end_time
        self.call.end_call_reason = EndCallReasonEnum.ERROR

        if self.state.call_start_time:
            duration = int((self.state.call_end_time - self.state.call_start_time).total_seconds())
            self.call.duration = duration

        await self._save_recording()

        self.call.cost_details = {
            "stages": self.tape.stages(),
            "compensations": self._cp_drain_compensations(),
            "tools": self.tools_executor.drain_tool_metrics(),
        }
        self._record_transfer_leg()
        await self._bill_and_settle()

        if self.call.assistant_id:
            try:
                await detect_fraud_task.kiq(str(self.call.id))
            except Exception:
                logger.warning(f"Failed to enqueue fraud detection for errored call {self.call_id}", exc_info=True)

        if self.call.workspace_id:
            await publish_workspace_event(
                self.call.workspace_id,
                LiveCallEndedEvent(
                    call_id=str(self.call.id),
                    data=LiveCallEndedData(
                        status=CallStatusEnum.ERROR.value,
                        error=error_message,
                        duration=self.call.duration,
                    ),
                ),
            )

        await self.lifecycle_manager.close_connections()
        await self._end_call_session(EndCallReasonEnum.ERROR)
