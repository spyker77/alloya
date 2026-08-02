import asyncio
import base64
import contextlib
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import orjson
from fastapi import WebSocket
from fastapi.websockets import WebSocketDisconnect

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.ai.prompt_assembler import build_opening_directive, prepend_handoff_preamble
from src.ai.tool_definitions import END_CALL
from src.enums.assistant import FirstMessageModeEnum
from src.enums.billing import CostCategoryEnum
from src.handlers.call_helpers.audio_clock import AudioClock
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS, build_vad_config
from src.handlers.call_helpers.control_plane import ControlPlaneMixin
from src.handlers.call_helpers.latency import CallLatencyObserver
from src.handlers.call_helpers.messages import (
    MessageBuilder,
    MessageInput,
    duplicates_last_caller,
    is_meaningful_transcript,
    supersedes_last_caller,
)
from src.handlers.call_helpers.provider import connect_realtime_ws, send_tool_response, trigger_response
from src.handlers.call_helpers.realtime_provider import get_realtime_provider
from src.handlers.call_helpers.response_output import process_response_output
from src.handlers.call_helpers.session import BROWSER_AUDIO_FORMAT
from src.handlers.call_helpers.state import TokenUsage, TurnLatencyTracker
from src.handlers.call_helpers.tool_classification import NO_TOOLS, ToolClassification, classify_tools
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.handlers.call_helpers.tool_runner import ToolCallRunner
from src.handlers.call_helpers.turn_engine import (
    ForwardAudio,
    TruncateResponse,
    TurnEngine,
    truncate_command,
)
from src.schemas.call import AssistantConfig
from src.services.cost_tracking import CostService
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


@dataclass
class WebCallState:
    session_id: str
    start_time: datetime | None = None
    end_time: datetime | None = None
    messages: list[MessageInput] = field(default_factory=list)
    waiting_for_initial_greeting: bool = False
    ending: bool = False
    finalized: bool = False
    tokens: TokenUsage = field(default_factory=TokenUsage)
    last_response_heard: bool = False


