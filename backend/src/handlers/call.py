import asyncio
import base64
import contextlib
import logging
import time
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import orjson
import websockets
from fastapi import WebSocket
from fastapi.websockets import WebSocketDisconnect

from src.ai.call_analyst import analyze_sentiment, classify_call_outcome
from src.ai.models import DEFAULT_CHAT_MODEL, ModelProviderEnum
from src.enums.billing import CostCategoryEnum
from src.enums.campaign import ScheduleTypeEnum
from src.enums.telephony import (
    AnsweredByEnum,
    CallDirectionEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    MessageRoleEnum,
)
from src.handlers.call_helpers.audio import CallRecorder
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.dtmf import CallDTMFHandler
from src.handlers.call_helpers.events import OpenAIEventDispatcher
from src.handlers.call_helpers.latency import CallLatencyObserver
from src.handlers.call_helpers.lifecycle import CallLifecycleManager
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput
from src.handlers.call_helpers.pcm_audio import lin2ulaw, resample_pcm16, ulaw2lin
from src.handlers.call_helpers.provider import build_ws_connection_params, get_provider
from src.handlers.call_helpers.session import CallSessionManager
from src.handlers.call_helpers.state import CallState, HangupMode, HangupState, TaskState, TokenUsage
from src.handlers.call_helpers.telephony.base import TelephonyControlClient, TelephonyProvider
from src.handlers.call_helpers.telephony.events import (
    TelephonyDTMFReceived,
    TelephonyMarkReceived,
    TelephonyMediaReceived,
    TelephonyStreamStarted,
    TelephonyStreamStopped,
)
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.infrastructure.db import db_context
from src.infrastructure.redis import redis_context
from src.infrastructure.storage import save_file
from src.models.call import Call
from src.models.call import Call as CallModel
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
from src.services.billing import calculate_billable_cost, calculate_call_billing, debit_balance
from src.services.call_session import HEARTBEAT_INTERVAL_SECONDS, CallSessionService
from src.services.cost_tracking import CostService
from src.services.live import LiveConnectionManager, publish_workspace_event
from src.services.payment import PaymentService
from src.taskiq.tasks.notification import notify_workspace_new_call_task
from src.taskiq.tasks.reflection import reflect_on_call_task
from src.utils.text_utils import substitute_variables
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class CallWebSocketHandler:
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
        self.provider = get_provider(self.assistant_config.llm_model)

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
        self.openai_dispatcher.register("response.done", self._handle_response_done_event)
        self.openai_dispatcher.register("response.output_audio.delta", self._handle_audio_delta_event)
        self.openai_dispatcher.register("input_audio_buffer.speech_started", self._handle_speech_started_event)
        self.openai_dispatcher.register("input_audio_buffer.speech_stopped", self._handle_speech_stopped_event)
        self.openai_dispatcher.register("session.updated", self._handle_session_debug_event)
        self.openai_dispatcher.register("session.created", self._handle_session_debug_event)

    @asynccontextmanager
    async def _call_resources(self):
        try:
            if self.assistant_config.recording_enabled:
                self.recorder = CallRecorder()
                self.recorder.start()

            yield

        finally:
            self.tasks.cancel_all()

    async def handle_call(self) -> None:
        logger.info(f"Starting WebSocket handler for call {self.call_id}")

        try:
            ws_url, ws_headers = build_ws_connection_params(
                self.assistant_config.llm_model,
                self.assistant_config.temperature,
            )
            async with websockets.connect(ws_url, additional_headers=ws_headers) as provider_ws:
                self.provider_ws = provider_ws
                await self.initialize_session(provider_ws)

                async with self._call_resources():
                    await asyncio.gather(self.receive_from_caller(provider_ws), self.receive_from_provider(provider_ws))

        except Exception as e:
            logger.exception(f"Error in call handler for {self.call_id}")
            await self.finalize_call_with_error(str(e))
        finally:
            self.provider_ws = None

    async def initialize_session(self, provider_ws) -> None:
        tools = await self.tools_executor.build_tools_list()
        await self.session_manager.initialize_session(provider_ws, tools)

    async def update_call_messages(self, message: MessageInput) -> None:
        if self.state.messages:
            last_msg = self.state.messages[-1]
            if last_msg.speaker == message.speaker and last_msg.content == message.content:
                logger.debug(f"Skipping duplicate message for call {self.call_id}: {message.content[:50]}...")
                return

        # Use in-memory list length (before append) to avoid lazy loading self.call.messages.
        sequence = len(self.state.messages)
        message = Message(
            call_id=self.call.id,
            speaker=message.speaker,
            content=message.content,
            sequence=sequence,
            audio_offset_ms=message.audio_offset_ms,
        )

        self.state.messages.append(message)

        async with db_context() as db:
            db.add(message)
            await db.commit()

        logger.debug(f"Saved message {sequence} for call {self.call_id}")

        if self.call.workspace_id:
            await publish_workspace_event(
                self.call.workspace_id,
                LiveTranscriptUpdateEvent(
                    call_id=str(self.call.id),
                    message=LiveTranscriptMessage(
                        speaker=message.speaker.value,
                        message=message.content,
                        audio_offset_ms=message.audio_offset_ms,
                    ),
                ),
            )

    async def receive_from_caller(self, provider_ws) -> None:
        try:
            async for message in self.websocket.iter_text():
                event = self.telephony.parse_event(message)
                if event is None:
                    continue

                match event:
                    case TelephonyStreamStarted():
                        await self._handle_start_event(event)
                    case TelephonyMediaReceived():
                        self.state.turn_latency.mark_media_received(time.monotonic())
                        await self._handle_media_event(event, provider_ws=provider_ws)
                    case TelephonyStreamStopped():
                        await self._handle_stop_event()
                    case TelephonyMarkReceived():
                        await self._handle_mark_event(event)
                    case TelephonyDTMFReceived():
                        await self._handle_dtmf_event(event, provider_ws=provider_ws)

        except WebSocketDisconnect:
            logger.info(f"Client disconnected for call {self.call_id}")
            self.state.call_end_time = utcnow()
            await self.finalize_call_once()
        except Exception:
            if not self.state.finalized:
                logger.exception(f"Error in receive_from_caller for call {self.call_id}")
                self.state.call_end_time = utcnow()
                await self.finalize_call_once()

    async def _handle_media_event(self, event: TelephonyMediaReceived, provider_ws) -> None:
        if provider_ws.state.name == "OPEN":
            self.state.latest_media_timestamp = event.timestamp

            if self.provider == ModelProviderEnum.GOOGLE:
                # Telephony sends mulaw 8kHz → decode to PCM16 8kHz → Gemini resamples internally.
                mulaw_bytes = base64.b64decode(event.audio_payload)
                pcm16_8k = ulaw2lin(mulaw_bytes)
                audio_msg = {
                    "realtimeInput": {
                        "audio": {
                            "data": base64.b64encode(pcm16_8k).decode(),
                            "mimeType": "audio/pcm;rate=8000",
                        },
                    },
                }
                await provider_ws.send(orjson.dumps(audio_msg).decode())
            elif self.provider == ModelProviderEnum.YANDEX:
                # Telephony sends mulaw 8kHz → decode to PCM16 8kHz → resample to 24kHz for Yandex.
                mulaw_bytes = base64.b64decode(event.audio_payload)
                pcm16_8k = ulaw2lin(mulaw_bytes)
                pcm16_24k = resample_pcm16(pcm16_8k, 8000, 24000)
                audio_append = {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(pcm16_24k).decode(),
                }
                await provider_ws.send(orjson.dumps(audio_append).decode())
            else:
                audio_append = {"type": "input_audio_buffer.append", "audio": event.audio_payload}
                await provider_ws.send(orjson.dumps(audio_append).decode())

            try:
                mulaw_bytes = base64.b64decode(event.audio_payload)
                pcm16_bytes = ulaw2lin(mulaw_bytes)
                if self.recorder:
                    self.recorder.enqueue_in(pcm16_bytes)
                if self.live_manager:
                    await self.live_manager.publish_audio(self.call.id, base64.b64encode(pcm16_bytes).decode())
            except Exception:
                logger.debug("Failed to process incoming audio for recording")

    async def _handle_start_event(self, event: TelephonyStreamStarted) -> None:
        self.state.call_start_time = utcnow()
        logger.info(f"Telephony stream started for call {self.call_id}: stream_id={event.stream_id}")

        self.call.status = CallStatusEnum.PROCESSING
        self.call.started_at = self.state.call_start_time
        async with db_context() as db:
            await db.merge(self.call)
            await db.commit()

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

        self.tasks.call_timeout = asyncio.create_task(self.lifecycle_manager.enforce_max_call_length())
        self.tasks.silence_monitor = asyncio.create_task(self._silence_monitor_loop())
        self.tasks.whisper_listener = asyncio.create_task(self._whisper_listener_loop())

        failsafe_delay = self.assistant_config.max_duration_seconds + TIMEOUTS.MASTER_FAILSAFE_BUFFER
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
                    logger.warning(f"Failed to send session heartbeat for call {self.call_id}")
        except asyncio.CancelledError:
            pass

    async def _silence_monitor_loop(self) -> None:
        try:
            silence_timeout = self.assistant_config.silence_timeout_seconds
            if silence_timeout <= 0:
                return

            self.state.speech.last_activity_monotonic = time.monotonic()

            while not self.state.finalized and not self.hangup_state.requested:
                await asyncio.sleep(TIMEOUTS.SILENCE_CHECK_INTERVAL)

                if self.state.finalized or self.hangup_state.requested:
                    break

                elapsed_silence = time.monotonic() - self.state.speech.last_activity_monotonic
                if elapsed_silence >= silence_timeout:
                    logger.info(
                        f"Call {self.call_id} - Silence timeout reached ({elapsed_silence:.1f}s >= {silence_timeout}s)"
                    )
                    await self.update_call_messages(
                        MessageBuilder.system_message(f"Silence timeout ({silence_timeout}s) - ending call")
                    )
                    self.hangup_state.silence_timeout = True
                    await self.request_hangup(mode=HangupMode.IMMEDIATE)
                    break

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
                            if self.provider == ModelProviderEnum.GOOGLE:
                                await self.provider_ws.send(
                                    orjson.dumps({"realtimeInput": {"text": whisper_text}}).decode()
                                )
                            else:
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

        # Race: Twilio's stop can arrive before OpenAI's response.done with token usage.
        if self.state.response_in_progress:
            logger.debug(f"Waiting for pending response.done for call {self.call_id}")
            try:
                await asyncio.wait_for(self.state.pending_response_event.wait(), timeout=1.0)
            except TimeoutError:
                logger.debug(f"Timeout waiting for response.done for call {self.call_id}")

        await self.finalize_call_once()

    async def _handle_mark_event(self, event: TelephonyMarkReceived) -> None:
        if self.state.mark_queue:
            self.state.mark_queue.popleft()

    async def _handle_dtmf_event(self, event: TelephonyDTMFReceived, provider_ws) -> None:
        await self.dtmf_handler.handle_digit(event.digit, provider_ws)

    async def receive_from_provider(self, provider_ws) -> None:
        try:
            async for raw_message in provider_ws:
                response = orjson.loads(raw_message)

                if self.provider == ModelProviderEnum.GOOGLE:
                    # Gemini token usage is sent per-chunk, not per-turn.
                    if "usageMetadata" in response:
                        self.tokens.update_from_gemini(response["usageMetadata"])

                    for normalized in self._normalize_gemini_event(response):
                        await self.openai_dispatcher.dispatch_openai_event(normalized)
                elif self.provider == ModelProviderEnum.YANDEX:
                    normalized = self._normalize_yandex_event(response)
                    await self.openai_dispatcher.dispatch_openai_event(normalized)
                else:
                    await self.openai_dispatcher.dispatch_openai_event(response)

                if self.state.finalized:
                    break

        except Exception:
            logger.exception(f"Error in receive_from_provider for call {self.call_id}")
            await self.finalize_call_once()

    def _normalize_gemini_event(self, msg: dict) -> list[dict]:
        """Convert Gemini Live API message to OpenAI-compatible event(s)."""
        events = []

        if "setupComplete" in msg:
            events.append({"type": "session.created"})
            return events

        if "toolCall" in msg:
            tool_call = msg["toolCall"]
            output_items = [
                {
                    "type": "function_call",
                    "call_id": fc.get("id", ""),
                    "name": fc.get("name", ""),
                    "arguments": orjson.dumps(fc.get("args", {})).decode(),
                }
                for fc in tool_call.get("functionCalls", [])
            ]
            events.append({"type": "response.done", "response": {"output": output_items}})
            return events

        server_content = msg.get("serverContent", {})
        if not server_content:
            return events

        model_turn = server_content.get("modelTurn", {})
        for part in model_turn.get("parts", []):
            if "inlineData" in part:
                # Gemini sends PCM16 24kHz — convert to mulaw 8kHz for Twilio.
                audio_b64 = part["inlineData"].get("data", "")
                if audio_b64:
                    try:
                        pcm24k = base64.b64decode(audio_b64)
                        pcm8k = resample_pcm16(pcm24k, 24000, 8000)
                        mulaw = lin2ulaw(pcm8k)
                        events.append(
                            {
                                "type": "response.output_audio.delta",
                                "delta": base64.b64encode(mulaw).decode(),
                            }
                        )
                    except Exception:
                        logger.debug("Failed to convert Gemini audio")

        input_tx = server_content.get("inputTranscription", {})
        if input_tx.get("text"):
            events.append(
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": input_tx["text"],
                }
            )

        # Don't dispatch outputTranscription — we extract from response.done.
        output_tx = server_content.get("outputTranscription", {})
        if output_tx.get("text"):
            logger.debug(f"Call {self.call_id} - Gemini output transcript: {output_tx['text'][:100]}")

        if server_content.get("interrupted"):
            events.append({"type": "input_audio_buffer.speech_started"})

        if server_content.get("turnComplete"):
            transcripts = []
            if output_tx.get("text"):
                transcripts.append(output_tx["text"])

            events.append(
                {
                    "type": "response.done",
                    "response": {
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": t} for t in transcripts],
                            }
                        ]
                        if transcripts
                        else [],
                    },
                }
            )

        return events

    def _normalize_yandex_event(self, msg: dict) -> dict:
        event_type = msg.get("type", "")

        # Convert PCM16 44.1kHz → mulaw 8kHz for Twilio.
        if event_type in ("response.audio.delta", "response.output_audio.delta"):
            audio_b64 = msg.get("delta", "")
            if audio_b64:
                try:
                    pcm_data = base64.b64decode(audio_b64)
                    pcm8k = resample_pcm16(pcm_data, 44100, 8000)
                    mulaw = lin2ulaw(pcm8k)
                    return {
                        **msg,
                        "type": "response.output_audio.delta",
                        "delta": base64.b64encode(mulaw).decode(),
                    }
                except Exception:
                    logger.debug("Failed to convert Yandex audio")
                    return msg

        return msg

    async def _handle_transcription(self, response: dict[str, Any]) -> None:
        user_transcript = response.get("transcript")
        if user_transcript:
            logger.info(f"Call {self.call_id} - User transcript ({len(user_transcript)} chars)")
            self.state.speech.last_transcript_monotonic = time.monotonic()
            audio_offset = self.state.speech.last_speech_start_offset_ms
            if audio_offset is None and self.recorder:
                audio_offset = self.recorder.get_offset_ms()
            await self.update_call_messages(
                MessageBuilder.caller_message(user_transcript, audio_offset_ms=audio_offset)
            )

    async def _handle_response_done_event(self, response: dict[str, Any]) -> None:
        await self.handle_response_done(response)

    async def _handle_audio_delta_event(self, response: dict[str, Any]) -> None:
        if "delta" in response:
            # Reset silence timer: assistant is producing audio, so the call is active.
            self.state.speech.last_activity_monotonic = time.monotonic()
            await self.handle_audio_delta(response)

    async def _handle_speech_started_event(self, response: dict[str, Any]) -> None:
        now = time.monotonic()
        self.state.speech.user_speaking = True
        self.state.speech.last_speech_start_monotonic = now
        self.state.speech.last_speech_start_offset_ms = self.recorder.get_offset_ms() if self.recorder else None
        self.state.speech.last_activity_monotonic = now
        if self.state.last_assistant_item:
            await self.handle_speech_started_event()

    async def _handle_speech_stopped_event(self, response: dict[str, Any]) -> None:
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
        elif event_type == "session.created":
            logger.info(f"Call {self.call_id} - Session created. Turn detection config: {turn_detection}")

    async def handle_response_done(self, response: dict[str, Any]) -> None:
        try:
            output_items = response.get("response", {}).get("output", [])
            transcripts = []

            for item in output_items:
                if item.get("type") in ("function_call", "tool_call"):
                    await self.handle_tool_call(item)

                for content in item.get("content", []):
                    if content.get("type") == "output_audio" and "transcript" in content:
                        transcripts.append(content["transcript"])
                    elif content.get("type") == "output_text" and "text" in content:
                        transcripts.append(content["text"])
                    elif content.get("type") in ("tool_call", "function_call"):
                        await self.handle_tool_call(content)

            full_text = " ".join(t.strip() for t in transcripts if t and t.strip())
            if full_text:
                logger.info(f"Call {self.call_id} - Assistant response ({len(full_text)} chars)")
                audio_offset = self.state.response_start_offset_ms
                if audio_offset is None and self.recorder:
                    audio_offset = self.recorder.get_offset_ms()
                await self.update_call_messages(
                    MessageBuilder.assistant_message(full_text, audio_offset_ms=audio_offset)
                )

            await self.update_token_usage(response.get("response", {}).get("usage", {}))

            if self.call.workspace_id:
                try:
                    elapsed = (
                        (utcnow() - self.state.call_start_time).total_seconds() if self.state.call_start_time else 0
                    )
                    running_cost = calculate_billable_cost(elapsed, self.call.currency)
                    await publish_workspace_event(
                        self.call.workspace_id,
                        LiveCallStatusUpdateEvent(
                            call_id=str(self.call.id),
                            data=LiveCallStatusUpdateData(billed_cost=running_cost, currency=self.call.currency),
                        ),
                    )
                except Exception:
                    logger.debug(f"Failed to broadcast running cost for call {self.call_id}")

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
            self.state.response_in_progress = False
            self.state.pending_response_event.set()

    async def handle_tool_call(self, item: dict[str, Any]) -> None:
        await self.tools_executor.handle_tool_call(item)

    async def handle_audio_delta(self, response: dict[str, Any]) -> None:
        if self.state.finalized:
            return
        if not await self.telephony.send_audio(self.websocket, response["delta"]):
            return

        with contextlib.suppress(Exception):
            self.hangup_state.last_audio_out_monotonic = time.monotonic()

        try:
            mulaw_bytes = base64.b64decode(response["delta"])
            pcm16_bytes = ulaw2lin(mulaw_bytes)
            if self.recorder:
                self.recorder.enqueue_out(pcm16_bytes)
            if self.live_manager:
                await self.live_manager.publish_audio(self.call.id, base64.b64encode(pcm16_bytes).decode())
        except Exception:
            logger.debug("Failed to process outgoing audio for recording")

        if response.get("item_id") and response["item_id"] != self.state.last_assistant_item:
            self.state.response_start_timestamp = self.state.latest_media_timestamp
            self.state.response_start_offset_ms = self.recorder.get_offset_ms() if self.recorder else None
            self.state.last_assistant_item = response["item_id"]
            self.state.response_in_progress = True
            self.state.pending_response_event.clear()

        await self.send_mark()

    async def update_token_usage(self, usage: dict[str, Any]) -> None:
        if usage:
            try:
                self.tokens.update_from_openai(usage)
            except Exception:
                logger.exception(f"Error updating token usage for call {self.call_id}")

    async def handle_speech_started_event(self) -> None:
        if self.state.mark_queue and self.state.response_start_timestamp is not None:
            elapsed_time = self.state.latest_media_timestamp - self.state.response_start_timestamp

            if self.state.last_assistant_item and self.provider_ws and self.provider != ModelProviderEnum.GOOGLE:
                # Gemini handles barge-in server-side; only OpenAI needs explicit truncation.
                truncate_event = {
                    "type": "conversation.item.truncate",
                    "item_id": self.state.last_assistant_item,
                    "content_index": 0,
                    "audio_end_ms": elapsed_time,
                }
                try:
                    await self.provider_ws.send(orjson.dumps(truncate_event).decode())
                    logger.debug(f"Sent truncate event for call {self.call_id}")
                except Exception:
                    logger.exception("Error sending truncate event")

            if not self.state.finalized:
                await self.telephony.send_clear(self.websocket)

            self.state.mark_queue.clear()
            self.state.last_assistant_item = None
            self.state.response_start_timestamp = None

    async def send_mark(self) -> None:
        if (
            self.telephony.stream_id
            and not self.state.finalized
            and await self.telephony.send_mark(self.websocket, "responsePart")
        ):
            self.state.mark_queue.append("responsePart")

    async def request_hangup(self, mode: HangupMode = HangupMode.IMMEDIATE) -> None:
        if self.hangup_state.requested:
            return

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
        """Wait after end_call to capture trailing speech.

        Always waits at least END_CALL_MIN_GRACE; if user is still speaking,
        keeps waiting until they stop + additional grace, capped at END_CALL_MAX_WAIT.
        """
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

    async def finalize_call_once(self) -> None:
        if self.state.finalized:
            return

        self.state.finalized = True
        self.tasks.cancel_all()
        logger.debug(f"Cancelled background tasks for call {self.call_id}")

        if self.state.call_end_time is None:
            self.state.call_end_time = utcnow()

        logger.info(f"Finalizing call {self.call_id}")

        end_call_reason = self._determine_end_call_reason()
        self._update_call_record(end_call_reason)

        async with db_context() as db:
            await db.merge(self.call)
            await db.commit()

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

        # Customer cost — computed ONCE, after final duration is known (recording or wallclock).
        self.call.billed_cost = await calculate_call_billing(
            self.call.workspace_id,
            self.call.duration,
            self.call.currency,
        )

        await CostService.record_realtime_tokens(
            self.call.workspace_id,
            self.call.id,
            self.call.cost_details,
            self.assistant_config.llm_model,
        )
        async with db_context() as db:
            await db.merge(self.call)
            await db.commit()

        # Pay-as-you-go: debit the prepaid balance by what we just billed,
        # then fire auto-reload if enabled and balance fell below threshold.
        if self.call.billed_cost:
            await debit_balance(self.call.workspace_id, self.call.billed_cost)
            await _maybe_trigger_auto_reload(self.call.workspace_id)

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

        price_text_usd, price_audio_usd, price_total_usd = self.tokens.calculate_cost(self.assistant_config.llm_model)

        self.call.status = CallStatusEnum.COMPLETED
        self.call.started_at = start_ts
        self.call.ended_at = end_ts
        self.call.end_call_reason = end_call_reason
        self.call.duration = int(wallclock_seconds)  # provisional; overwritten by recording duration in _save_recording
        self.call.cost_details = {
            "price_text_usd": round(price_text_usd, 6),
            "price_audio_usd": round(price_audio_usd, 6),
            "price_total_usd": round(price_total_usd, 6),
            "wallclock_seconds": round(wallclock_seconds, 2),
            "tokens": self.tokens.to_dict(),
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
                async with db_context() as db:
                    await db.merge(self.call)
                    await db.commit()
                logger.info(f"Recording saved to storage for call {self.call_id} ({len(recording_data)} bytes)")
            else:
                logger.warning(f"No recording data for call {self.call_id} (empty audio buffer)")
        except Exception:
            logger.exception(f"Error saving recording for call {self.call_id}")

    async def _run_post_call_analysis(self, end_call_reason: EndCallReasonEnum) -> None:
        # Analysis results are committed to DB before outcome routing so that
        # background tasks (e.g. email) read committed summary/sentiment data.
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
                DEFAULT_CHAT_MODEL,
                sentiment_result.usage.input_tokens,
                sentiment_result.usage.output_tokens,
            )

        classification = None
        try:
            answered_by = self.call.answered_by.value if self.call.answered_by else None
            classification = await classify_call_outcome(
                messages,
                answered_by,
                end_call_reason.value if end_call_reason else None,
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
                DEFAULT_CHAT_MODEL,
                classification.usage.input_tokens,
                classification.usage.output_tokens,
            )

        # Persist before routing so email tasks read committed data.
        try:
            async with db_context() as db:
                await db.merge(self.call)
                await db.commit()
        except Exception:
            logger.warning(f"Failed to persist analysis results for call {self.call_id}")

        try:
            recipients = self.assistant_config.transcript_email_recipients
            if recipients:
                from src.taskiq.tasks.email import send_transcript_email_task

                await send_transcript_email_task.kiq(str(self.call.id), recipients)
                logger.info(f"Call {self.call_id} - Post-call email queued for {recipients}")
        except Exception:
            logger.warning(f"Failed to dispatch post-call emails for call {self.call_id}")

        # Auto-retry is gated on connection metadata (answered_by / end_reason), not the
        # LLM outcome bucket — "did the callee pick up?" is signal, not inference. This
        # also means retry still works if classification failed.
        NON_HUMAN_PICKUPS = {
            AnsweredByEnum.MACHINE_START,
            AnsweredByEnum.MACHINE_END_BEEP,
            AnsweredByEnum.MACHINE_END_SILENCE,
            AnsweredByEnum.FAX,
        }
        no_connection = (
            self.call.answered_by in NON_HUMAN_PICKUPS or end_call_reason == EndCallReasonEnum.VOICEMAIL_DETECTED
        )
        if (
            no_connection
            and self.assistant_config.auto_retry_enabled
            and self.call.retry_count < self.assistant_config.auto_retry_max_attempts
        ):
            try:
                delay = timedelta(minutes=self.assistant_config.auto_retry_delay_minutes)
                scheduled_at = utcnow() + delay

                call = self.call
                if call.direction == CallDirectionEnum.INCOMING:
                    called_number, outgoing_number = call.outgoing_number, call.called_number
                else:
                    called_number, outgoing_number = call.called_number, call.outgoing_number

                async with db_context() as db:
                    retry_call = CallModel(
                        direction=CallDirectionEnum.OUTGOING,
                        called_number=called_number,
                        outgoing_number=outgoing_number,
                        workspace_id=call.workspace_id,
                        assistant_id=call.assistant_id,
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
                    db.add(retry_call)
                    await db.commit()

                max_attempts = self.assistant_config.auto_retry_max_attempts
                logger.info(
                    f"Call {self.call_id} - Auto-retry scheduled for {scheduled_at} "
                    f"(attempt {call.retry_count + 1}/{max_attempts})"
                )
            except Exception:
                logger.warning(f"Failed to schedule auto-retry for call {self.call_id}")

        if self.call.assistant_id and self.assistant_config.self_improve_enabled:
            try:
                await reflect_on_call_task.kiq(str(self.call.id))
            except Exception:
                logger.warning(f"Failed to enqueue reflection for call {self.call_id}")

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

            # taskiq task does its own DB roundtrip so we don't hold
            # a session open during the bot HTTP calls.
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

        # Bill for actual duration even on error — resources were consumed.
        self.call.billed_cost = await calculate_call_billing(
            self.call.workspace_id,
            self.call.duration,
            self.call.currency,
        )

        price_text, price_audio, price_total = self.tokens.calculate_cost(self.assistant_config.llm_model)
        self.call.cost_details = {
            "price_text_usd": round(price_text, 6),
            "price_audio_usd": round(price_audio, 6),
            "price_total_usd": round(price_total, 6),
            "tokens": self.tokens.to_dict(),
        }

        await CostService.record_realtime_tokens(
            self.call.workspace_id,
            self.call.id,
            self.call.cost_details,
            self.assistant_config.llm_model,
        )
        async with db_context() as db:
            await db.merge(self.call)
            await db.commit()

        if self.call.billed_cost:
            await debit_balance(self.call.workspace_id, self.call.billed_cost)
            await _maybe_trigger_auto_reload(self.call.workspace_id)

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
        logger.exception("Auto-reload trigger failed for workspace %s", workspace_id)
