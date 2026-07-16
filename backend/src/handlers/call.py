import asyncio
import base64
import contextlib
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Literal

import orjson
from fastapi import WebSocket
from fastapi.websockets import WebSocketDisconnect
from sqlalchemy import update

from src.ai.call_analyst import analyze_sentiment, classify_call_outcome
from src.ai.models import DEFAULT_AGENT_MODEL, serialize_units
from src.ai.prompt_assembler import prepend_handoff_preamble
from src.enums.billing import CostCategoryEnum
from src.enums.campaign import ScheduleTypeEnum
from src.enums.conversion import ConversionGoalEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    MessageRoleEnum,
)
from src.handlers.call_helpers.audio import CallRecorder
from src.handlers.call_helpers.constants import TIMEOUTS, build_vad_config
from src.handlers.call_helpers.control_plane import ControlPlaneMixin
from src.handlers.call_helpers.dtmf import CallDTMFHandler
from src.handlers.call_helpers.events import OpenAIEventDispatcher
from src.handlers.call_helpers.latency import CallLatencyObserver
from src.handlers.call_helpers.lifecycle import CallLifecycleManager
from src.handlers.call_helpers.messages import (
    MessageBuilder,
    MessageInput,
    is_meaningful_transcript,
    supersedes_last_caller,
)
from src.handlers.call_helpers.pcm_audio import lin2ulaw, resample_pcm16, ulaw2lin
from src.handlers.call_helpers.persistence import persist_call_record
from src.handlers.call_helpers.provider import (
    connect_realtime_ws,
)
from src.handlers.call_helpers.realtime_provider import get_realtime_provider
from src.handlers.call_helpers.response_output import process_response_output
from src.handlers.call_helpers.session import CallSessionManager
from src.handlers.call_helpers.state import (
    CallState,
    HangupMode,
    HangupState,
    TaskState,
    TokenUsage,
)
from src.handlers.call_helpers.telephony.base import TelephonyControlClient, TelephonyProvider
from src.handlers.call_helpers.telephony.events import (
    TelephonyDTMFReceived,
    TelephonyMarkReceived,
    TelephonyMediaReceived,
    TelephonyStreamStarted,
    TelephonyStreamStopped,
)
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.handlers.call_helpers.turn_engine import TurnEngine
from src.infrastructure.db import db_context
from src.infrastructure.redis import redis_context
from src.infrastructure.storage import save_file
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
from src.services.billing import calculate_call_billing, debit_balance
from src.services.call import resolve_call_budget_seconds
from src.services.call_session import HEARTBEAT_INTERVAL_SECONDS, CallSessionService
from src.services.conversion import emit_attributed_conversion
from src.services.cost_tracking import CostService
from src.services.live import LiveConnectionManager, publish_workspace_event
from src.services.payment import PaymentService
from src.taskiq.tasks.email import send_call_message_task, send_transcript_email_task
from src.taskiq.tasks.fraud import detect_fraud_task
from src.taskiq.tasks.notification import notify_workspace_new_call_task
from src.taskiq.tasks.reflection import reflect_on_call_task
from src.utils.text_utils import substitute_variables
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class CallWebSocketHandler(ControlPlaneMixin):
    def __init__(
        self,
        call_id: str,
        call: Call,
        websocket: WebSocket,
        assistant_config: AssistantConfig,
        telephony: TelephonyProvider,
        telephony_control: TelephonyControlClient,
        live_manager: LiveConnectionManager | None = None,
    ) -> None:
        self.call_id = call_id
        self.call = call
        self.websocket = websocket
        self.assistant_config = assistant_config
        self.telephony = telephony
        self.telephony_control = telephony_control
        self.live_manager = live_manager

        system_prompt = self.assistant_config.system_prompt
        if call.call_variables:
            system_prompt = substitute_variables(system_prompt, call.call_variables)
        self.system_message = system_prompt

        self.state = CallState()
        self.hangup_state = HangupState()
        self.tasks = TaskState()
        self.tokens = TokenUsage()

        self.recorder: CallRecorder | None = None
        self.provider_ws: Any | None = None
        self.realtime = get_realtime_provider(self.assistant_config.llm_model)
        self.active_assistant_id = call.assistant_id
        self._pcm_mirror_warned: set[str] = set()  # warn-once-per-direction latch for the recorder/live tap
        self.turn = TurnEngine()

        self.tools_executor = CallToolsExecutor(self)
        self.session_manager = CallSessionManager(self)
        self.lifecycle_manager = CallLifecycleManager(self)
        self.dtmf_handler = CallDTMFHandler(self)

        self.call_session: CallSession | None = None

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
            self.tasks.cancel_all()
            self._cancel_pending_control()
            self._cancel_post_swap_fallback()

    async def handle_call(self) -> None:
        logger.info(f"Starting WebSocket handler for call {self.call_id}")

        try:
            ws_url, ws_headers = self.realtime.connection_params(self.assistant_config.llm_model)
            self.provider_ws = await connect_realtime_ws(ws_url, ws_headers)
            await self.initialize_session(self.provider_ws)

            async with self._call_resources():
                await asyncio.gather(self.receive_from_caller(), self.receive_from_provider())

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
        await self.session_manager.initialize_session(provider_ws)

    async def update_call_messages(self, message: MessageInput) -> None:
        if self.state.messages:
            last_msg = self.state.messages[-1]
            if last_msg.speaker == message.speaker and last_msg.content == message.content:
                return

            if supersedes_last_caller(last_msg, message.content):
                last_msg.content = message.content
                async with db_context() as db:
                    await db.execute(
                        update(Message).where(Message.id == last_msg.id).values(content=message.content),
                        execution_options={"synchronize_session": False},
                    )
                    await db.commit()
                await self._publish_live_transcript(last_msg)
                return

        # Use in-memory list length (before append) to avoid lazy loading self.call.messages.
        sequence = len(self.state.messages)
        new_message = Message(
            call_id=self.call.id,
            speaker=message.speaker,
            content=message.content,
            sequence=sequence,
            audio_offset_ms=message.audio_offset_ms,
            citations=message.citations,
        )

        self.state.messages.append(new_message)

        async with db_context() as db:
            db.add(new_message)
            await db.commit()

        await self._publish_live_transcript(new_message)

    async def _publish_live_transcript(self, msg: Message) -> None:
        if not self.call.workspace_id:
            return
        await publish_workspace_event(
            self.call.workspace_id,
            LiveTranscriptUpdateEvent(
                call_id=str(self.call.id),
                message=LiveTranscriptMessage(
                    speaker=msg.speaker.value,
                    message=msg.content,
                    audio_offset_ms=msg.audio_offset_ms,
                ),
            ),
        )

    async def swap_active_assistant(self, target_config: AssistantConfig) -> None:
        self.assistant_config = target_config
        system_prompt = target_config.system_prompt
        if self.call.call_variables:
            system_prompt = substitute_variables(system_prompt, self.call.call_variables)
        self.system_message = prepend_handoff_preamble(system_prompt)
        self.realtime = get_realtime_provider(target_config.llm_model)
        self.active_assistant_id = target_config.assistant_id
        self.tools_executor.dispatcher = None
        self.state.turn_latency.vad_window_ms = build_vad_config(target_config.vad_mode).get("silence_duration_ms", 0.0)

        await self._record_config_segment(target_config)
        await self.update_call_messages(MessageBuilder.system_message(f"Передано специалисту: {target_config.name}"))
        if self.provider_ws:
            await self.session_manager.enable_turn_detection(self.provider_ws)

    async def _record_config_segment(self, target_config: AssistantConfig) -> None:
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
            }
        )
        self.call.assistant_config_history = history
        await persist_call_record(self.call)

    async def receive_from_caller(self) -> None:
        try:
            async for message in self.websocket.iter_text():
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

        except WebSocketDisconnect:
            logger.info(f"Client disconnected for call {self.call_id}")
            self.state.call_end_time = utcnow()
            await self.finalize_call_once()
        except Exception:
            if not self.state.finalized:
                logger.exception(f"Error in receive_from_caller for call {self.call_id}")
                self.state.call_end_time = utcnow()
                await self.finalize_call_once()

    async def _handle_media_event(self, event: TelephonyMediaReceived) -> None:
        ws = self.provider_ws  # re-read each frame; None/closing during a reconnect drops that audio (bridge covers it)
        if ws is not None and ws.state.name == "OPEN":
            self.state.latest_media_timestamp = event.timestamp

            if self.realtime.speaks_pcm:
                # Telephony sends mulaw 8kHz → decode to PCM16 8kHz → resample to 24kHz for Yandex.
                mulaw_bytes = base64.b64decode(event.audio_payload)
                pcm16_8k = ulaw2lin(mulaw_bytes)
                pcm16_24k = await asyncio.to_thread(resample_pcm16, pcm16_8k, 8000, 24000)
                audio_append = {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(pcm16_24k).decode(),
                }
                await ws.send(orjson.dumps(audio_append).decode())
                self.tokens.add_input_audio(len(pcm16_24k), 24000)  # Yandex per-second billing
            else:
                audio_append = {"type": "input_audio_buffer.append", "audio": event.audio_payload}
                await ws.send(orjson.dumps(audio_append).decode())

            await self._mirror_pcm(event.audio_payload, "in")

    async def _handle_start_event(self, event: TelephonyStreamStarted) -> None:
        self.state.call_start_time = utcnow()
        logger.info(f"Telephony stream started for call {self.call_id}: stream_id={event.stream_id}")
        self.state.turn_latency.vad_window_ms = build_vad_config(self.assistant_config.vad_mode).get(
            "silence_duration_ms", 0.0
        )

        self.call.status = CallStatusEnum.PROCESSING
        self.call.started_at = self.state.call_start_time
        await persist_call_record(self.call)

        # Slot was already acquired when call was created.
        if self.call.phone_number_id:
            try:
                async with db_context() as db:
                    session_service = CallSessionService(db)
                    self.call_session = await session_service.activate_session(self.call.id)
                if self.call_session:
                    self.tasks.session_heartbeat = asyncio.create_task(self._session_heartbeat_loop())
                else:
                    logger.warning(f"No CONNECTING session found for call {self.call_id}")
            except Exception:
                logger.warning("Failed to activate call session")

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

        async with db_context() as db:
            max_call_seconds = await resolve_call_budget_seconds(db, self.assistant_config)

        self.tasks.call_timeout = asyncio.create_task(self.lifecycle_manager.enforce_max_call_length(max_call_seconds))
        self.tasks.silence_monitor = asyncio.create_task(self._silence_monitor_loop())
        self.tasks.whisper_listener = asyncio.create_task(self._whisper_listener_loop())

        failsafe_delay = max_call_seconds + TIMEOUTS.MASTER_FAILSAFE_BUFFER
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
                        await session_service.heartbeat(self.call.id)
                except Exception:
                    logger.info(f"Failed to send session heartbeat for call {self.call_id}")
        except asyncio.CancelledError:
            pass

    async def _silence_monitor_loop(self) -> None:
        try:
            silence_timeout = self.assistant_config.silence_timeout_seconds
            if silence_timeout <= 0:
                return

            self._cp_mark_activity()

            while not self.state.finalized and not self.hangup_state.requested and not self.hangup_state.closing:
                await asyncio.sleep(TIMEOUTS.SILENCE_CHECK_INTERVAL)

                if self.state.finalized or self.hangup_state.requested or self.hangup_state.closing:
                    break

                if self.state.speech.user_speaking:
                    continue  # never cut a caller mid-speech; max_call_length backstops a stale flag

                elapsed_silence = time.monotonic() - self.state.speech.last_activity_monotonic
                if elapsed_silence >= silence_timeout:
                    logger.info(
                        f"Call {self.call_id} - Silence timeout reached ({elapsed_silence:.1f}s >= {silence_timeout}s)"
                    )
                    await self._cp_speak_farewell()
                    await self.update_call_messages(
                        MessageBuilder.system_message(f"Silence timeout ({silence_timeout}s) - ending call")
                    )
                    self.hangup_state.silence_timeout = True
                    await self.request_hangup(mode=HangupMode.IMMEDIATE)
                    break
                await self._maybe_idle_reengage(elapsed_silence, silence_timeout)

        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception(f"Error in silence monitor for call {self.call_id}")

    async def _whisper_listener_loop(self) -> None:
        try:
            channel = f"{LiveConnectionManager.WHISPER_CHANNEL_PREFIX}{self.call_id}"
            async with redis_context() as redis:
                pubsub = redis.pubsub()
                await pubsub.subscribe(channel)
                try:
                    async for message in pubsub.listen():
                        if self.state.finalized:
                            break
                        if message["type"] != "message":
                            continue

                        text = message["data"]
                        if isinstance(text, bytes):
                            text = text.decode()

                        logger.info(f"Call {self.call_id} - Whisper received ({len(text)} chars)")

                        await self.update_call_messages(MessageBuilder.whisper_message(text))

                        if self.provider_ws and self.provider_ws.state.name == "OPEN":
                            whisper_text = (
                                "[SUPERVISOR INSTRUCTION — not from the caller. "
                                f"Apply this guidance to your next response]: {text}"
                            )
                            # Inject as user-role text item (silent — no response.create).
                            conversation_item = {
                                "type": "conversation.item.create",
                                "item": {
                                    "type": "message",
                                    "role": MessageRoleEnum.USER,
                                    "content": [{"type": "input_text", "text": whisper_text}],
                                },
                            }
                            await self.provider_ws.send(orjson.dumps(conversation_item).decode())

                        if self.call.workspace_id:
                            await publish_workspace_event(
                                self.call.workspace_id,
                                LiveWhisperSentEvent(call_id=str(self.call.id), text=text),
                            )

                finally:
                    await pubsub.unsubscribe(channel)
                    await pubsub.aclose()

        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception(f"Error in whisper listener for call {self.call_id}")

    async def _handle_stop_event(self) -> None:
        self.state.call_end_time = utcnow()
        logger.info(f"Telephony stream stopped for call {self.call_id}")

        # Race: the telephony stop can arrive before OpenAI's response.done with token usage.
        if not self.state.pending_response_event.is_set():  # a response is still in flight
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(1.0):
                    await self.state.pending_response_event.wait()

        await self.finalize_call_once()

    async def _handle_mark_event(self, event: TelephonyMarkReceived) -> None:
        if self.state.marks_pending:  # guard before decrement — a negative count is truthy and would stall the drains
            self.state.marks_pending -= 1

    async def _handle_dtmf_event(self, event: TelephonyDTMFReceived) -> None:
        await self.dtmf_handler.handle_digit(event.digit, self.provider_ws)

    async def receive_from_provider(self) -> None:
        await self._cp_pump_provider()

    async def _cp_dispatch_provider_event(self, raw_message: str) -> None:
        response = orjson.loads(raw_message)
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
                    pcm8k = await asyncio.to_thread(resample_pcm16, pcm_data, 24000, 8000)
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
        user_transcript = response.get("transcript")
        if not user_transcript:
            return
        if self._idle_nudge_in_flight:
            return  # transcript of our own injected nudge/goodbye echoing back through the caller leg — drop it
        if not is_meaningful_transcript(user_transcript):
            logger.info(f"Call {self.call_id} - Skipped junk transcript {user_transcript!r}")
            return
        logger.info(f"Call {self.call_id} - User transcript ({len(user_transcript)} chars)")
        self._cp_on_caller_turn()  # mid-monologue prefix = activity; re-arm the idle ladder + dead-turn re-prompt
        audio_offset = self.state.speech.last_speech_start_offset_ms
        if audio_offset is None and self.recorder:
            audio_offset = self.recorder.get_offset_ms()
        await self.update_call_messages(MessageBuilder.caller_message(user_transcript, audio_offset_ms=audio_offset))
        self._launch_control_decision(list(self.state.messages))

    async def _handle_output_text_delta_event(self, response: dict[str, Any]) -> None:
        self.turn.on_text_delta(response.get("delta", ""), self.tools_executor.tool_names)

    async def _handle_audio_delta_event(self, response: dict[str, Any]) -> None:
        if "delta" in response:
            if self.turn.leak_guard.suppress_audio:
                return  # leaked tool-call JSON — never play it to the caller
            if await self.handle_audio_delta(response):
                self.turn.audio_forwarded = True  # only "heard" once the delta actually reached the caller

    async def _handle_speech_started_event(self, response: dict[str, Any]) -> None:
        if self._idle_nudge_in_flight:
            return  # our own injected nudge/goodbye echoing back — half-duplex during self-speech
        self.state.speech.user_speaking = True
        self.state.speech.last_speech_start_offset_ms = self.recorder.get_offset_ms() if self.recorder else None
        self._cp_on_caller_speech()  # caller re-engaged → re-arm the idle ladder + activity clock
        if self.turn.last_assistant_item:
            await self.handle_speech_started_event()

    async def _handle_speech_stopped_event(self, response: dict[str, Any]) -> None:
        if self._idle_nudge_in_flight:
            return  # echo of our own injected nudge/goodbye — its speech_stopped must not reset the silence clock
        now = time.monotonic()
        self.state.speech.user_speaking = False
        self.state.speech.last_speech_end_monotonic = now
        self.state.speech.last_activity_monotonic = now

    async def _handle_session_debug_event(self, response: dict[str, Any]) -> None:
        event_type = response.get("type")
        session = response.get("session", {})
        audio_config = session.get("audio", {})
        input_config = audio_config.get("input", {})
        turn_detection = input_config.get("turn_detection")

        if event_type == "session.updated":
            logger.info(f"Call {self.call_id} - Session updated. Turn detection config: {turn_detection}")
            await self._cp_fire_pending_post_swap_reply()  # swap applied → drive the specialist's first reply
        elif event_type == "session.created":
            logger.info(f"Call {self.call_id} - Session created. Turn detection config: {turn_detection}")

    async def _handle_provider_error_event(self, response: dict[str, Any]) -> None:
        if self.state.finalized or self.hangup_state.requested:
            return

        error = response.get("error", response)
        if await self._recover_if_recoverable_error(error):
            return
        logger.error(f"Call {self.call_id} - realtime provider error: {error}")
        await self.update_call_messages(MessageBuilder.system_message("Realtime provider error - ending call"))
        self.hangup_state.provider_error = True
        await self.request_hangup(mode=HangupMode.IMMEDIATE)

    async def handle_response_done(self, response: dict[str, Any]) -> None:
        is_greeting = self.state.waiting_for_initial_greeting
        produced = False
        kb_query: str | None = None
        try:
            output_items = response.get("response", {}).get("output", [])
            out = await process_response_output(
                output_items,
                self.tools_executor.tool_names,
                self.handle_tool_call,
                log_id=f"Call {self.call_id}",
            )
            # Resolve the KB-recovery query BEFORE we persist the model's turn (so the caller's question is "pending").
            kb_query = self._cp_kb_recovery_query(out.narrated_search)
            produced = out.produced_real_turn(self.turn.audio_forwarded)
            committable = out.committable_text(self.turn.audio_forwarded)
            if committable:
                logger.info(f"Call {self.call_id} - Assistant response ({len(committable)} chars)")
                audio_offset = self.state.response_start_offset_ms
                if audio_offset is None and self.recorder:
                    audio_offset = self.recorder.get_offset_ms()
                await self.update_call_messages(
                    MessageBuilder.assistant_message(
                        committable,
                        audio_offset_ms=audio_offset,
                        citations=out.citations or None,
                    )
                )

            await self.update_token_usage(response.get("response", {}).get("usage", {}))

            now_mono = time.monotonic()
            if self.call.workspace_id and (
                now_mono - self.state.last_running_cost_monotonic >= TIMEOUTS.RUNNING_COST_BROADCAST_INTERVAL
            ):
                self.state.last_running_cost_monotonic = now_mono
                try:
                    elapsed = (
                        (utcnow() - self.state.call_start_time).total_seconds() if self.state.call_start_time else 0
                    )
                    running_cost = await calculate_call_billing(self.call.workspace_id, int(elapsed))
                    await publish_workspace_event(
                        self.call.workspace_id,
                        LiveCallStatusUpdateEvent(
                            call_id=str(self.call.id),
                            data=LiveCallStatusUpdateData(billed_cost=running_cost, currency=self.call.currency),
                        ),
                    )
                except Exception as e:
                    logger.info(f"Failed to broadcast running cost for call {self.call_id}: {e}")

            if self.state.waiting_for_initial_greeting:
                self.state.waiting_for_initial_greeting = False
                logger.info(
                    f"Initial greeting response generated for call {self.call_id}, waiting for playback completion"
                )
                self.tasks.greeting_playback = asyncio.create_task(
                    self.session_manager.wait_for_greeting_playback_then_enable_vad()
                )

        except Exception:
            logger.exception(f"Error handling response_done for call {self.call_id}")
        finally:
            self.state.last_response_heard = self.turn.audio_forwarded
            self.state.pending_response_event.set()  # response done → unblock _handle_stop_event BEFORE the tail
            self.turn.on_response_done()

        await self._cp_apply_control_tail(is_greeting, produced, kb_query)

    async def handle_tool_call(self, item: dict[str, Any]) -> None:
        await self.tools_executor.handle_tool_call(item)

    @property
    def _cp_vector_store_id(self) -> str | None:
        dispatcher = getattr(getattr(self, "tools_executor", None), "dispatcher", None)
        return getattr(dispatcher, "vector_store_id", None)

    async def _cp_create_callback(self, callback_dt: datetime, notes: str | None) -> bool:
        try:
            call = self.call
            if call.direction == CallDirectionEnum.INCOMING:
                called_number, outgoing_number = call.outgoing_number, call.called_number
            else:
                called_number, outgoing_number = call.called_number, call.outgoing_number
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

    async def _cp_send_captured_message(self, summary: str, caller_name: str | None) -> bool:
        recipients = list(self.assistant_config.transcript_email_recipients or [])
        if not recipients:
            logger.warning(f"Call {self.call_id} - take_message but no transcript_email_recipients configured")
            return False
        call = self.call
        caller_contact = call.outgoing_number if call.direction == CallDirectionEnum.INCOMING else call.called_number
        try:
            await send_call_message_task.kiq(
                recipients,
                summary,
                caller_name,
                caller_contact,
                self.assistant_config.name,
            )
        except Exception:
            logger.exception(f"Call {self.call_id} - take_message enqueue failed")
            return False
        return True

    @property
    def _cp_label(self) -> str:
        return f"Call {self.call_id}"

    @property
    def _cp_caller_speaking(self) -> bool:
        return self.state.speech.user_speaking

    def _cp_mark_activity(self) -> None:
        self.state.speech.last_activity_monotonic = time.monotonic()

    @property
    def _cp_ending(self) -> bool:
        return self.hangup_state.requested

    @property
    def _cp_cost_call_id(self):
        return self.call.id

    async def _cp_swap(self, target_config: AssistantConfig) -> None:
        await self.swap_active_assistant(target_config)

    async def _cp_drain_playback(self) -> None:
        await self.lifecycle_manager.drain_playback()

    async def _cp_apply_end(self) -> None:
        logger.info(f"Call {self.call_id} - *** CONTROL END ***")
        await self.request_hangup(mode=HangupMode.IMMEDIATE)

    async def _cp_apply_escalate(self) -> None:
        phone = self.assistant_config.forward_phone_number
        if not phone:
            logger.warning(f"Call {self.call_id} - escalation requested but no forward phone number configured")
            await self.update_call_messages(
                MessageBuilder.transfer_failed_message("Номер для переадресации не настроен.")
            )
            return
        logger.info(f"Call {self.call_id} - *** CONTROL ESCALATE -> operator ***")
        await self.lifecycle_manager.drain_playback()
        await self.tools_executor.execute_transfer(phone)

    _cp_audio_rate = 8000  # telephony caller leg is 8 kHz mulaw

    async def _cp_persist_assistant_line(self, text: str) -> None:
        await self.update_call_messages(MessageBuilder.assistant_message(text))

    @property
    def _cp_can_reconnect(self) -> bool:
        return True

    async def _cp_send_reconnect_config(self, ws, system_message: str) -> None:
        await self.session_manager.send_reconnect_config(ws, system_message)

    async def _cp_on_reopen_failure(self) -> None:
        await self.finalize_call_once()

    async def _cp_emit_pcm(self, pcm: bytes, rate: int) -> None:
        mulaw = lin2ulaw(pcm)
        frame = int(rate * 0.02)  # 20 ms of mulaw (1 byte/sample)
        for i in range(0, len(mulaw), frame):
            if self.state.finalized or self.hangup_state.requested:
                break
            await self._emit_audio_frame(base64.b64encode(mulaw[i : i + frame]).decode())
            await asyncio.sleep(0.02)
        await asyncio.sleep(TIMEOUTS.IDLE_ECHO_TAIL)  # hold the guard through the PSTN round-trip + STT echo tail

    async def _mirror_pcm(self, mulaw_b64: str, direction: Literal["in", "out"]) -> None:
        try:
            pcm16 = ulaw2lin(base64.b64decode(mulaw_b64))
            if self.recorder:
                (self.recorder.enqueue_in if direction == "in" else self.recorder.enqueue_out)(pcm16)
            if self.live_manager:
                await self.live_manager.publish_audio(self.call.id, base64.b64encode(pcm16).decode())
        except Exception as e:
            if direction not in self._pcm_mirror_warned:
                self._pcm_mirror_warned.add(direction)
                logger.warning(
                    f"{direction}bound audio frame dropped for call {self.call_id}: {e} (further drops this call suppressed)"
                )

    async def _emit_audio_frame(self, delta: str) -> bool:
        if not await self.telephony.send_audio(self.websocket, delta):
            return False
        with contextlib.suppress(Exception):
            self.hangup_state.last_audio_out_monotonic = time.monotonic()
        await self._mirror_pcm(delta, "out")
        await self.send_mark()
        return True

    async def handle_audio_delta(self, response: dict[str, Any]) -> bool:
        if self.state.finalized:
            return False
        item_id = response.get("item_id")
        if item_id and item_id == self.turn.discarded_item_id:
            return False  # barge-in: drop the interrupted response's tail (Yandex streams past truncate + send_clear)
        if not await self._emit_audio_frame(response["delta"]):
            return False

        self.state.speech.last_activity_monotonic = time.monotonic()  # a delivered provider frame is channel liveness

        if self.turn.begin_response(item_id):
            self.state.speech.user_speaking = False  # new response → recover from a missing speech_stopped
            self.state.response_start_timestamp = self.state.latest_media_timestamp
            self.state.response_start_offset_ms = self.recorder.get_offset_ms() if self.recorder else None
            self.state.pending_response_event.clear()  # response in flight → _handle_stop_event will wait for it
        return True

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
            self.assistant_config.llm_model,
            self.tokens.to_units(),
        )

    async def handle_speech_started_event(self) -> None:
        item = self.turn.discard_active()  # engine: drop the interrupted response's tail until the next one
        if item is None:
            return

        if self.provider_ws and self.state.response_start_timestamp is not None:
            # Truncate at the carrier's actual played position (media clock), not server wall-clock.
            elapsed_time = self.state.latest_media_timestamp - self.state.response_start_timestamp
            truncate_event = {
                "type": "conversation.item.truncate",
                "item_id": item,
                "content_index": 0,
                "audio_end_ms": elapsed_time,
            }
            try:
                await self.provider_ws.send(orjson.dumps(truncate_event).decode())
            except Exception:
                logger.exception("Error sending truncate event")

        if not self.state.finalized:
            await self.telephony.send_clear(self.websocket)

        self.state.marks_pending = 0
        self.state.response_start_timestamp = None

    async def send_mark(self) -> None:
        if (
            self.telephony.stream_id
            and not self.state.finalized
            and await self.telephony.send_mark(self.websocket, "responsePart")
        ):
            self.state.marks_pending += 1

    async def request_hangup(self, mode: HangupMode = HangupMode.IMMEDIATE) -> None:
        if self.hangup_state.requested or self.hangup_state.closing:
            return
        self.hangup_state.closing = True

        if mode == HangupMode.GRACEFUL:
            await self._wait_for_end_call_grace()

        await self.lifecycle_manager.request_hangup()

    def _user_recently_spoke(self) -> bool:
        if self.state.speech.user_speaking:
            return True
        if self.state.speech.last_speech_end_monotonic <= 0:
            return False
        return (time.monotonic() - self.state.speech.last_speech_end_monotonic) < TIMEOUTS.END_CALL_SPEECH_GRACE

    async def _wait_for_end_call_grace(self) -> None:
        start = time.monotonic()
        deadline = start + TIMEOUTS.END_CALL_MAX_WAIT
        min_end = start + TIMEOUTS.END_CALL_MIN_GRACE

        logger.info(f"Call {self.call_id} - end_call grace period started (min {TIMEOUTS.END_CALL_MIN_GRACE}s)")

        while time.monotonic() < deadline:
            now = time.monotonic()

            if now < min_end:
                await asyncio.sleep(TIMEOUTS.END_CALL_POLL_INTERVAL)
                continue

            if self._user_recently_spoke():
                await asyncio.sleep(TIMEOUTS.END_CALL_POLL_INTERVAL)
                continue

            break

        elapsed = time.monotonic() - start
        if time.monotonic() >= deadline:
            logger.info(f"Call {self.call_id} - end_call grace max timeout reached ({elapsed:.1f}s)")
        else:
            logger.info(f"Call {self.call_id} - end_call grace completed ({elapsed:.1f}s)")

    async def _persist_call_safe(self) -> None:
        try:
            await persist_call_record(self.call)
        except Exception:
            logger.exception(f"Failed to persist call record for {self.call_id}")

    async def _bill_and_settle(self) -> None:
        self.call.billed_cost = await calculate_call_billing(self.call.workspace_id, self.call.duration)
        await self._record_realtime_cost()
        await self._persist_call_safe()
        await self._debit_and_reload()

    async def _debit_and_reload(self) -> None:
        try:
            if self.call.billed_cost:
                await debit_balance(
                    self.call.workspace_id,
                    self.call.billed_cost,
                    cost_category=CostCategoryEnum.CUSTOMER_CALL_CHARGE,
                    call_id=self.call.id,
                )
                await _maybe_trigger_auto_reload(self.call.workspace_id)
        except Exception:
            logger.exception(f"Failed to debit balance for call {self.call_id}")

    async def finalize_call_once(self) -> None:
        if self.state.finalized:
            return

        self.state.finalized = True
        self.tasks.cancel_all()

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
            p = latency_summary["pipeline"]
            i = latency_summary["inference"]
            v = latency_summary["vad"]
            latency_info = (
                f", Pipeline: median={p['median']}ms mean={p['mean']}ms "
                f"(VAD median={v['median']}ms + inference median={i['median']}ms) "
                f"[{latency_summary['turn_count']} turns]"
            )
        else:
            latency_info = ""

        await self._save_recording()
        await self._bill_and_settle()  # cost_details set earlier in _update_call_record

        logger.info(
            f"Call {self.call_id} completed - Duration: {self.call.duration}s, "
            f"Cost: {self.call.billed_cost} {self.call.currency}{latency_info}"
        )

        await self._run_post_call_analysis(end_call_reason)
        await self._end_call_session(end_call_reason)
        await self._broadcast_and_notify(end_call_reason)
        await self._close_connections()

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
        if duration >= (self.assistant_config.max_duration_seconds - 1):
            return EndCallReasonEnum.MAX_DURATION_REACHED
        return EndCallReasonEnum.USER_HANGUP

    def _update_call_record(self, end_call_reason: EndCallReasonEnum) -> None:
        start_ts = self.state.call_start_time or self.state.call_end_time
        end_ts = self.state.call_end_time
        wallclock_seconds = max(0.0, (end_ts - start_ts).total_seconds()) if start_ts and end_ts else 0.0

        self.call.status = CallStatusEnum.COMPLETED
        self.call.started_at = start_ts
        self.call.ended_at = end_ts
        self.call.end_call_reason = end_call_reason
        self.call.duration = int(wallclock_seconds)  # provisional; overwritten by recording duration in _save_recording
        self.call.cost_details = {
            "usage": serialize_units(self.tokens.to_units()),
            "wallclock_seconds": round(wallclock_seconds, 2),
            "turn_latency": self.state.turn_latency.to_summary(),
        }

    async def _save_recording(self) -> None:
        if not self.recorder or self.call.recording_key:
            return

        try:
            recording_data, recording_peaks, recording_duration = await asyncio.to_thread(
                self.recorder.stop_and_get_mp3
            )
            if recording_data:
                recording_key = f"{self.call_id}.mp3"
                await save_file(recording_key, recording_data, content_type="audio/mpeg")
                self.call.recording_key = recording_key
                self.call.recording_peaks = recording_peaks
                self.call.recording_duration = recording_duration
                self.call.duration = int(recording_duration)
                await persist_call_record(self.call)
                logger.info(f"Recording saved to storage for call {self.call_id} ({len(recording_data)} bytes)")
            else:
                logger.warning(f"No recording data for call {self.call_id} (empty audio buffer)")
        except Exception:
            logger.exception(f"Error saving recording for call {self.call_id}")

    async def _run_post_call_analysis(self, end_call_reason: EndCallReasonEnum) -> None:
        # Commit analysis before routing so email tasks see committed summary/sentiment.
        messages = list(self.state.messages)

        sentiment_result = None
        try:
            sentiment_result = await analyze_sentiment(messages)
            if sentiment_result:
                r = sentiment_result.result
                self.call.summary = r.summary
                self.call.sentiment = r.sentiment
                self.call.sentiment_score = r.sentiment_score
                self.call.mood_curve = [
                    {"score": p.score, "caller_turn_index": p.caller_turn_index} for p in r.mood_curve
                ]
                logger.info(f"Call {self.call_id} sentiment: {r.sentiment.value}, score={r.sentiment_score}")
        except Exception:
            logger.warning(f"Sentiment analysis failed for call {self.call_id}")

        # Record cost immediately so it survives later failures.
        if sentiment_result and sentiment_result.usage:
            await CostService.record_chat_completion(
                self.call.workspace_id,
                self.call.id,
                CostCategoryEnum.SENTIMENT_ANALYSIS,
                DEFAULT_AGENT_MODEL,
                sentiment_result.usage.input_tokens,
                sentiment_result.usage.output_tokens,
                cached_tokens=sentiment_result.usage.cache_read_tokens,
            )

        classification = None
        try:
            classification = await classify_call_outcome(
                messages,
                end_call_reason.value if end_call_reason else None,
                system_prompt=self.system_message,
            )

            if classification:
                self.call.outcome = classification.outcome.outcome
                self.call.outcome_summary = classification.outcome.summary
                self.call.outcome_extracted_data = classification.outcome.extracted_data
                logger.info(f"Call {self.call_id} outcome: {classification.outcome.outcome.value}")
        except Exception:
            logger.exception(f"Outcome classification failed for call {self.call_id}")

        if classification and classification.usage:
            await CostService.record_chat_completion(
                self.call.workspace_id,
                self.call.id,
                CostCategoryEnum.OUTCOME_CLASSIFICATION,
                DEFAULT_AGENT_MODEL,
                classification.usage.input_tokens,
                classification.usage.output_tokens,
                cached_tokens=classification.usage.cache_read_tokens,
            )

        # Persist before routing so email tasks read committed data.
        try:
            await persist_call_record(self.call)
        except Exception:
            logger.warning(f"Failed to persist analysis results for call {self.call_id}")

        try:
            recipients = self.assistant_config.transcript_email_recipients
            if recipients:
                await send_transcript_email_task.kiq(str(self.call.id), recipients)
                logger.info(f"Call {self.call_id} - Post-call email queued for {len(recipients)} recipient(s)")
        except Exception:
            logger.warning(f"Failed to dispatch post-call emails for call {self.call_id}")

        if self.call.assistant_id and self.assistant_config.self_improve_enabled:
            try:
                await reflect_on_call_task.kiq(str(self.call.id))
            except Exception:
                logger.warning(f"Failed to enqueue reflection for call {self.call_id}")

        if self.call.assistant_id:
            try:
                await detect_fraud_task.kiq(str(self.call.id))
            except Exception:
                logger.warning(f"Failed to enqueue fraud detection for call {self.call_id}")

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

    async def _close_connections(self) -> None:
        with contextlib.suppress(Exception):
            await self.websocket.close()
        with contextlib.suppress(Exception):
            if self.provider_ws:
                await self.provider_ws.close()

    async def finalize_call_with_error(self, error_message: str) -> None:
        if self.state.finalized:
            return

        self.state.finalized = True
        self.tasks.cancel_all()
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
                logger.warning(f"Failed to enqueue fraud detection for errored call {self.call_id}")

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


async def _maybe_trigger_auto_reload(workspace_id) -> None:
    # Best-effort: failure logged inside PaymentService and never blocks call finalization.
    try:
        async with db_context() as db:
            await PaymentService(db).trigger_auto_reload_if_needed(workspace_id)
    except Exception:
        logger.exception(f"Auto-reload trigger failed for workspace {workspace_id}")
