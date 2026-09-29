import asyncio
import base64
import contextlib
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import orjson
from fastapi import WebSocket
from fastapi.websockets import WebSocketDisconnect

from src.ai.prompt_assembler import prepend_handoff_preamble
from src.config import CONFIG
from src.enums.assistant import FirstMessageModeEnum
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import CallDirectionEnum, SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers.caller_vad import CallerVoiceProbe
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.control_plane import ControlPlaneMixin
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput, TranscriptAction, transcript_action
from src.handlers.call_helpers.pcm_audio import resample_pcm16
from src.handlers.call_helpers.provider import connect_realtime_ws
from src.handlers.call_helpers.realtime_provider import get_realtime_provider
from src.handlers.call_helpers.response_lifecycle import ResponseCompletion
from src.handlers.call_helpers.response_output import ResponseOrigin
from src.handlers.call_helpers.session import BROWSER_AUDIO_FORMAT, BROWSER_BYTES_PER_MS
from src.handlers.call_helpers.state import ConversationState, TokenUsage
from src.handlers.call_helpers.tool_classification import NO_TOOLS, ToolClassification, classify_tools
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.handlers.call_helpers.tool_runner import ToolCallRunner
from src.handlers.call_helpers.turn_engine import (
    Intent,
    TruncateResponse,
    TurnEngine,
    send_truncate,
)
from src.integrations.base import IntegrationOutcome
from src.schemas.call import AssistantConfig
from src.services.cost_tracking import CostService
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class WebCallState(ConversationState):
    session_id: str
    start_time: datetime | None = None
    end_time: datetime | None = None
    ending: bool = False
    call_ended_sent: bool = False
    tokens: TokenUsage = field(default_factory=TokenUsage)