class WebCallHandler(ControlPlaneMixin):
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
        self.realtime = get_realtime_provider(DEFAULT_REALTIME_MODEL)
        self.vad_enable_task: asyncio.Task | None = None
        self.silence_monitor_task: asyncio.Task | None = None
        self.max_duration_task: asyncio.Task | None = None
        self.turn = TurnEngine()
        self.clock = ConversationClock()
        self.audio_clock = AudioClock()
        self.turn_latency = TurnLatencyTracker()
        self._latency_observer = CallLatencyObserver(self.turn_latency, self.audio_clock, call_id=self.session_id)
        self.tools: ToolClassification = NO_TOOLS
        self.tool_runner = ToolCallRunner(
            self._handle_tool_call,
            f"Web call {self.session_id}",
            self._cp_tool_generation,
        )
        self.dispatcher = ToolDispatcher(
            ctx=ToolContext(
                assistant_config=assistant_config,
                assistant_id=assistant_id,
                session_id=self.session_id,
                test_mode=True,
            ),
            transcript=self.state.messages,
        )

    async def handle_session(self) -> None:
        logger.info(f"Starting web call session {self.session_id}")
        self.state.start_time = utcnow()

        try:
            ws_url, ws_headers = self.realtime.connection_params(DEFAULT_REALTIME_MODEL)
            self.provider_ws = await connect_realtime_ws(ws_url, ws_headers)

            await self.send_to_browser({"type": "session.started", "session_id": self.session_id})
            await self.initialize_session(self.provider_ws)

            self.silence_monitor_task = asyncio.create_task(self._silence_monitor_loop())
            self.max_duration_task = asyncio.create_task(self._max_duration_loop(LIMITS.MAX_CALL_LENGTH))

            tasks = {
                asyncio.create_task(self.receive_from_browser()),
                asyncio.create_task(self.send_to_browser_from_openai()),
            }
            tasks.add(self.silence_monitor_task)
            tasks.add(self.max_duration_task)
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            for task in done:
                task.result()  # surface any exception to the handler below

        except WebSocketDisconnect:
            logger.info(f"Browser disconnected from web call {self.session_id}")
        except Exception as e:
            logger.exception(f"Error in web call {self.session_id}")
            await self.send_to_browser({"type": "error", "message": str(e)})
        finally:
            self.state.end_time = utcnow()
            ws = self.provider_ws
            self.provider_ws = None
            if ws is not None:
                with contextlib.suppress(Exception):
                    await ws.close()
            self._cancel_pending_control()
            self._cancel_control_tail()
            self._cancel_post_swap_fallback()
            await self.tool_runner.drain()
            for task in (self.silence_monitor_task, self.max_duration_task):
                if task is not None and not task.done():
                    task.cancel()

            await self._record_session_cost()

            logger.info(f"Web call session {self.session_id} ended")

    async def initialize_session(self, ws) -> None:
        config = self.assistant_config
        voice = config.voice

        greeting = (
            config.first_message
            if config.first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST and config.first_message
            else None
        )

        turn_detection_config = None if greeting else build_vad_config()
        opening_prompt = self.system_message
        if greeting:
            opening_prompt = f"{opening_prompt}\n\n{build_opening_directive(greeting)}"
        session_update = await self._build_session_update(config, turn_detection_config, opening_prompt)
        await ws.send(orjson.dumps(session_update).decode())
        await self._cp_inject_call_facts(ws)  # no-op on the browser leg (no ANI); kept symmetric with telephony

        logger.info(f"Web call {self.session_id} - Session initialized with voice={voice}")

        if greeting:
            await self._trigger_first_response(ws)

    async def _build_session_update(self, config, turn_detection, system_message: str) -> dict:
        tools = await self.dispatcher.build_tools("realtime")
        self.tools = classify_tools(tools)
        return self.realtime.build_session_update(
            config=config,
            system_message=system_message,
            tools=tools,
            turn_detection=turn_detection,
            audio_format=BROWSER_AUDIO_FORMAT,
        )

    async def _trigger_first_response(self, ws) -> None:
        logger.info(f"Web call {self.session_id} - Triggering opening line")

        await asyncio.sleep(TIMEOUTS.SESSION_INIT_WAIT)
        self.state.waiting_for_initial_greeting = True
        await ws.send(orjson.dumps(trigger_response()).decode())

    async def receive_from_browser(self) -> None:
        try:
            async for message in self.websocket.iter_text():
                if self.state.finalized:
                    break

                data = orjson.loads(message)
                event_type = data.get("type")

                if event_type == "audio":
                    ws = self.provider_ws  # re-read each frame; None/closing during a reconnect drops that audio
                    if ws is not None and ws.state.name == "OPEN":
                        self.audio_clock.on_append(time.monotonic())
                        audio_append = {"type": "input_audio_buffer.append", "audio": data["audio"]}
                        await ws.send(orjson.dumps(audio_append).decode())
                        if self.realtime.meters_audio_seconds:  # per-second billing
                            self.state.tokens.add_input_audio(len(base64.b64decode(data["audio"])), 24000)

                elif event_type == "end":
                    logger.info(f"Web call {self.session_id} - Browser requested end")
                    break

        except WebSocketDisconnect:
            logger.info(f"Browser disconnected from web call {self.session_id}")
        except RuntimeError:
            # Starlette raises this when the browser closes during iter_text().
            logger.info(f"Browser connection closed for web call {self.session_id}")
        except Exception:
            logger.exception(f"Error receiving from browser in web call {self.session_id}")
        finally:
            self.state.finalized = True

    async def send_to_browser_from_openai(self) -> None:
        await self._cp_pump_provider()

    async def _cp_dispatch_provider_event(self, raw_message: str) -> None:
        await self._handle_openai_message(orjson.loads(raw_message))

    async def _handle_openai_message(self, response: dict) -> None:
        event_type = response.get("type")
        await self._latency_observer.on_openai_event(event_type or "", response, time.monotonic())
        match event_type:
            case "error":
                err = response.get("error", response)
                if await self._recover_if_recoverable_error(err):
                    return
                logger.error(f"Web call {self.session_id} - provider error: {response}")
                await self.send_to_browser({"type": "error", "message": "Realtime provider error"})
                self.state.finalized = True
            case "response.output_text.delta" if "delta" in response:
                self.turn.on_text_delta(response["delta"], self.tools.names)
            case "response.audio.delta" | "response.output_audio.delta" if "delta" in response:
                if self._cp_ending:
                    return
                if self.realtime.meters_audio_seconds:  # per-second billing
                    self.state.tokens.add_output_audio(len(base64.b64decode(response["delta"])), 24000)
                for intent in self.turn.on_audio_delta(response.get("item_id"), response["delta"]):
                    if isinstance(intent, ForwardAudio):
                        self.clock.hold_audible_until(self.turn.playback_end_monotonic())
                        if not self._idle_nudge_in_flight:
                            self.clock.mark_activity()
                        await self.send_to_browser({"type": "audio", "audio": intent.delta})
            case "conversation.item.input_audio_transcription.completed":
                transcript = response.get("transcript", "")
                if self._cp_is_self_echo(transcript):
                    return  # our own injected line echoing back through the mic — matched by CONTENT, not a timer
                if transcript and not is_meaningful_transcript(transcript):
                    logger.info(f"Web call {self.session_id} - Skipped junk transcript {transcript!r}")
                elif transcript:
                    msgs = self.state.messages
                    if msgs and duplicates_last_caller(msgs[-1], transcript):
                        return  # Yandex re-emitted the finished utterance verbatim — already recorded + sent
                    self._cp_on_caller_turn()  # mid-monologue prefix = activity; re-arm ladder + dead-turn re-prompt
                    if supersedes_last_caller(msgs[-1] if msgs else None, transcript):
                        msgs[-1] = MessageBuilder.caller_message(transcript)  # collapse the growing-prefix partial
                    else:
                        msgs.append(MessageBuilder.caller_message(transcript))
                    await self.send_to_browser({"type": "transcript", "speaker": "user", "text": transcript})
                    self._launch_control_decision(list(self.state.messages))
            case "response.done":
                await self._handle_response_done(response)
            case "input_audio_buffer.speech_started":
                if self._idle_nudge_in_flight:
                    return  # our own injected nudge/goodbye echoing back — half-duplex during self-speech
                self._cp_on_caller_speech()  # caller re-engaged → re-arm the idle ladder + activity clock
                for intent in self.turn.on_speech_started():
                    if isinstance(intent, TruncateResponse) and self.provider_ws is not None:
                        await self.provider_ws.send(orjson.dumps(truncate_command(intent)).decode())
                await self.send_to_browser({"type": "user_speaking", "speaking": True})
            case "input_audio_buffer.speech_stopped":
                if self._idle_nudge_in_flight:
                    return  # echo of our own injected nudge/goodbye — must not flip the speaking latch (telephony parity)
                self.turn.on_speech_stopped()
                await self.send_to_browser({"type": "user_speaking", "speaking": False})
            case "session.updated":
                await self._cp_fire_pending_post_swap_reply()  # swap applied → drive the specialist's first reply
            case "session.created":
                pass

    async def _force_end(self, reason: str) -> None:
        # Idle/max-duration end: tell the browser to close (it disconnects on call_ended) and stop processing.
        if self.state.finalized:
            return
        self.state.finalized = True
        logger.info(f"Web call {self.session_id} - ending session: {reason}")
        with contextlib.suppress(Exception):
            await self.send_to_browser({"type": "call_ended", "reason": reason})

    async def _silence_monitor_loop(self) -> None:
        # Mirror of telephony's silence monitor: end the call after LIMITS.SILENCE_TIMEOUT of no caller activity.
        silence_timeout = LIMITS.SILENCE_TIMEOUT
        self._cp_mark_activity()
        try:
            while not self.state.finalized:
                await asyncio.sleep(TIMEOUTS.SILENCE_CHECK_INTERVAL)
                if self.state.finalized:
                    break
                if self.turn.caller_speaking:
                    continue  # never cut a caller mid-speech; max_duration backstops a stale flag
                elapsed_silence = self._cp_elapsed_silence()
                if elapsed_silence >= silence_timeout:
                    await self._cp_speak_farewell()
                    await self._force_end("silence_timeout")
                    break
                await self._maybe_idle_reengage(elapsed_silence, silence_timeout)
        except asyncio.CancelledError:
            pass

    async def _max_duration_loop(self, max_duration: int) -> None:
        # Mirror of telephony's runaway backstop: one flat cap for the whole session, teams included.
        if max_duration <= 0:
            return
        try:
            await asyncio.sleep(max_duration)
            await self._force_end("max_duration")
        except asyncio.CancelledError:
            pass

    async def _handle_response_done(self, response: dict) -> None:
        usage = response.get("response", {}).get("usage", {})
        if usage:
            self.state.tokens.update_from_openai(usage, cached_inclusive=self.realtime.cached_tokens_inclusive)

        is_greeting = self.state.waiting_for_initial_greeting

        output_items = response.get("response", {}).get("output", [])
        generation = self._cp_tool_generation()  # the tool set this turn was authored against
        out = await process_response_output(
            output_items,
            self.tools,
            lambda call: self._dispatch_and_mark_terminal(call, generation),
            log_id=f"Web call {self.session_id}",
        )

        # Resolve the KB-recovery query BEFORE we append the model's turn below (so the caller's question is "pending").
        kb_query = self._cp_kb_recovery_query(out.narrated_search)
        heard = self.turn.audio_forwarded
        committable = out.committable_text(heard, self.turn.was_interrupted())
        if committable:
            self.state.messages.append(MessageBuilder.assistant_message(committable))
            await self.send_to_browser({"type": "transcript", "speaker": "assistant", "text": committable})

        self.state.last_response_heard = heard
        self.turn.on_response_done()

        # Enable VAD in background after greeting to avoid blocking the event loop. Runs before the control tail;
        # greeting and dead-turn recovery are mutually exclusive (greeting-only vs non-greeting), so order is moot.
        if self.state.waiting_for_initial_greeting:
            self.state.waiting_for_initial_greeting = False
            self.vad_enable_task = asyncio.create_task(self._delayed_enable_turn_detection())

        self._cp_spawn_control_tail(is_greeting, out.produced_real_turn(heard), kb_query)

    def _dispatch_and_mark_terminal(self, call: dict, generation: int):
        if (call.get("name") or "") == END_CALL.name:
            self.state.ending = True
        return self.tool_runner.spawn(call, generation)

    async def _handle_tool_call(self, item: dict) -> None:
        # Realtime API hangs without function_call_output + response.create.
        tool_name = item.get("name")
        call_id = item.get("call_id")
        args_raw = item.get("arguments")

        logger.info(f"Web call {self.session_id} - Tool call: {tool_name}")

        if isinstance(args_raw, str):
            try:
                args = orjson.loads(args_raw) if args_raw else {}
            except Exception:
                args = {}
        else:
            args = args_raw or {}

        match tool_name:
            case END_CALL.name:
                await self._end_browser_call("assistant_request")
                await self._send_tool_response(call_id, tool_name, '{"status": "call_ended"}', False)

            case _:
                # Integration Hub tools first — workspace-scoped providers.
                integration_output = await self.dispatcher.execute_integration_tool(tool_name or "", args)
                if integration_output is not None:
                    await self.send_to_browser(
                        {"type": "tool_call", "name": tool_name, "message": f"Integration: {tool_name}"}
                    )
                    await self._send_tool_response(
                        call_id,
                        tool_name,
                        integration_output.text,
                        integration_output.action_blocked,
                    )
                    return

                mcp_output = await self.dispatcher.execute_mcp_tool(tool_name or "", args)
                if mcp_output is not None:
                    await self.send_to_browser({"type": "tool_call", "name": tool_name, "message": f"MCP: {tool_name}"})
                    await self._send_tool_response(call_id, tool_name, mcp_output.text, mcp_output.action_blocked)
                    return

                await self.send_to_browser(
                    {"type": "tool_call", "name": tool_name, "message": f"Tool '{tool_name}' is not available"}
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
                await self._send_tool_response(call_id, tool_name, output, True)

    async def _send_tool_response(self, call_id: str | None, tool_name: str, output: str, action_blocked: bool) -> None:
        await send_tool_response(
            ws=self.provider_ws,
            tool_call_id=call_id or "",
            tool_name=tool_name,
            output=output,
            call_id=self.session_id,
            action_blocked=action_blocked,
        )

    @property
    def _cp_label(self) -> str:
        return f"Web call {self.session_id}"

    @property
    def _cp_caller_speaking(self) -> bool:
        return self.turn.caller_speaking

    @property
    def _cp_ending(self) -> bool:
        return self.state.ending or self.state.finalized

    @property
    def _cp_cost_call_id(self) -> None:
        return None  # playground sessions aren't tied to a call record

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

    _cp_audio_rate = 24000  # browser leg is 24 kHz PCM16
    _cp_chunk_seconds = TIMEOUTS.INJECTED_CHUNK_SECONDS
    _cp_playback_lead_seconds = TIMEOUTS.INJECTED_PLAYBACK_LEAD

    @property
    def _cp_vector_store_id(self) -> str | None:
        return self.dispatcher.vector_store_id

    async def _cp_create_callback(self, callback_dt: datetime, notes: str | None) -> bool:
        logger.info(f"Web call {self.session_id} - schedule_callback simulated for {callback_dt:%Y-%m-%d %H:%M}")
        await self.send_to_browser(
            {"type": "test_mode", "message": f"Перезвон на {callback_dt:%d.%m %H:%M} — в тестовом звонке не создаётся."}
        )
        return True

    async def _cp_persist_assistant_line(self, text: str) -> None:
        self.state.messages.append(MessageBuilder.assistant_message(text))
        await self.send_to_browser({"type": "transcript", "speaker": "assistant", "text": text})

    async def _cp_send_audio_chunk(self, pcm: bytes, rate: int) -> None:
        await self.send_to_browser({"type": "audio", "audio": base64.b64encode(pcm).decode(), "injected": True})

    async def _end_browser_call(self, reason: str) -> None:
        self.state.ending = True
        await self._drain_assistant_audio()
        await self.send_to_browser({"type": "call_ended", "reason": reason})
        self.state.finalized = True

    async def _drain_assistant_audio(self) -> None:
        remaining_s = self.turn.remaining_playback_ms() / 1000
        if remaining_s <= 0:
            return  # provider streamed at ~playback speed; the client has already finished
        await asyncio.sleep(min(remaining_s + TIMEOUTS.WEB_PLAYBACK_DRAIN_BUFFER, TIMEOUTS.WEB_PLAYBACK_DRAIN_MAX))

    async def _cp_drain_playback(self) -> None:
        await self._drain_assistant_audio()

    def _cp_tool_generation(self) -> int:
        return self.dispatcher.generation

    async def _cp_prewarm_tools(self, target_config: AssistantConfig) -> None:
        await self.dispatcher.prewarm(target_config)

    async def _cp_apply_escalate(self) -> None:
        logger.warning(f"Web call {self.session_id} - escalate applied on a leg that cannot transfer; ignored")

    async def _swap_active_assistant(self, target_config: AssistantConfig) -> None:
        # Re-point per-assistant surfaces and push a fresh session.update on the same WebSocket.
        self.assistant_config = target_config
        self.assistant_id = target_config.assistant_id
        self.system_message = prepend_handoff_preamble(target_config.system_prompt)
        self.realtime = get_realtime_provider(DEFAULT_REALTIME_MODEL)
        # Retargeted, not rebuilt: the write ledger inside bounds the CALL, so it must outlive the swap.
        self.dispatcher.retarget(
            ToolContext(
                assistant_config=target_config,
                assistant_id=target_config.assistant_id,
                session_id=self.session_id,
                test_mode=True,
            )
        )
        if self.provider_ws:
            await self._enable_turn_detection()

    @property
    def _cp_can_reconnect(self) -> bool:
        return True

    async def _cp_send_reconnect_config(self, ws, system_message: str) -> None:
        vad = build_vad_config()
        session_update = await self._build_session_update(self.assistant_config, vad, system_message)
        await ws.send(orjson.dumps(session_update).decode())

    async def _cp_on_reopen_failure(self) -> None:
        await self._force_end("reconnect_failed")  # emit call_ended — don't leave the browser on a silent close

    async def _delayed_enable_turn_detection(self) -> None:
        try:
            await asyncio.sleep(TIMEOUTS.VAD_ENABLE_GRACE)
            if self.provider_ws and not self.state.finalized:
                await self._enable_turn_detection()
        except Exception as e:
            logger.warning(f"Failed to enable turn detection for session {self.session_id}: {e}")

    async def _enable_turn_detection(self) -> None:
        if self.provider_ws:
            config = self.assistant_config
            session_update = await self._build_session_update(
                config,
                build_vad_config(),
                self.system_message,
            )
            await self.provider_ws.send(orjson.dumps(session_update).decode())
            logger.info(f"Web call {self.session_id} - Enabled turn detection")

    async def _record_session_cost(self) -> None:
        await CostService.record_cost(
            self.assistant_config.workspace_id,
            None,  # no call record for playground sessions
            CostCategoryEnum.PLAYGROUND,
            DEFAULT_REALTIME_MODEL,
            self.state.tokens.to_units(),
            {"session_type": "web_call_playground"},
        )

    async def send_to_browser(self, data: dict) -> None:
        with contextlib.suppress(Exception):
            await self.websocket.send_json(data)
