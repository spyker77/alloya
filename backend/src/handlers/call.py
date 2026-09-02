import asyncio
import base64
import contextlib
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import orjson
from fastapi import WebSocket
from fastapi.websockets import WebSocketDisconnect
from sqlalchemy import update

from src.ai.call_analyst import analyze_post_call
from src.ai.models import (
    DEFAULT_AGENT_MODEL,
    STREAMING_STT_MODEL,
    Unit,
    serialize_units,
)
from src.ai.prompt_assembler import (
    CALL_CONTEXT_VARIABLE,
    DTMF_CAPTURE_HINT,
    DTMF_IVR_HINT,
    call_context_block,
    callback_context_block,
    prepend_handoff_preamble,
)
from src.config import CONFIG
from src.enums.billing import CostCategoryEnum
from src.enums.campaign import ScheduleTypeEnum
from src.enums.conversion import ConversionGoalEnum
from src.enums.telephony import (
    AudioSourceEnum,
    CallDirectionEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    MessageKindEnum,
    SpeakerEnum,
    TurnPlacementEnum,
)
from src.handlers.call_helpers.audio import CallRecorder
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.constants import AUDIO, LIMITS, TIMEOUTS
from src.handlers.call_helpers.control_plane import PROVIDER_STALLED_LINE, WHISPER_PREFIX, ControlPlaneMixin
from src.handlers.call_helpers.dtmf import CallDTMFHandler
from src.handlers.call_helpers.events import OpenAIEventDispatcher
from src.handlers.call_helpers.handover_transcript import HandoverTranscriber
from src.handlers.call_helpers.latency import CallLatencyObserver
from src.handlers.call_helpers.lifecycle import CallLifecycleManager
from src.handlers.call_helpers.messages import (
    MessageBuilder,
    MessageInput,
    TranscriptAction,
    is_meaningful_transcript,
    transcript_action,
)
from src.handlers.call_helpers.pcm_audio import lin2ulaw, resample_pcm16, ulaw2lin
from src.handlers.call_helpers.persistence import persist_call_record
from src.handlers.call_helpers.provider import connect_realtime_ws
from src.handlers.call_helpers.realtime_provider import get_realtime_provider
from src.handlers.call_helpers.session import TELEPHONY_AUDIO_FORMAT, TELEPHONY_BYTES_PER_MS, build_opening_line
from src.handlers.call_helpers.state import (
    CallState,
    Handover,
    HangupMode,
    HangupState,
    TaskState,
    TokenUsage,
)
from src.handlers.call_helpers.telephony.base import TelephonyControlClient, TelephonyProvider
from src.handlers.call_helpers.telephony.events import (
    TelephonyCallerVadEvent,
    TelephonyDTMFReceived,
    TelephonyMarkReceived,
    TelephonyMediaReceived,
    TelephonyStreamStarted,
    TelephonyStreamStopped,
)
from src.handlers.call_helpers.telephony.livekit_bridge import WS_CLOSE_CALLER_LEFT
from src.handlers.call_helpers.tool_runner import ToolCallRunner
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.handlers.call_helpers.turn_engine import (
    ForwardAudio,
    Intent,
    TruncateResponse,
    TurnEngine,
    send_truncate,
)
from src.infrastructure.db import db_context
from src.infrastructure.storage import recording_storage_key, save_file
from src.infrastructure.transcription import TranscriptUpdate
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.message import Message
from src.schemas.call import AssistantConfig
from src.schemas.live_events import (
    LiveCallEndedData,
    LiveCallEndedEvent,
    LiveCallStartedData,
    LiveCallStartedEvent,
    LiveCallStatusUpdateData,
    LiveCallStatusUpdateEvent,
    LiveTranscriptMessage,
    LiveTranscriptUpdateEvent,
    LiveWhisperSentEvent,
)
from src.services.billing import SETTLEMENT_FAILED_KEY, CallUsage, price_running_total, settle_call_usage
from src.services.call_session import HEARTBEAT_INTERVAL_SECONDS, CallSessionService
from src.services.conversion import emit_attributed_conversion
from src.services.cost_tracking import CostService
from src.services.live import LiveConnectionManager, publish_workspace_event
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
    SUPPORTS_MANUAL_TURNS = True
    state: CallState
    _cp_audio_rate = 8000  # telephony caller leg is 8 kHz mulaw
    _cp_bytes_per_ms = TELEPHONY_BYTES_PER_MS
    _cp_chunk_seconds = 0.02  # the carrier expects small, evenly paced frames
    _cp_playback_lead_seconds = 0.0  # the carrier paces the wire; running ahead would just buffer at the SBC
    _cp_supports_dtmf = True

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
        self.telephony = telephony
        self.telephony_control = telephony_control
        self.call_session = call_session
        self.live_manager = live_manager

        self.system_message = call_system_message(assistant_config, call)

        self.state = CallState()
        self.hangup_state = HangupState()
        self.tasks = TaskState()
        self.tokens = TokenUsage()

        self.recorder: CallRecorder | None = None
        self.provider_ws: Any | None = None
        self.realtime = get_realtime_provider(CONFIG.REALTIME_MODEL)
        self.active_assistant_id = call.assistant_id
        self.pcm_mirror_warned: set[AudioSourceEnum] = set()
        self.handover_transcriber: HandoverTranscriber | None = None
        self.handover_offsets: dict[SpeakerEnum, int | None] = {}
        self.clock = ConversationClock()
        self.turn = TurnEngine(self.clock.now)

        self.tools_executor = CallToolsExecutor(self)
        self.tool_runner = ToolCallRunner(self.handle_tool_call, f"Call {self.call_id}", self._cp_tool_generation)
        self.lifecycle_manager = CallLifecycleManager(self)
        self.dtmf_handler = CallDTMFHandler(self)
        self._cp_init_caller_turns()

        self.openai_dispatcher = OpenAIEventDispatcher()
        self._setup_event_handlers()

    def _setup_event_handlers(self) -> None:
        # Latency observer — fires BEFORE handlers for accurate timestamps.
        self._latency_observer = CallLatencyObserver(self.state.turn_latency, call_id=self.call_id)
        self.openai_dispatcher.add_observer(self._latency_observer.on_openai_event)

        self.openai_dispatcher.register(
            "conversation.item.input_audio_transcription.completed", self._handle_transcription
        )
        self.openai_dispatcher.register("response.done", self.handle_response_done)
        self.openai_dispatcher.register("response.output_text.delta", self._handle_output_text_delta_event)
        self.openai_dispatcher.register("response.output_audio.delta", self._handle_audio_delta_event)
        self.openai_dispatcher.register("input_audio_buffer.speech_started", self._handle_speech_started_event)
        self.openai_dispatcher.register("input_audio_buffer.speech_stopped", self._handle_speech_stopped_event)
        self.openai_dispatcher.register("session.updated", self._handle_session_debug_event)
        self.openai_dispatcher.register("session.created", self._handle_session_debug_event)
        self.openai_dispatcher.register("error", self._handle_provider_error_event)

    @asynccontextmanager
    async def _call_resources(self):
        try:
            if self.assistant_config.recording_enabled:
                self.recorder = CallRecorder()
                self.recorder.start()

            yield

        finally:
            await self.unregister_whisper_listener()
            if self.state.call_end_time is None:
                self.state.call_end_time = utcnow()
            await self.finalize_call_once()
            self.tasks.cancel_all()
            self._cp_cancel_caller_turn_tasks()
            self._cancel_pending_control()
            self._cancel_control_tail()
            self._cancel_post_swap_fallback()

    async def handle_call(self) -> None:
        logger.info(f"Starting WebSocket handler for call {self.call_id}")
        self.tasks.session_heartbeat = asyncio.create_task(self._session_heartbeat_loop())

        try:
            ws_url, ws_headers = self.realtime.connection_params(CONFIG.REALTIME_MODEL)
            self.provider_ws = await connect_realtime_ws(ws_url, ws_headers)
            provider_pump = asyncio.create_task(self.receive_from_provider())
            await self.initialize_session(self.provider_ws)

            async with self._call_resources():
                await asyncio.gather(self.receive_from_caller(), provider_pump)

        except Exception as e:
            logger.exception(f"Error in call handler for {self.call_id}")
            await self.finalize_call_with_error(str(e))
        finally:
            ws = self.provider_ws
            self.provider_ws = None
            if ws is not None:
                with contextlib.suppress(Exception):
                    await ws.close()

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
        if self.state.messages:
            last_msg = self.state.messages[-1]
            if message.turn is TurnPlacementEnum.INFERRED:
                action = transcript_action(last_msg, message.speaker, message.content)
                if action is TranscriptAction.DROP:
                    return False
                open_turn = last_msg if action is TranscriptAction.REPLACE else None
            else:
                own_last = self._own_row_since_handover(message.speaker)
                if own_last is not None and own_last.content == message.content:
                    return False
                open_turn = own_last if message.turn is TurnPlacementEnum.OPEN_TURN else None
            if open_turn is not None:
                open_turn.content = message.content
                try:
                    async with db_context() as db:
                        await db.execute(
                            update(Message).where(Message.id == open_turn.id).values(content=message.content),
                            execution_options={"synchronize_session": False},
                        )
                        await db.commit()
                except Exception:
                    logger.exception(f"Call {self.call_id} - transcript row not persisted; the call continues")
                await self._publish_live_transcript(open_turn, replaces_open_turn=True)
                return True

        # Use in-memory list length (before append) to avoid lazy loading self.call.messages.
        sequence = len(self.state.messages)
        new_message = Message(
            call_id=self.call.id,
            speaker=message.speaker,
            kind=message.kind,
            content=message.content,
            sequence=sequence,
            audio_offset_ms=message.audio_offset_ms,
            citations=message.citations,
        )

        self.state.messages.append(new_message)

        try:
            async with db_context() as db:
                db.add(new_message)
                await db.commit()
        except Exception:
            logger.exception(f"Call {self.call_id} - transcript row not persisted; the call continues")

        await self._publish_live_transcript(new_message, replaces_open_turn=False)
        return True

    async def _publish_live_transcript(self, msg: Message, replaces_open_turn: bool) -> None:
        if not self.call.workspace_id:
            return
        await publish_workspace_event(
            self.call.workspace_id,
            LiveTranscriptUpdateEvent(
                call_id=str(self.call.id),
                message=LiveTranscriptMessage(
                    speaker=msg.speaker.value,
                    kind=msg.kind,
                    message=msg.content,
                    audio_offset_ms=msg.audio_offset_ms,
                    replaces_open_turn=replaces_open_turn,
                ),
            ),
        )

    async def swap_active_assistant(
        self,
        target_config: AssistantConfig,
        reason: str | None = None,
        confidence: float | None = None,
    ) -> None:
        self.assistant_config = target_config
        self.system_message = prepend_handoff_preamble(call_system_message(target_config, self.call))
        self.realtime = get_realtime_provider(CONFIG.REALTIME_MODEL)
        self.active_assistant_id = target_config.assistant_id
        self.tools_executor.retarget()

        await self._cp_push_active_config()
        await self._record_config_segment(target_config, reason, confidence)
        await self.update_call_messages(MessageBuilder.handoff_message(target_config.name))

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
                # NOT iter_text(): Starlette swallows WebSocketDisconnect there, making the except
                # below dead code — the call then lives on until the silence monitor.
                try:
                    message = await self.websocket.receive_text()
                except RuntimeError:
                    self.hangup_state.media_lost = True
                    if not (self.hangup_state.own_teardown or self.state.finalized):
                        logger.warning(f"Media leg died before attach completed for call {self.call_id}")
                    self.state.call_end_time = utcnow()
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
                    case TelephonyStreamStopped():
                        await self._handle_stop_event()
                    case TelephonyMarkReceived():
                        await self._handle_mark_event(event)
                    case TelephonyDTMFReceived():
                        await self._handle_dtmf_event(event)
                    case TelephonyCallerVadEvent():
                        await self._cp_caller_vad_event(event.event)

        except WebSocketDisconnect as disconnect:
            if disconnect.code != WS_CLOSE_CALLER_LEFT:
                self.hangup_state.media_lost = True
                if self.hangup_state.own_teardown or self.state.finalized:
                    logger.info(f"Media stream closed after our own teardown for call {self.call_id}")
                else:
                    logger.warning(f"Media leg lost for call {self.call_id} (code {disconnect.code})")
            else:
                logger.info(f"Client disconnected for call {self.call_id}")
            self.state.call_end_time = utcnow()
            await self.finalize_call_once()

        except Exception:
            if not self.state.finalized:
                logger.exception(f"Error in receive_from_caller for call {self.call_id}")
                self.state.call_end_time = utcnow()
                await self.finalize_call_once()

    async def _handle_media_event(self, event: TelephonyMediaReceived) -> None:
        if event.track == "operator":
            # After an escalate the far side is a human. Record it; never feed it to the model.
            await self._mirror_pcm(event.audio_payload, AudioSourceEnum.OPERATOR)
            return

        ws = self.provider_ws  # re-read each frame; None/closing during a reconnect drops that audio (bridge covers it)
        if ws is not None and ws.state.name == "OPEN":
            self.state.latest_media_timestamp = event.timestamp

            if self._cp_owns_caller_turns:
                await self._cp_caller_turns_frame(ulaw2lin(base64.b64decode(event.audio_payload)), 8000)
            elif self.realtime.speaks_pcm:
                # Telephony sends mulaw 8kHz → decode to PCM16 8kHz → resample to 24kHz for Yandex.
                mulaw_bytes = base64.b64decode(event.audio_payload)
                pcm16_8k = ulaw2lin(mulaw_bytes)
                pcm16_24k = resample_pcm16(pcm16_8k, 8000, 24000)
                audio_append = {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(pcm16_24k).decode(),
                }
                await ws.send(orjson.dumps(audio_append).decode())
                self.tokens.add_input_audio(len(pcm16_24k), 24000)  # Yandex per-second billing
            else:
                audio_append = {"type": "input_audio_buffer.append", "audio": event.audio_payload}
                await ws.send(orjson.dumps(audio_append).decode())

        # Outside the session guard: the recording must survive a reconnect AND monitor mode, where there is
        # deliberately no provider socket but the caller is still talking to a human.
        await self._mirror_pcm(event.audio_payload, AudioSourceEnum.CALLER)

    async def _handle_start_event(self, event: TelephonyStreamStarted) -> None:
        self.state.call_start_time = utcnow()
        logger.info(f"Telephony stream started for call {self.call_id}: stream_id={event.stream_id}")
        await self._cp_negotiate_caller_voice_source(event.voice_events)

        self.call.status = CallStatusEnum.PROCESSING
        self.call.started_at = self.state.call_start_time
        await persist_call_record(self.call)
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
            while not self.state.finalized:
                await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS)
                if self.state.finalized:
                    break
                try:
                    async with db_context() as db:
                        session_service = CallSessionService(db)
                        owned = await session_service.heartbeat(self.call.id)
                    if not owned:
                        logger.error(f"Call {self.call_id} lost its media-session lease")
                        self.hangup_state.media_lost = True
                        with contextlib.suppress(Exception):
                            await self.lifecycle_manager.terminate_call()
                        await self.lifecycle_manager.close_connections()
                        return
                except Exception:
                    logger.info(f"Failed to send session heartbeat for call {self.call_id}")
        except asyncio.CancelledError:
            pass

    async def register_whisper_listener(self) -> None:
        if not self.live_manager:
            logger.warning(f"Call {self.call_id} - no live manager, supervisor whisper is unavailable")
            return
        await self.live_manager.add_whisper_listener(self.call.id, self.deliver_whisper)

    async def unregister_whisper_listener(self) -> None:
        if not self.live_manager:
            return
        await self.live_manager.remove_whisper_listener(self.call.id, self.deliver_whisper)

    async def deliver_whisper(self, text: str) -> None:
        if self.state.finalized:
            return

        logger.info(f"Call {self.call_id} - Whisper received ({len(text)} chars)")

        await self.update_call_messages(MessageBuilder.whisper_message(text))

        await self._cp_inject_context(self.provider_ws, f"{WHISPER_PREFIX} {text}")

        if self.call.workspace_id:
            await publish_workspace_event(
                self.call.workspace_id,
                LiveWhisperSentEvent(call_id=str(self.call.id), text=text),
            )

    async def _handle_stop_event(self) -> None:
        self.state.call_end_time = utcnow()
        logger.info(f"Telephony stream stopped for call {self.call_id}")

        # Race: the telephony stop can arrive before OpenAI's response.done with token usage.
        if not self.state.pending_response_event.is_set():  # a response is still in flight
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(1.0):
                    await self.state.pending_response_event.wait()

        await self.finalize_call_once()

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
        if self.realtime.speaks_pcm:
            pcm24k = resample_pcm16(pcm, rate, 24000)
            payload = base64.b64encode(pcm24k).decode()
            self.tokens.add_input_audio(len(pcm24k), 24000)
        else:
            payload = base64.b64encode(lin2ulaw(resample_pcm16(pcm, rate, 8000) if rate != 8000 else pcm)).decode()
        await ws.send(orjson.dumps({"type": "input_audio_buffer.append", "audio": payload}).decode())

    async def _handle_mark_event(self, event: TelephonyMarkReceived) -> None:
        if self.state.marks_pending:  # guard before decrement — a negative count is truthy and would stall the drains
            self.state.marks_pending -= 1

    async def _handle_dtmf_event(self, event: TelephonyDTMFReceived) -> None:
        await self.dtmf_handler.handle_digit(event.digit, self.provider_ws)

    async def receive_from_provider(self) -> None:
        await self._cp_pump_provider()

    async def _cp_dispatch_provider_event(self, raw_message: str) -> None:
        response = orjson.loads(raw_message)
        kind = response.get("type", "")
        if kind == "response.created":
            self._cp_note_response_started()
            await self._cp_caller_turns_reply_started()
        self.turn.mark_provider_event(kind)
        if self.realtime.speaks_pcm:
            response = await self._normalize_yandex_event(response)
        await self.openai_dispatcher.dispatch_openai_event(response)

    async def _cp_on_receive_fatal(self) -> None:
        await self.finalize_call_once()

    async def _normalize_yandex_event(self, msg: dict) -> dict:
        event_type = msg.get("type", "")

        # Convert PCM16 24kHz → mulaw 8kHz for the telephony media stream.
        if event_type in ("response.audio.delta", "response.output_audio.delta"):
            audio_b64 = msg.get("delta", "")
            if audio_b64:
                try:
                    pcm_data = base64.b64decode(audio_b64)
                    self.tokens.add_output_audio(len(pcm_data), 24000)  # Yandex per-second billing
                    pcm8k = resample_pcm16(pcm_data, 24000, 8000)
                    mulaw = lin2ulaw(pcm8k)
                    return {
                        **msg,
                        "type": "response.output_audio.delta",
                        "delta": base64.b64encode(mulaw).decode(),
                    }
                except Exception as e:
                    logger.warning(f"Yandex audio→μ-law conversion failed for call {self.call_id}: {e}")
                    return msg

        return msg

    async def _handle_transcription(self, response: dict[str, Any]) -> None:
        await self._cp_ingest_caller_transcript(response.get("transcript") or "")

    async def _cp_commit_caller_turn(self, text: str, placement: TurnPlacementEnum) -> None:
        logger.info(f"Call {self.call_id} - User transcript ({len(text)} chars)")
        audio_offset = self.state.speech.last_speech_start_offset_ms
        if audio_offset is None and self.recorder:
            audio_offset = self.recorder.get_offset_ms()
        await self.update_call_messages(
            MessageBuilder.caller_message(
                text,
                audio_offset_ms=audio_offset,
                turn=placement,
            )
        )

    async def _clear_carrier_queue(self) -> None:
        if not self.state.finalized:
            await self.telephony.send_clear(self.websocket)
        self.state.marks_pending = 0

    async def _cp_discard_queued_playback(self) -> None:
        await self._clear_carrier_queue()

    async def _handle_output_text_delta_event(self, response: dict[str, Any]) -> None:
        self._cp_on_text_delta(response.get("delta", ""), self.tools_executor.tools.names)

    async def _handle_audio_delta_event(self, response: dict[str, Any]) -> None:
        if "delta" in response:
            await self._cp_caller_turns_reply_started()
            if self.turn.leak_guard.suppress_audio:
                return  # leaked tool-call JSON — never play it to the caller
            await self.handle_audio_delta(response)

    async def _handle_speech_started_event(self, response: dict[str, Any]) -> None:
        await self.handle_speech_started_event()

    async def _handle_speech_stopped_event(self, response: dict[str, Any]) -> None:
        await self.handle_speech_stopped_event()

    async def handle_speech_stopped_event(self) -> None:
        if self._idle_nudge_in_flight:
            return  # echo of our own injected nudge/goodbye — its speech_stopped must not reset the silence clock
        now = self.clock.now()
        self.turn.on_speech_stopped()
        self.state.speech.last_speech_end_monotonic = now
        self.clock.mark_activity()

    async def _handle_session_debug_event(self, response: dict[str, Any]) -> None:
        event_type = response.get("type")
        session = response.get("session", {})
        audio_config = session.get("audio", {})
        input_config = audio_config.get("input", {})
        turn_detection = input_config.get("turn_detection")

        if event_type == "session.updated":
            logger.info(f"Call {self.call_id} - Session updated. Turn detection config: {turn_detection}")
            await self._cp_on_session_updated()
        elif event_type == "session.created":
            logger.info(f"Call {self.call_id} - Session created. Turn detection config: {turn_detection}")

    async def _handle_provider_error_event(self, response: dict[str, Any]) -> None:
        if self.state.finalized or self.hangup_state.requested:
            return

        error = response.get("error", response)
        if await self._recover_if_recoverable_error(error):
            return
        logger.error(f"Call {self.call_id} - realtime provider error: {error}")
        await self.update_call_messages(MessageBuilder.system_message("Ошибка realtime-провайдера — завершаем звонок"))
        self.hangup_state.provider_error = True
        await self.request_hangup(mode=HangupMode.IMMEDIATE)

    async def handle_response_done(self, response: dict[str, Any]) -> None:
        await self._cp_finish_response(response)

    @property
    def _cp_tools(self):
        return self.tools_executor.tools

    def _cp_spawn_tool_call(self, call: dict, generation: int):
        return self.tool_runner.spawn(call, generation)

    async def _cp_commit_injected_line(self, text: str) -> None:
        offset = self.recorder.get_offset_ms() if self.recorder else None
        await self.update_call_messages(MessageBuilder.assistant_message(text, audio_offset_ms=offset))

    async def _cp_commit_assistant_turn(self, text: str, citations: list | None) -> None:
        logger.info(f"Call {self.call_id} - Assistant response ({len(text)} chars)")
        audio_offset = self.state.response_start_offset_ms
        if audio_offset is None and self.recorder:
            audio_offset = self.recorder.get_offset_ms()
        await self.update_call_messages(
            MessageBuilder.assistant_message(text, audio_offset_ms=audio_offset, citations=citations)
        )

    async def _cp_record_response_usage(self, response: dict) -> None:
        await self.update_token_usage(response.get("response", {}).get("usage", {}))
        now_mono = self.clock.now()
        if self.call.workspace_id and (
            now_mono - self.state.last_running_cost_monotonic >= TIMEOUTS.RUNNING_COST_BROADCAST_INTERVAL
        ):
            self.state.last_running_cost_monotonic = now_mono
            try:
                elapsed = (utcnow() - self.state.call_start_time).total_seconds() if self.state.call_start_time else 0
                running_cost = await price_running_total(self.call.workspace_id, int(elapsed))
                await publish_workspace_event(
                    self.call.workspace_id,
                    LiveCallStatusUpdateEvent(
                        call_id=str(self.call.id),
                        data=LiveCallStatusUpdateData(billed_cost=running_cost, currency=self.call.currency),
                    ),
                )
            except Exception as e:
                logger.info(f"Failed to broadcast running cost for call {self.call_id}: {e}")

    def _cp_release_response_waiter(self) -> None:
        self.state.pending_response_event.set()

    async def handle_tool_call(self, item: dict[str, Any]) -> None:
        await self.tools_executor.handle_tool_call(item)

    @property
    def _cp_vector_store_id(self) -> str | None:
        dispatcher = self.tools_executor.dispatcher
        return dispatcher.vector_store_id if dispatcher else None

    async def _cp_create_callback(self, callback_dt: datetime, notes: str | None, target_number: str | None) -> bool:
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
            async with db_context() as db:
                db.add(
                    Call(
                        direction=CallDirectionEnum.OUTGOING,
                        called_number=called_number,
                        outgoing_number=outgoing_number,
                        workspace_id=call.workspace_id,
                        assistant_id=call.assistant_id,
                        team_id=call.team_id,
                        assistant_config=call.assistant_config,
                        campaign_id=call.campaign_id,
                        call_variables=variables,
                        parent_call_id=call.id,
                        retry_count=0,
                        phone_number_id=call.phone_number_id,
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
        item = self.turn.discard_active()
        if item is None:
            await self._clear_carrier_queue()
            return
        await self._truncate_and_clear(item)

    def _cp_tool_generation(self) -> int:
        return self.tools_executor.generation

    def _cp_read_tool_defs(self) -> list[dict]:
        dispatcher = self.tools_executor.dispatcher
        return dispatcher.read_tool_defs if dispatcher else []

    async def _cp_dispatch_off_band_tool(self, tool_name: str, arguments: dict):
        dispatcher = self.tools_executor._ensure_dispatcher()
        outcome = await dispatcher.execute_integration_tool(tool_name, arguments)
        if outcome is None:
            outcome = await dispatcher.execute_mcp_tool(tool_name, arguments)
        return outcome

    async def _cp_prewarm_tools(self, target_config: AssistantConfig) -> None:
        await self.tools_executor.prewarm(target_config)

    async def _cp_tick_input_channels(self) -> None:
        await self.dtmf_handler.tick(self.provider_ws)

    async def _cp_send_dtmf_tones(self, digits: str) -> bool:
        if self.state.finalized:
            return False
        return await self.telephony.send_dtmf(self.websocket, digits)

    def _cp_opening_line(self) -> str | None:
        return build_opening_line(self.assistant_config, self.call.call_variables, self.call.parent_call_id is not None)

    async def _cp_push_session_update(
        self,
        ws,
        turn_detection: dict | None,
        system_message: str,
        arm_turn_detection: bool,
    ) -> None:
        tools = await self.tools_executor.build_tools_list()
        session_update = self.realtime.build_session_update(
            config=self.assistant_config,
            system_message=system_message,
            tools=tools,
            turn_detection=turn_detection,
            arm_turn_detection=arm_turn_detection,
            audio_format=TELEPHONY_AUDIO_FORMAT,
        )
        await ws.send(orjson.dumps(session_update).decode())

    @property
    def _cp_call_over(self) -> bool:
        return self.state.finalized or self.hangup_state.requested or self.hangup_state.closing

    async def _cp_end_for_silence(self, silence_timeout: int) -> None:
        logger.info(f"Call {self.call_id} - Silence timeout reached ({silence_timeout}s)")
        await self.update_call_messages(
            MessageBuilder.system_message(f"Silence timeout ({silence_timeout}s) - ending call")
        )
        self.hangup_state.silence_timeout = True
        await self.request_hangup(mode=HangupMode.IMMEDIATE)

    async def _silence_monitor_loop(self) -> None:
        await self._cp_silence_monitor_loop()

    async def _cp_apply_end(self) -> None:
        logger.info(f"Call {self.call_id} - *** CONTROL END ***")
        await self.request_hangup(mode=HangupMode.IMMEDIATE)

    @property
    def _cp_can_escalate(self) -> bool:
        return bool(self.assistant_config.forward_phone_number)

    async def _cp_apply_escalate(self) -> None:
        phone = self.assistant_config.forward_phone_number
        if not phone:  # _cp_can_escalate gates the announcement; this stays as the defence in depth
            logger.warning(f"Call {self.call_id} - escalation requested but no forward phone number configured")
            await self.update_call_messages(
                MessageBuilder.transfer_failed_message("Номер для переадресации не настроен.")
            )
            return
        logger.info(f"Call {self.call_id} - *** CONTROL ESCALATE -> operator ***")
        await self.lifecycle_manager.drain_playback()
        await self.tools_executor.execute_transfer(phone, tool_call_id=None)

    @property
    def _cp_caller_number(self) -> str | None:
        call = self.call
        return counterparty_number(call.direction, call.called_number, call.outgoing_number)

    async def _cp_on_reopen_failure(self) -> None:
        await self.finalize_call_once()

    async def _cp_send_audio_chunk(self, pcm: bytes, rate: int) -> None:
        await self._emit_audio_frame(base64.b64encode(lin2ulaw(pcm)).decode())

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
            self.hangup_state.last_audio_out_monotonic = self.clock.now()  # last byte SENT: what the drain wants
        await self._mirror_pcm(delta, AudioSourceEnum.ASSISTANT)
        await self.send_mark()
        return True

    async def handle_audio_delta(self, response: dict[str, Any]) -> None:
        if self.state.finalized or self._cp_ending:
            return
        item_id = response.get("item_id")
        if item_id and item_id == self.turn.discarded_item_id:
            return  # barge-in: drop the interrupted response's tail (Yandex streams past truncate + send_clear)
        gated = self.turn.gate_audio(item_id, response["delta"])
        if gated is not None:
            for intent in gated:
                if isinstance(intent, TruncateResponse):
                    await self._send_zero_truncate(intent.item_id)
            return
        if not await self._emit_audio_frame(response["delta"]):
            return

        self.clock.mark_activity()  # a delivered provider frame is channel liveness

        if self.turn.account_audio_out(item_id, response["delta"]):
            self.state.response_start_timestamp = self.state.latest_media_timestamp
            self.state.response_start_offset_ms = self.recorder.get_offset_ms() if self.recorder else None
            self.state.pending_response_event.clear()  # response in flight → _handle_stop_event will wait for it
        self._cp_hold_through_playback()  # sent is not heard: the carrier is still playing what we already queued
        await self._cp_arm_greeting_vad()

    async def update_token_usage(self, usage: dict[str, Any]) -> None:
        if usage:
            try:
                self.tokens.update_from_openai(usage, cached_inclusive=self.realtime.cached_tokens_inclusive)
            except Exception:
                logger.exception(f"Error updating token usage for call {self.call_id}")

    async def _record_realtime_cost(self) -> None:
        await CostService.record_cost(
            self.call.workspace_id,
            self.call.id,
            CostCategoryEnum.REALTIME_TOKENS,
            CONFIG.REALTIME_MODEL,
            self.tokens.to_units(),
        )

    async def handle_speech_started_event(self) -> None:
        self.state.speech.started_count += 1
        if self._idle_nudge_in_flight:
            return  # our own injected nudge/goodbye echoing back — half-duplex during self-speech
        self.state.speech.last_speech_start_offset_ms = self.recorder.get_offset_ms() if self.recorder else None
        self._cp_on_caller_speech()  # caller re-engaged → re-arm the idle ladder + activity clock
        cut = next((i for i in self.turn.on_speech_started() if isinstance(i, TruncateResponse)), None)
        if cut is None:
            await self._clear_carrier_queue()
            return
        if cut.audio_end_ms == 0 and not self.turn.audio_forwarded:
            await self._send_zero_truncate(cut.item_id)
            await self._clear_carrier_queue()
            return
        await self._truncate_and_clear(cut.item_id)

    async def _send_zero_truncate(self, item: str) -> None:
        await send_truncate(self.provider_ws, TruncateResponse(item, 0), self._cp_label)

    async def _deliver_released_audio(self, released: list[Intent]) -> None:
        if self.state.finalized or self._cp_ending:
            return
        self.state.response_start_timestamp = self.state.latest_media_timestamp
        self.state.response_start_offset_ms = self.recorder.get_offset_ms() if self.recorder else None
        self.state.pending_response_event.clear()
        for intent in released:
            if isinstance(intent, ForwardAudio) and not await self._emit_audio_frame(intent.delta):
                return
        self.clock.mark_activity()
        self._cp_hold_through_playback()

    async def _truncate_and_clear(self, item: str) -> None:
        self.turn.heard_ms = 0

        if self.provider_ws and self.state.response_start_timestamp is not None:
            # Truncate at the carrier's actual played position (media clock), not server wall-clock.
            elapsed_time = self.state.latest_media_timestamp - self.state.response_start_timestamp
            self.turn.heard_ms = max(0, elapsed_time)
            await send_truncate(self.provider_ws, TruncateResponse(item, elapsed_time), self._cp_label)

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
            to=to_number,  # the number actually dialled, not whatever assistant_config says later
            started_monotonic=self.clock.now(),
            recording_offset_ms=self.recorder.get_offset_ms() if self.recorder else None,
        )
        self.state.pending_response_event.set()  # release anything waiting on the assistant to speak
        await self.unregister_whisper_listener()  # the AI is gone; there is nothing left to whisper to
        if self.tasks.silence_monitor and not self.tasks.silence_monitor.done():
            self.tasks.silence_monitor.cancel()  # idle reflexes must not nudge or hang up a live human conversation
        provider_ws, self.provider_ws = self.provider_ws, None
        if provider_ws is not None:
            with contextlib.suppress(Exception):
                await provider_ws.close()
        self.handover_transcriber = HandoverTranscriber(
            call_id=self.call_id,
            sample_rate=AUDIO.SAMPLE_RATE,
            on_update=self._commit_handover_transcript,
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

    async def _commit_handover_transcript(self, speaker: SpeakerEnum, update: TranscriptUpdate) -> None:
        if not is_meaningful_transcript(update.text):
            return
        turn_open = speaker in self.handover_offsets
        if turn_open:
            offset = self.handover_offsets[speaker]
        else:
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
        elif written and not turn_open:
            self.handover_offsets[speaker] = offset

    async def request_hangup(self, mode: HangupMode = HangupMode.IMMEDIATE) -> None:
        if self.hangup_state.requested or self.hangup_state.closing:
            return
        self.hangup_state.closing = True

        if mode == HangupMode.GRACEFUL:
            await self._wait_for_end_call_grace()

        await self.lifecycle_manager.request_hangup()

    def _user_recently_spoke(self) -> bool:
        if self.turn.caller_speaking:
            return True
        if self.state.speech.last_speech_end_monotonic <= 0:
            return False
        return (self.clock.now() - self.state.speech.last_speech_end_monotonic) < TIMEOUTS.END_CALL_SPEECH_GRACE

    async def _wait_for_end_call_grace(self) -> None:
        start = self.clock.now()
        deadline = start + TIMEOUTS.END_CALL_MAX_WAIT
        min_end = start + TIMEOUTS.END_CALL_MIN_GRACE

        logger.info(f"Call {self.call_id} - end_call grace period started (min {TIMEOUTS.END_CALL_MIN_GRACE}s)")

        while self.clock.now() < deadline:
            now = self.clock.now()

            if now < min_end:
                await self.clock.wait(TIMEOUTS.END_CALL_POLL_INTERVAL)
                continue

            if self._user_recently_spoke():
                await self.clock.wait(TIMEOUTS.END_CALL_POLL_INTERVAL)
                continue

            break

        elapsed = self.clock.now() - start
        if self.clock.now() >= deadline:
            logger.info(f"Call {self.call_id} - end_call grace max timeout reached ({elapsed:.1f}s)")
        else:
            logger.info(f"Call {self.call_id} - end_call grace completed ({elapsed:.1f}s)")

    async def _persist_call_safe(self) -> None:
        try:
            await persist_call_record(self.call)
        except Exception:
            logger.exception(f"Failed to persist call record for {self.call_id}")

    def _usage(self, seconds: int) -> CallUsage:
        return CallUsage(workspace_id=self.call.workspace_id, call_id=self.call.id, seconds=seconds)

    async def _bill_and_settle(self) -> None:
        try:
            self.call.billed_cost = await settle_call_usage(self._usage(self.call.duration))
        except Exception:
            logger.exception(f"Failed to settle call {self.call_id} — left unbilled for review")
            self.call.billed_cost = None
            self.call.cost_details[SETTLEMENT_FAILED_KEY] = True
        await self._record_realtime_cost()
        await self._persist_call_safe()

    async def finalize_call_once(self) -> None:
        if self.state.finalized:
            return

        await self.tool_runner.drain()
        if self.state.finalized:  # drain awaits, and a concurrent path may have finalized meanwhile
            return

        self.state.finalized = True
        self.tasks.cancel_all()
        self._cp_cancel_caller_turn_tasks()

        if self.handover_transcriber:
            await self.handover_transcriber.aclose()
            await self._record_transcription_cost(self.handover_transcriber.billed_seconds())
            self.handover_transcriber = None

        if self.state.call_end_time is None:
            self.state.call_end_time = utcnow()

        logger.info(f"Finalizing call {self.call_id}")

        end_call_reason = self._determine_end_call_reason()
        self._update_call_record(end_call_reason)

        await self._persist_call_safe()

        try:
            async with db_context() as db:
                if await emit_attributed_conversion(db, self.call.workspace_id, ConversionGoalEnum.ACTIVATION):
                    await db.commit()
        except Exception:
            logger.exception(f"Failed to emit activation conversion for workspace {self.call.workspace_id}")

        latency_summary = self.state.turn_latency.to_summary()
        if latency_summary.get("turn_count"):
            i = latency_summary["inference"]
            latency_info = (
                f", Inference: median={i['median']}ms mean={i['mean']}ms [{latency_summary['turn_count']} turns]"
            )
        else:
            latency_info = ""

        await self._save_recording()
        await self._bill_and_settle()  # cost_details set earlier in _update_call_record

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
        await self._end_call_session(end_call_reason)
        await self._broadcast_and_notify(end_call_reason)
        await self.lifecycle_manager.close_connections()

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
            "usage": serialize_units(self.tokens.to_units()),
            "wallclock_seconds": round(wallclock_seconds, 2),
            "turn_latency": self.state.turn_latency.to_summary(),
            "concurrency": self.state.concurrency,
            "caller_turns": dict(self.state.caller_turn_reasons),
            "caller_turn_rungs": dict(self.state.caller_turn_rungs),
            "caller_eou_scores": dict(self.state.caller_eou_score_rungs),
            "caller_resumed_after_commit": dict(self.state.caller_resumed_after_commit),
            "eou_rung_thresholds": list(CONFIG.EOU_RUNG_THRESHOLDS),
            "caller_audio": {
                "frames": self.telephony.frames_received,
                "speech": self.state.speech.started_count,
                "transcripts": sum(1 for m in self.state.messages if m.speaker is SpeakerEnum.CALLER),
            },
            "compensations": self._cp_drain_compensations(),
            "tools": self.tools_executor.drain_tool_metrics(),
        }
        handover = self.state.handover
        if handover is not None:
            held = round(self.clock.now() - handover.started_monotonic)
            self.call.cost_details["transfer_leg"] = TransferLeg(
                to=handover.to,
                seconds=max(0, held),
                at_ms=handover.recording_offset_ms,
            ).to_summary()

    async def _save_recording(self) -> None:
        if not self.recorder or self.call.recording_key:
            return

        try:
            recording_data, recording_peaks, recording_duration = await asyncio.to_thread(
                self.recorder.stop_and_get_mp3
            )
            if recording_data:
                recording_key = recording_storage_key(self.call_id)
                await save_file(recording_key, recording_data, content_type="audio/mpeg")
                self.call.recording_key = recording_key
                self.call.recording_peaks = recording_peaks
                self.call.recording_duration = recording_duration
                await persist_call_record(self.call)
                logger.info(f"Recording saved to storage for call {self.call_id} ({len(recording_data)} bytes)")
            else:
                logger.warning(f"No recording data for call {self.call_id} (no mp3 produced)")
        except Exception:
            logger.exception(f"Error saving recording for call {self.call_id}")

    async def _run_post_call_analysis(self, end_call_reason: EndCallReasonEnum) -> None:
        # Commit analysis before routing so email tasks see committed summary/sentiment.
        messages = list(self.state.messages)

        analysis = None
        try:
            analysis = await analyze_post_call(messages, end_call_reason, system_prompt=self.system_message)
            self.call.outcome = analysis.outcome
            self.call.outcome_summary = analysis.outcome_summary
            self.call.outcome_extracted_data = analysis.extracted_data
            if analysis.sentiment is not None:
                self.call.summary = analysis.summary
                self.call.sentiment = analysis.sentiment
                self.call.sentiment_score = analysis.sentiment_score
                self.call.mood_curve = [
                    {"score": p.score, "caller_turn_index": p.caller_turn_index} for p in analysis.mood_curve
                ]
            logger.info(
                f"Call {self.call_id} outcome: {analysis.outcome.value}"
                + (f", sentiment: {analysis.sentiment.value}" if analysis.sentiment is not None else "")
            )
        except Exception:
            logger.exception(f"Post-call analysis failed for call {self.call_id}")

        if analysis and analysis.usage:
            await CostService.record_chat_completion(
                self.call.workspace_id,
                self.call.id,
                CostCategoryEnum.POST_CALL_ANALYSIS,
                DEFAULT_AGENT_MODEL,
                analysis.usage.input_tokens,
                analysis.usage.output_tokens,
                cached_tokens=analysis.usage.cache_read_tokens,
            )

        # Persist before routing so email tasks read committed data.
        try:
            await persist_call_record(self.call)
        except Exception:
            logger.warning(f"Failed to persist analysis results for call {self.call_id}", exc_info=True)

        try:
            recipients = self.assistant_config.transcript_email_recipients
            if recipients:
                await send_transcript_email_task.kiq(str(self.call.id), recipients)
                logger.info(f"Call {self.call_id} - Post-call email queued for {len(recipients)} recipient(s)")
        except Exception:
            logger.warning(f"Failed to dispatch post-call emails for call {self.call_id}", exc_info=True)

        if self.call.assistant_id and self.assistant_config.self_improve_enabled:
            try:
                await reflect_on_call_task.kiq(str(self.call.id))
            except Exception:
                logger.warning(f"Failed to enqueue reflection for call {self.call_id}", exc_info=True)

        if self.call.assistant_id:
            try:
                await detect_fraud_task.kiq(str(self.call.id))
            except Exception:
                logger.warning(f"Failed to enqueue fraud detection for call {self.call_id}", exc_info=True)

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

    async def _broadcast_and_notify(self, end_call_reason: EndCallReasonEnum) -> None:
        if self.call.workspace_id:
            await publish_workspace_event(
                self.call.workspace_id,
                LiveCallEndedEvent(
                    call_id=str(self.call.id),
                    data=LiveCallEndedData(
                        status=self.call.status.value,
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

            # Taskiq does its own DB roundtrip — don't hold a session over bot HTTP.
            await notify_workspace_new_call_task.kiq(str(self.call.id))

    async def finalize_call_with_error(self, error_message: str) -> None:
        if self.state.finalized:
            return

        if self.state.call_start_time is not None:
            with contextlib.suppress(Exception):
                await self._cp_play_reengagement(PROVIDER_STALLED_LINE)

        self.state.finalized = True
        self.tasks.cancel_all()
        self._cp_cancel_caller_turn_tasks()

        if self.handover_transcriber:
            await self.handover_transcriber.aclose()
            await self._record_transcription_cost(self.handover_transcriber.billed_seconds())
            self.handover_transcriber = None
        self.state.call_end_time = utcnow()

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

        # Bill for actual duration even on error — resources were consumed. cost_details is set before the shared
        # spine (both are independent fields persisted together); the best-effort fraud enqueue is order-agnostic.
        self.call.cost_details = {"usage": serialize_units(self.tokens.to_units())}
        await self._bill_and_settle()

        if self.call.assistant_id:
            try:
                await detect_fraud_task.kiq(str(self.call.id))
            except Exception:
                logger.warning(f"Failed to enqueue fraud detection for errored call {self.call_id}", exc_info=True)

        # Close out the CallSession so it's not left dangling as ACTIVE.
        await self._end_call_session(EndCallReasonEnum.ERROR)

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