class WebCallHandler(ControlPlaneMixin):
    SUPPORTS_MANUAL_TURNS = True
    state: WebCallState
    _cp_audio_rate = 24000
    _cp_bytes_per_ms = BROWSER_BYTES_PER_MS
    _cp_chunk_seconds = TIMEOUTS.INJECTED_CHUNK_SECONDS
    _cp_playback_lead_seconds = TIMEOUTS.INJECTED_PLAYBACK_LEAD

    def __init__(
        self,
        websocket: WebSocket,
        assistant_config: AssistantConfig,
        user_id: UUID,
        assistant_id: UUID,
    ) -> None:
        self.session_id = str(uuid4())
        self.websocket = websocket
        self.assistant_config = assistant_config
        self.user_id = user_id
        self.assistant_id = assistant_id
        self.system_message = assistant_config.system_prompt
        self.state = WebCallState(session_id=self.session_id)
        self.provider_ws: Any | None = None
        self.realtime = get_realtime_provider(CONFIG.REALTIME_MODEL)
        self.silence_monitor_task: asyncio.Task | None = None
        self.max_duration_task: asyncio.Task | None = None
        self.ending_task: asyncio.Task | None = None
        self.clock = ConversationClock()
        self._cp_init_caller_turns()
        self.voice_probe = CallerVoiceProbe()
        self.turn = TurnEngine(self.clock.now)
        self.tools: ToolClassification = NO_TOOLS
        self.tool_runner = ToolCallRunner(
            self._handle_tool_call,
            f"Web call {self.session_id}",
            self._cp_tool_generation,
            self._cp_capture_tool_authority,
        )
        self.dispatcher = ToolDispatcher(
            ctx=ToolContext(
                assistant_config=assistant_config,
                assistant_id=assistant_id,
                session_id=self.session_id,
                caller_direction=None,
                test_mode=True,
            ),
            transcript=self.state.messages,
        )

    async def _cp_reset_caller_voice_source(self) -> None:
        self.voice_probe.reset()

    async def handle_session(self) -> None:
        logger.info(f"Starting web call session {self.session_id}")
        self.state.start_time = utcnow()
        tasks: set[asyncio.Task] = set()

        try:
            ws_url, ws_headers = self.realtime.connection_params(CONFIG.REALTIME_MODEL)
            self.provider_ws = await connect_realtime_ws(ws_url, ws_headers)

            await self.send_to_browser({"type": "session.started", "session_id": self.session_id})
            self._cp_provider_task = asyncio.create_task(self.send_to_browser_from_openai())
            await self.initialize_session(self.provider_ws)

            self.silence_monitor_task = asyncio.create_task(self._silence_monitor_loop())
            self.max_duration_task = asyncio.create_task(self._max_duration_loop(LIMITS.MAX_CALL_LENGTH))

            tasks = {asyncio.create_task(self.receive_from_browser()), self._cp_provider_task}
            tasks.add(self.silence_monitor_task)
            tasks.add(self.max_duration_task)
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()

        except WebSocketDisconnect:
            logger.info(f"Browser disconnected from web call {self.session_id}")
        except Exception as e:
            logger.exception(f"Error in web call {self.session_id}")
            await self.send_to_browser({"type": "error", "message": str(e)})
        finally:
            self.state.ending = True
            self.state.finalized = True
            self._cp_stop_self_speech()
            self.state.end_time = utcnow()
            self.tape.note_end(self.clock.now(), self._cp_caller_turns, "session_closed")
            pending = tasks - {self._cp_provider_task}
            if self.ending_task is not None:
                pending.add(self.ending_task)
            for task in pending:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            await self._cp_close_provider()
            self._cancel_pending_control()
            self._cancel_control_tail()
            self._cancel_post_swap_fallback()
            self._cp_cancel_caller_turn_tasks()
            await self._cp_settle_consented_callback()
            await self.tool_runner.drain()
            await self._cp_drain_history()
            await self._cp_drain_costs()

            await self._record_session_cost()

            logger.info(f"Web call session {self.session_id} ended")

    async def initialize_session(self, ws) -> None:
        await self._cp_open_session(ws)
        logger.info(f"Web call {self.session_id} - Session initialized with voice={self.assistant_config.voice}")

    def _cp_opening_line(self) -> str | None:
        config = self.assistant_config
        speaks_first = config.first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST
        return config.first_message if speaks_first and config.first_message else None

    async def _cp_push_session_update(
        self,
        ws,
        turn_detection: dict | None,
        system_message: str,
        arm_turn_detection: bool,
    ) -> None:
        tools = await self.dispatcher.build_tools()
        self.tools = classify_tools(tools)
        session_update = self.realtime.build_session_update(
            config=self.assistant_config,
            system_message=system_message,
            tools=tools,
            turn_detection=turn_detection,
            arm_turn_detection=arm_turn_detection,
            audio_format=BROWSER_AUDIO_FORMAT,
        )
        await ws.send(orjson.dumps(session_update).decode())

    async def receive_from_browser(self) -> None:
        try:
            while not self.state.finalized:
                message = await self.websocket.receive_text()

                data = orjson.loads(message)
                event_type = data.get("type")

                if event_type == "audio":
                    ws = self.provider_ws
                    if (ws is not None and ws.state.name == "OPEN") or self._cp_session_suspended:
                        if self._cp_owns_caller_turns:
                            pcm24k = base64.b64decode(data["audio"])
                            await self._cp_caller_turns_frame(pcm24k, 24000)
                            for voice in self.voice_probe.observe(pcm24k, 24000):
                                await self._cp_caller_vad_event(voice)
                        else:
                            audio_append = {"type": "input_audio_buffer.append", "audio": data["audio"]}
                            await ws.send(orjson.dumps(audio_append).decode())
                            if self.realtime.meters_audio_seconds:
                                self.state.tokens.add_input_audio(len(base64.b64decode(data["audio"])), 24000)

                elif event_type == "playback_position":
                    self._cp_on_playback_position(data.get("item_id"), int(data.get("played_ms") or 0))

                elif event_type == "playback":
                    await self._cp_own_playout(bool(data.get("active")))

                elif event_type == "end":
                    logger.info(f"Web call {self.session_id} - Browser requested end")
                    await self._send_call_ended("client_end")
                    break

        except WebSocketDisconnect:
            logger.info(f"Browser disconnected from web call {self.session_id}")
        except RuntimeError:
            logger.info(f"Browser connection closed for web call {self.session_id}")
        except Exception:
            logger.exception(f"Error receiving from browser in web call {self.session_id}")
        finally:
            self.state.finalized = True

    async def _cp_leg_echo_over_injected_line(self) -> None:
        await self._cp_abort_self_speech()

    @property
    def _cp_call_direction(self) -> CallDirectionEnum:
        return CallDirectionEnum.INCOMING

    @property
    def _cp_leg_echo_free_input(self) -> bool:
        return True

    async def _cp_leg_speech_started(self) -> None:
        origin = self._cp_on_caller_speech()
        for intent in self.turn.on_speech_started():
            if isinstance(intent, TruncateResponse):
                await send_truncate(self.provider_ws, intent, self._cp_label)
        await self.send_to_browser({"type": "user_speaking", "speaking": True})
        await self._cp_amend_interrupted_history(origin)

    async def _cp_leg_speech_stopped(self) -> None:
        self.turn.on_speech_stopped()
        await self.send_to_browser({"type": "user_speaking", "speaking": False})

    async def _cp_leg_forward_caller_pcm(self, pcm: bytes, rate: int) -> None:
        ws = self.provider_ws
        if ws is None or ws.state.name != "OPEN":
            return
        pcm24k = pcm if rate == 24000 else resample_pcm16(pcm, rate, 24000)
        await ws.send(
            orjson.dumps(
                {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(pcm24k).decode(),
                },
            ).decode()
        )
        if self.realtime.meters_audio_seconds:
            self.state.tokens.add_input_audio(len(pcm24k), 24000)

    async def send_to_browser_from_openai(self) -> None:
        await self._cp_pump_provider()

    async def _cp_dispatch_provider_event(self, raw_message: str) -> None:
        event = orjson.loads(raw_message)
        self.tape.note_provider(self.clock.now(), self._cp_caller_turns, event)
        await self._handle_openai_message(event)

    async def _handle_openai_message(self, response: dict) -> None:
        kind = response.get("type", "")
        if self.realtime.meters_audio_seconds and kind in ("response.audio.delta", "response.output_audio.delta"):
            self.state.tokens.add_output_audio(len(base64.b64decode(response.get("delta", ""))), 24000)
        if not self._cp_response_event_is_current(response):
            return
        if kind == "response.created":
            await self._cp_on_response_created(response)
        if kind != "response.done":
            self.turn.mark_provider_event(kind)
        event_type = response.get("type")
        match event_type:
            case "error":
                err = response.get("error", response)
                if await self._recover_if_recoverable_error(err):
                    return
                logger.error(f"Web call {self.session_id} - provider error: {response}")
                await self.send_to_browser({"type": "error", "message": "Realtime provider error"})
                await self._end_the_session("provider_error", True)
            case "response.output_text.delta" if "delta" in response:
                self._cp_on_text_delta(response["delta"], self.tools.names)
            case "response.audio.delta" | "response.output_audio.delta" if "delta" in response:
                await self._cp_caller_turns_reply_started()
                if self._cp_ending:
                    return
                item = response.get("item_id")
                if self.turn.is_audio_dropped(item):
                    return
                gated = self._cp_gate_response_audio(item, response["delta"])
                if gated is not None:
                    for intent in gated:
                        if isinstance(intent, TruncateResponse):
                            await send_truncate(self.provider_ws, intent, self._cp_label)
                    return
                origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
                if origin is not None:
                    origin.audio_admitted = True
                if not await self.send_to_browser({"type": "audio", "audio": response["delta"], "item_id": item}):
                    return
                if self.state.finalized or (origin is not None and not self._cp_response_origin_is_current(origin)):
                    self._cp_record_delivered_interruption(origin, None)
                    return
                self._cp_note_audio_delivery(origin, base64.b64decode(response["delta"]), self._cp_audio_rate, item)
                self.turn.account_audio_out(item, response["delta"])
                self._cp_hold_through_playback()
                if not self._idle_nudge_in_flight:
                    self.clock.mark_activity()
                await self._cp_arm_greeting_vad()
            case "conversation.item.input_audio_transcription.completed":
                await self._cp_ingest_caller_transcript(response)
            case "response.done":
                await self._handle_response_done(response)
            case "input_audio_buffer.speech_started":
                await self._cp_provider_speech_started()
            case "input_audio_buffer.speech_stopped":
                await self._cp_provider_speech_stopped()
            case "session.updated":
                await self._cp_on_session_updated()
            case "session.created":
                pass

    async def _force_end(self, reason: str) -> None:
        await self._end_the_session(reason, False)

    async def _end_the_session(self, reason: str, drain: bool) -> None:
        if self.ending_task is None:
            if self.state.finalized:
                return
            self.state.ending = True
            logger.info(f"Web call {self.session_id} - ending session: {reason}")
            self.ending_task = asyncio.create_task(self._close_the_session(reason, drain))
        await asyncio.shield(self.ending_task)

    async def _close_the_session(self, reason: str, drain: bool) -> None:
        if drain:
            await self._drain_assistant_audio()
        await self._cp_flush_history()
        await self._send_call_ended(reason)

    async def _send_call_ended(self, reason: str) -> None:
        if self.state.call_ended_sent:
            return
        self.state.call_ended_sent = True
        with contextlib.suppress(Exception):
            await self.send_to_browser(self._call_ended_payload(reason))
        self.state.finalized = True

    @property
    def _cp_call_over(self) -> bool:
        return self.state.finalized

    async def _cp_end_for_silence(self, silence_timeout: int) -> None:
        await self._force_end("silence_timeout")

    async def _silence_monitor_loop(self) -> None:
        await self._cp_silence_monitor_loop()

    async def _max_duration_loop(self, max_duration: int) -> None:
        if max_duration <= 0:
            return
        try:
            await self._cp_wait_out_the_call_length_cap(max_duration)
            await self._cp_speak_max_length_farewell()
            await self._force_end("max_duration")
        except asyncio.CancelledError:
            pass

    async def _handle_response_done(self, response: dict) -> None:
        await self._cp_finish_response(response)

    async def _deliver_released_audio(self, released: list[Intent]) -> tuple[bool, int | None]:
        if self.state.finalized or self._cp_ending:
            return False, None
        return await self._cp_deliver_released_audio(released, None)

    async def _cp_send_response_audio(self, delta: str) -> bool:
        return await self.send_to_browser({"type": "audio", "audio": delta, "item_id": self.turn.last_assistant_item})

    def _cp_response_pcm(self, delta: str) -> bytes:
        return base64.b64decode(delta)

    @property
    def _cp_tools(self):
        return self.tools

    def _cp_injected_message(self, text: str) -> MessageInput:
        return MessageBuilder.assistant_message(text)

    async def _cp_commit_assistant_turn(self, text: str, citations: list | None, interrupted: bool) -> None:
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        await self._cp_record_response_history(
            replace(MessageBuilder.assistant_message(text, citations=citations), interrupted=interrupted), origin
        )

    async def _cp_commit_response_history(self, message: MessageInput, origin: ResponseOrigin | None) -> None:
        frame = self._reserve_response_history(message, origin)
        if frame is not None:
            await self.send_to_browser(frame)

    def _cp_reserve_audio_history(self, message: MessageInput, origin: ResponseOrigin) -> Coroutine[Any, Any, None]:
        frame = self._reserve_response_history(message, origin)
        return self._cp_publish_audio_history(frame)

    async def _cp_publish_audio_history(self, frame: dict | None) -> None:
        if frame is not None:
            await self.send_to_browser(frame)

    def _reserve_response_history(self, message: MessageInput, origin: ResponseOrigin | None) -> dict | None:
        messages = self.state.messages
        last_msg = messages[-1] if messages else None
        sequence = origin.history_sequence if origin is not None else None
        if sequence is not None:
            if (
                messages[sequence].content == message.content
                and messages[sequence].citations == message.citations
                and messages[sequence].interrupted == message.interrupted
            ):
                return
            action = TranscriptAction.REPLACE
        else:
            action = (
                transcript_action(last_msg, SpeakerEnum.ASSISTANT, message.content)
                if message.turn is TurnPlacementEnum.INFERRED
                else TranscriptAction.APPEND
            )
        if action is TranscriptAction.DROP:
            return
        replaces_open_turn = action is TranscriptAction.REPLACE
        if replaces_open_turn:
            sequence = len(messages) - 1 if sequence is None else sequence
            messages[sequence] = message
        else:
            sequence = len(messages)
            messages.append(message)
        if origin is not None:
            origin.history_sequence = sequence
            origin.history = message
        return {
            "type": "transcript",
            "speaker": "assistant",
            "text": message.content,
            "interrupted": message.interrupted,
            "sequence": sequence,
            "replaces_open_turn": replaces_open_turn,
        }

    async def _cp_record_response_usage(self, completion: ResponseCompletion) -> None:
        if completion.usage:
            self.state.tokens.update_from_openai(
                completion.usage,
                cached_inclusive=self.realtime.cached_tokens_inclusive,
            )

    async def _cp_commit_caller_turn(self, text: str, placement: TurnPlacementEnum) -> None:
        messages = self.state.messages
        message = MessageBuilder.caller_message(text, turn=placement)
        replaces_open_turn = placement is TurnPlacementEnum.OPEN_TURN and bool(messages)
        sequence = len(messages) - 1 if replaces_open_turn else len(messages)
        if replaces_open_turn:
            messages[sequence] = message
        else:
            messages.append(message)
        await self.send_to_browser(
            {
                "type": "transcript",
                "speaker": "user",
                "text": text,
                "sequence": sequence,
                "replaces_open_turn": replaces_open_turn,
            }
        )

    async def _cp_discard_queued_playback(self) -> None:
        await self.send_to_browser({"type": "stop_playback"})

    async def _handle_tool_call(self, item: dict, origin_is_current: Callable[[], bool]) -> None:
        dispatcher = self.dispatcher
        generation = dispatcher.generation
        ws = self.provider_ws

        def is_current() -> bool:
            return (
                dispatcher is self.dispatcher
                and generation == dispatcher.generation
                and ws is self.provider_ws
                and origin_is_current()
            )

        tool_name = item.get("name")
        call_id = item.get("call_id")
        args_raw = item.get("arguments")

        logger.info(f"Web call {self.session_id} - Tool call: {tool_name}")

        if isinstance(args_raw, str):
            try:
                args = orjson.loads(args_raw) if args_raw else {}
            except Exception:
                args = None
        else:
            args = args_raw or {}

        outcome = await self._cp_dispatch_off_band_tool(tool_name or "", args, generation, is_current)
        if outcome is not None:
            if not is_current():
                return
            if outcome.readback_missing:
                await self._cp_request_readback(tool_name or "", args, outcome.readback_missing)
            await self._cp_send_tool_response(call_id, tool_name, outcome, is_current)
            return

        if not is_current():
            return
        await self.send_to_browser(
            {
                "type": "tool_call",
                "name": tool_name,
                "message": f"Tool '{tool_name}' is not available",
            }
        )
        output = orjson.dumps(
            {
                "status": "not_available",
                "message": (
                    "Это тестовый звонок из личного кабинета, поэтому этот инструмент недоступен. "
                    "Скажи собеседнику, что сейчас не можешь это сделать."
                ),
            }
        ).decode()
        await self._cp_send_tool_response(call_id, tool_name, IntegrationOutcome.blocked(output), is_current)

    @property
    def _cp_label(self) -> str:
        return f"Web call {self.session_id}"

    @property
    def _cp_ending(self) -> bool:
        return self.state.ending or self.state.finalized

    @property
    def _cp_cost_call_id(self) -> None:
        return None

    async def _cp_swap(
        self,
        target_config: AssistantConfig,
        reason: str | None = None,
        confidence: float | None = None,
    ) -> None:
        await self._swap_active_assistant(target_config)
        await self.send_to_browser({"type": "handoff", "assistant": target_config.name})

    async def _cp_apply_end(self) -> None:
        logger.info(f"Web call {self.session_id} - *** CONTROL END ***")
        await self._end_browser_call("assistant_request")

    @property
    def _cp_vector_store_id(self) -> str | None:
        return self.dispatcher.vector_store_id

    async def _cp_drop_callback(self) -> bool:
        logger.info(f"Web call {self.session_id} - cancel_callback simulated")
        await self.send_to_browser(
            {
                "type": "test_mode",
                "message": "Перезвон отменён — в тестовом звонке он и не создавался.",
            }
        )
        return True

    async def _cp_create_callback(
        self,
        callback_dt: datetime,
        notes: str | None,
        target_number: str | None,
        rescheduling: bool,
    ) -> bool:
        logger.info(f"Web call {self.session_id} - schedule_callback simulated for {callback_dt:%Y-%m-%d %H:%M}")
        local_dt = callback_dt.astimezone(ZoneInfo(CONFIG.TIMEZONE))
        subject = f"Перезвон на {target_number}" if target_number else "Перезвон"
        when = f"{local_dt:%d.%m в %H:%M}"
        booked = f"{subject} перенесён на {when}" if rescheduling else f"{subject} {when}"
        await self.send_to_browser({"type": "test_mode", "message": f"{booked} — в тестовом звонке не создаётся."})
        return True

    async def _cp_send_audio_chunk(self, pcm: bytes, rate: int) -> bool:
        return await self.send_to_browser({"type": "audio", "audio": base64.b64encode(pcm).decode(), "injected": True})

    def _call_ended_payload(self, reason: str) -> dict:
        return {
            "type": "call_ended",
            "reason": reason,
            "compensations": self._cp_drain_compensations(),
            "tools": self.dispatcher.drain_tool_metrics(),
            "turn_tape": self.tape.to_list(),
            "stages": self.tape.stages(),
            **self.state.turn_summary(),
        }

    async def _end_browser_call(self, reason: str) -> None:
        await self._end_the_session(reason, True)

    async def _drain_assistant_audio(self) -> None:
        remaining_s = max(
            self.turn.remaining_playback_ms(BROWSER_BYTES_PER_MS) / 1000,
            self._cp_queued_audio_until() - self.clock.now(),
        )
        if remaining_s > 0:
            await self.clock.wait(min(remaining_s + TIMEOUTS.WEB_HANGUP_GRACE_BUFFER, TIMEOUTS.WEB_HANGUP_GRACE))

    async def _cp_supersede_playback(self) -> None:
        self._cp_stop_self_speech()
        item = self.turn.discard_active()
        if item is not None and self.provider_ws is not None:
            self.turn.heard_ms = self.turn.played_ms()
            cut = TruncateResponse(item, self.turn.heard_ms)
            await send_truncate(self.provider_ws, cut, self._cp_label)
        await self.send_to_browser({"type": "stop_playback"})

    def _cp_tool_generation(self) -> int:
        return self.dispatcher.generation

    def _cp_read_tool_defs(self) -> list[dict]:
        return self.dispatcher.read_tool_defs

    @property
    def _cp_tool_dispatcher(self):
        return self.dispatcher

    async def _cp_record_tool_message(self, message: MessageInput) -> None:
        sequence = len(self.state.messages)
        self.state.messages.append(message)
        if message.action_outcome is not None:
            await self.send_to_browser(
                {
                    "type": "tool_call",
                    "name": message.action_outcome.tool_name,
                    "message": message.content,
                    "sequence": sequence,
                    "action_outcome": message.action_outcome.model_dump(mode="json"),
                }
            )

    async def _cp_prewarm_tools(self, target_config: AssistantConfig) -> None:
        await self.dispatcher.prewarm(target_config)

    async def _cp_apply_escalate(self) -> None:
        logger.warning(f"Web call {self.session_id} - escalate applied on a leg that cannot transfer; ignored")

    async def _swap_active_assistant(self, target_config: AssistantConfig) -> None:
        self.assistant_config = target_config
        self.assistant_id = target_config.assistant_id
        self.system_message = prepend_handoff_preamble(target_config.system_prompt)
        self.realtime = get_realtime_provider(CONFIG.REALTIME_MODEL)
        self.dispatcher.retarget(
            ToolContext(
                assistant_config=target_config,
                assistant_id=target_config.assistant_id,
                session_id=self.session_id,
                caller_direction=None,
                test_mode=True,
            )
        )
        await self._cp_push_active_config()

    async def _cp_on_reopen_failure(self) -> None:
        await self._force_end("reconnect_failed")

    async def _cp_on_receive_fatal(self) -> None:
        await self._end_the_session("provider_closed", True)

    async def _record_session_cost(self) -> None:
        await CostService.record_cost(
            self.assistant_config.workspace_id,
            None,
            CostCategoryEnum.PLAYGROUND,
            CONFIG.REALTIME_MODEL,
            self.state.tokens.to_units(),
            {"session_type": "web_call_playground"},
        )

    async def send_to_browser(self, data: dict) -> bool:
        try:
            await self.websocket.send_json(data)
        except Exception:
            return False
        return True
