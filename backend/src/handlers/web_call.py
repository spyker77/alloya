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

from src.ai.agents.control_agent import ControlAction
from src.ai.models import ModelProviderEnum
from src.ai.prompt_assembler import prepend_handoff_preamble
from src.ai.tool_definitions import END_CALL, SCHEDULE_CALLBACK, TRANSFER_TO_HUMAN
from src.enums.assistant import FirstMessageModeEnum
from src.enums.billing import CostCategoryEnum
from src.handlers.call_helpers.constants import TIMEOUTS, build_vad_config
from src.handlers.call_helpers.control_plane import ControlPlaneMixin
from src.handlers.call_helpers.messages import (
    MessageBuilder,
    MessageInput,
    is_meaningful_transcript,
    supersedes_last_caller,
)
from src.handlers.call_helpers.provider import (
    build_ws_connection_params,
    connect_realtime_ws,
    get_provider,
    is_recoverable_provider_error,
    send_tool_response,
)
from src.handlers.call_helpers.response_output import dead_turn_recovery_command, process_response_output
from src.handlers.call_helpers.session import (
    BROWSER_AUDIO_FORMAT,
    build_openai_session_update,
    build_yandex_session_update,
)
from src.handlers.call_helpers.state import TokenUsage
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher, tool_names_from_realtime_tools
from src.handlers.call_helpers.turn_engine import ForwardAudio, TruncateResponse, TurnEngine, truncate_command
from src.schemas.call import AssistantConfig
from src.services.cost_tracking import CostService
from src.utils.time_utils import from_iso, utcnow

logger = logging.getLogger(__name__)


@dataclass
class WebCallState:
    session_id: str
    connected: bool = False
    start_time: datetime | None = None
    end_time: datetime | None = None
    messages: list[MessageInput] = field(default_factory=list)
    last_activity_monotonic: float = 0.0
    waiting_for_initial_greeting: bool = False
    finalized: bool = False
    tokens: TokenUsage = field(default_factory=TokenUsage)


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
        self.provider = get_provider(self.assistant_config.llm_model)
        self.vad_enable_task: asyncio.Task | None = None
        self.silence_monitor_task: asyncio.Task | None = None
        self.max_duration_task: asyncio.Task | None = None
        self.transfer_count = 0
        self._control_task: asyncio.Task | None = None
        self._last_control_caller_msg: str | None = None
        self._routed_this_utterance = False
        self._dead_turn_recovered = False  # one silent-turn re-prompt per caller turn
        self.turn = TurnEngine()
        self.tool_names: frozenset[str] = frozenset()  # names of the last-built tools (for leak recovery)
        self.dispatcher = ToolDispatcher(
            ctx=ToolContext(
                assistant_config=assistant_config,
                assistant_id=assistant_id,
                session_id=self.session_id,
            )
        )

    async def handle_session(self) -> None:
        logger.info(f"Starting web call session {self.session_id}")
        self.state.start_time = utcnow()

        try:
            ws_url, ws_headers = build_ws_connection_params(self.assistant_config.llm_model)
            async with await connect_realtime_ws(ws_url, ws_headers) as provider_ws:
                self.provider_ws = provider_ws
                self.state.connected = True

                await self.send_to_browser({"type": "session.started", "session_id": self.session_id})

                await self.initialize_session(provider_ws)

                self.silence_monitor_task = asyncio.create_task(self._silence_monitor_loop())
                self.max_duration_task = asyncio.create_task(self._max_duration_loop())

                tasks = {
                    asyncio.create_task(self.receive_from_browser(provider_ws)),
                    asyncio.create_task(self.send_to_browser_from_openai(provider_ws)),
                }
                if self.assistant_config.silence_timeout_seconds > 0:
                    tasks.add(self.silence_monitor_task)
                if self.assistant_config.max_duration_seconds > 0:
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
            self.state.connected = False
            self.provider_ws = None
            self._cancel_pending_control()
            for task in (self.silence_monitor_task, self.max_duration_task):
                if task is not None and not task.done():
                    task.cancel()

            await self._record_session_cost()

            logger.info(f"Web call session {self.session_id} ended")

    async def initialize_session(self, ws) -> None:
        config = self.assistant_config
        voice = config.voice

        will_send_greeting = (
            config.first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST and config.first_message
        )

        if self.provider == ModelProviderEnum.YANDEX:
            turn_detection_config = None if will_send_greeting else build_vad_config(config.vad_mode)
            session_update = await self._build_yandex_session_update(config, voice, turn_detection_config)
            await ws.send(orjson.dumps(session_update).decode())
        else:
            turn_detection_config = None if will_send_greeting else build_vad_config(config.vad_mode)
            session_update = await self._build_openai_session_update(config, voice, turn_detection_config)
            await ws.send(orjson.dumps(session_update).decode())

        logger.info(f"Web call {self.session_id} - Session initialized with voice={voice}")

        if will_send_greeting:
            await self._send_greeting(ws, config.first_message)

    async def _build_openai_session_update(self, config, voice: str, turn_detection) -> dict:
        tools = await self.dispatcher.build_tools("realtime", include_followup_tools=True)
        self.tool_names = tool_names_from_realtime_tools(tools)
        return build_openai_session_update(
            model=config.llm_model,
            voice=voice,
            system_message=self.system_message,
            tools=tools,
            turn_detection=turn_detection,
            audio_format=BROWSER_AUDIO_FORMAT,
        )

    async def _build_yandex_session_update(self, config, voice: str, turn_detection) -> dict:
        tools = await self.dispatcher.build_tools("realtime", include_followup_tools=True)
        self.tool_names = tool_names_from_realtime_tools(tools)
        return build_yandex_session_update(
            voice=voice,
            amplua=config.amplua,
            system_message=self.system_message,
            tools=tools,
            turn_detection=turn_detection,
        )

    async def _send_greeting(self, ws, message: str) -> None:
        logger.info(f"Web call {self.session_id} - Sending greeting: {message[:50]}...")

        await asyncio.sleep(TIMEOUTS.SESSION_INIT_WAIT)
        self.state.waiting_for_initial_greeting = True

        response_create = {
            "type": "response.create",
            "response": {"instructions": f"Say exactly the following and nothing else:\n\n{message}"},
        }
        await ws.send(orjson.dumps(response_create).decode())

    async def receive_from_browser(self, provider_ws) -> None:
        try:
            async for message in self.websocket.iter_text():
                if self.state.finalized:
                    break

                data = orjson.loads(message)
                event_type = data.get("type")

                if event_type == "audio":
                    if provider_ws.state.name == "OPEN":
                        audio_append = {"type": "input_audio_buffer.append", "audio": data["audio"]}
                        await provider_ws.send(orjson.dumps(audio_append).decode())
                        if self.provider == ModelProviderEnum.YANDEX:  # per-second billing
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

    async def send_to_browser_from_openai(self, provider_ws) -> None:
        try:
            async for raw_message in provider_ws:
                response = orjson.loads(raw_message)

                await self._handle_openai_message(response)

                if self.state.finalized:
                    break

        except Exception:
            logger.exception(f"Error in send_to_browser for web call {self.session_id}")

    async def _handle_openai_message(self, response: dict) -> None:
        event_type = response.get("type")
        match event_type:
            case "error":
                err = response.get("error", response)
                if is_recoverable_provider_error(err):
                    logger.warning(f"Web call {self.session_id} - recoverable provider error, continuing: {response}")
                    if "Empty text" in str(err.get("message") if isinstance(err, dict) else err):
                        await self._maybe_recover_dead_turn(
                            self.state.waiting_for_initial_greeting,
                            produced=False,
                            control_acted=False,
                        )
                    return
                logger.error(f"Web call {self.session_id} - provider error: {response}")
                await self.send_to_browser({"type": "error", "message": "Realtime provider error"})
                self.state.finalized = True
            case "response.output_text.delta" if "delta" in response:
                self.turn.on_text_delta(response["delta"], self.tool_names)
            case "response.audio.delta" | "response.output_audio.delta" if "delta" in response:
                if self.provider == ModelProviderEnum.YANDEX:  # per-second billing
                    self.state.tokens.add_output_audio(len(base64.b64decode(response["delta"])), 24000)
                for intent in self.turn.on_audio_delta(response.get("item_id"), response["delta"]):
                    if isinstance(intent, ForwardAudio):
                        # Mirror telephony: only audio the caller actually receives counts as activity —
                        # discarded barge-in tails / leak-suppressed audio must not reset the silence clock.
                        self.state.last_activity_monotonic = time.monotonic()
                        await self.send_to_browser({"type": "audio", "audio": intent.delta})
            case "conversation.item.input_audio_transcription.completed":
                transcript = response.get("transcript", "")
                if transcript and not is_meaningful_transcript(transcript):
                    logger.info(f"Web call {self.session_id} - Skipped junk transcript {transcript!r}")
                elif transcript:
                    self.state.last_activity_monotonic = time.monotonic()  # mid-monologue prefixes are activity
                    self._dead_turn_recovered = False  # fresh caller turn → allow one silent-turn re-prompt
                    msgs = self.state.messages
                    if msgs and supersedes_last_caller(msgs[-1], transcript):
                        msgs[-1] = MessageBuilder.caller_message(transcript)  # collapse the growing-prefix partial
                    else:
                        msgs.append(MessageBuilder.caller_message(transcript))
                    await self.send_to_browser({"type": "transcript", "speaker": "user", "text": transcript})
                    self._launch_control_decision(list(self.state.messages))
            case "response.done":
                await self._handle_response_done(response)
            case "input_audio_buffer.speech_started":
                self.state.last_activity_monotonic = time.monotonic()  # reset the silence timer (lifecycle)
                for intent in self.turn.on_speech_started():
                    if isinstance(intent, TruncateResponse) and self.provider_ws is not None:
                        await self.provider_ws.send(orjson.dumps(truncate_command(intent)).decode())
                await self.send_to_browser({"type": "user_speaking", "speaking": True})
            case "input_audio_buffer.speech_stopped":
                self.turn.on_speech_stopped()
                await self.send_to_browser({"type": "user_speaking", "speaking": False})
            case "session.created" | "session.updated":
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
        # Mirror of telephony's silence monitor: end the call after silence_timeout_seconds of no caller activity.
        silence_timeout = self.assistant_config.silence_timeout_seconds
        if silence_timeout <= 0:
            return
        self.state.last_activity_monotonic = time.monotonic()
        try:
            while not self.state.finalized:
                await asyncio.sleep(TIMEOUTS.SILENCE_CHECK_INTERVAL)
                if self.state.finalized:
                    break
                if self.turn.caller_speaking:
                    continue  # never cut a caller mid-speech; max_duration backstops a stale flag
                if time.monotonic() - self.state.last_activity_monotonic >= silence_timeout:
                    await self._force_end("silence_timeout")
                    break
        except asyncio.CancelledError:
            pass

    async def _max_duration_loop(self) -> None:
        # Mirror of telephony's max-call-length cap: hard limit on a single session.
        max_duration = self.assistant_config.max_duration_seconds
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
            self.state.tokens.update_from_openai(usage, cached_inclusive=self.provider != ModelProviderEnum.YANDEX)

        is_greeting = self.state.waiting_for_initial_greeting
        decision = await self._resolve_pending_control()

        output_items = response.get("response", {}).get("output", [])
        out = await process_response_output(
            output_items,
            self.tool_names,
            self._handle_tool_call,
            log_id=f"Web call {self.session_id}",
        )

        if out.text:
            self.state.messages.append(MessageBuilder.assistant_message(out.text))
            await self.send_to_browser({"type": "transcript", "speaker": "assistant", "text": out.text})

        self.turn.on_response_done()

        control_acted = decision is not None and decision.action != ControlAction.STAY
        if decision is not None and not self.state.finalized:
            await self._apply_control_decision(decision)

        # Enable VAD in background after greeting to avoid blocking the event loop.
        if self.state.waiting_for_initial_greeting:
            self.state.waiting_for_initial_greeting = False
            self.vad_enable_task = asyncio.create_task(self._delayed_enable_turn_detection())

        # A narrated (unexecuted) file_search leaves the caller with only a filler → re-prompt for a real answer.
        produced = (bool(out.text) or out.dispatched_tool) and not out.narrated_search
        await self._maybe_recover_dead_turn(is_greeting, produced=produced, control_acted=control_acted)

    async def _maybe_recover_dead_turn(self, is_greeting: bool, produced: bool, control_acted: bool) -> None:
        if (
            is_greeting
            or produced
            or control_acted
            or self._dead_turn_recovered
            or self.state.finalized
            or self.turn.caller_speaking
            or self.provider_ws is None
        ):
            return
        self._dead_turn_recovered = True
        logger.warning(f"Web call {self.session_id} - dead turn (no spoken answer), re-prompting for a direct reply")
        await self.provider_ws.send(orjson.dumps(dead_turn_recovery_command()).decode())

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
                await self.send_to_browser({"type": "call_ended", "reason": "assistant_request"})
                self.state.finalized = True
                await self._send_tool_response(call_id, tool_name, '{"status": "call_ended"}')

            case SCHEDULE_CALLBACK.name:
                output = self._dryrun_schedule_callback(args.get("datetime"))
                await self.send_to_browser(
                    {
                        "type": "tool_call",
                        "name": tool_name,
                        "message": "schedule_callback (playground dry-run)",
                        "arguments": args_raw if isinstance(args_raw, str) else orjson.dumps(args).decode(),
                    }
                )
                await self._send_tool_response(call_id, tool_name, output)

            case _:
                # Integration Hub tools first — workspace-scoped providers.
                integration_output = await self.dispatcher.execute_integration_tool(tool_name or "", args)
                if integration_output is not None:
                    await self.send_to_browser(
                        {"type": "tool_call", "name": tool_name, "message": f"Integration: {tool_name}"}
                    )
                    await self._send_tool_response(call_id, tool_name, integration_output)
                    return

                result = await self.dispatcher.execute_custom_tool(tool_name or "", call_id or "", args)
                if result is not None:
                    await self.send_to_browser(
                        {"type": "tool_call", "name": tool_name, "message": f"Executing tool: {tool_name}"}
                    )
                    await self._send_tool_response(call_id, tool_name, result.output)
                else:
                    await self.send_to_browser(
                        {"type": "tool_call", "name": tool_name, "message": f"Tool '{tool_name}' is not available"}
                    )
                    output = orjson.dumps(
                        {
                            "status": "not_available",
                            "message": f"Tool '{tool_name}' is not available in web call testing.",
                        }
                    ).decode()
                    await self._send_tool_response(call_id, tool_name, output)

    def _dryrun_schedule_callback(self, dt_str: str | None) -> str:
        # Mirrors tools.py _handle_schedule_callback's validation + success message, minus the DB write.
        if not dt_str:
            return "Не указаны дата и время обратного звонка."
        try:
            dt = from_iso(dt_str)
        except ValueError:
            return f"Неверный формат даты и времени: {dt_str}. Используйте формат ISO 8601."
        if dt <= utcnow():
            return "Время обратного звонка должно быть в будущем."
        return f"Обратный звонок успешно запланирован на {dt.strftime('%Y-%m-%d %H:%M')}."

    async def _send_tool_response(self, call_id: str | None, tool_name: str, output: str) -> None:
        await send_tool_response(
            ws=self.provider_ws,
            tool_call_id=call_id or "",
            tool_name=tool_name,
            output=output,
            call_id=self.session_id,
        )

    @property
    def _cp_label(self) -> str:
        return f"Web call {self.session_id}"

    @property
    def _cp_caller_speaking(self) -> bool:
        return self.turn.caller_speaking

    @property
    def _cp_cost_call_id(self) -> None:
        return None  # playground sessions aren't tied to a call record

    async def _cp_swap(self, target_config: AssistantConfig) -> None:
        await self._swap_active_assistant(target_config)
        await self.send_to_browser({"type": "handoff", "assistant": target_config.name})

    async def _apply_end(self) -> None:
        logger.info(f"Web call {self.session_id} - *** CONTROL END ***")
        await self._drain_assistant_audio()  # let the spoken goodbye finish before tearing down the client
        await self.send_to_browser({"type": "call_ended", "reason": "assistant_request"})
        self.state.finalized = True

    async def _drain_assistant_audio(self) -> None:
        remaining_s = self.turn.remaining_playback_ms() / 1000
        if remaining_s <= 0:
            return  # provider streamed at ~playback speed; the client has already finished
        await asyncio.sleep(min(remaining_s + TIMEOUTS.WEB_PLAYBACK_DRAIN_BUFFER, TIMEOUTS.WEB_PLAYBACK_DRAIN_MAX))

    async def _apply_escalate(self) -> None:
        logger.info(f"Web call {self.session_id} - *** CONTROL ESCALATE ***")
        await self.send_to_browser({"type": "tool_call", "name": TRANSFER_TO_HUMAN.name, "message": "escalation"})

    async def _swap_active_assistant(self, target_config: AssistantConfig) -> None:
        # Re-point per-assistant surfaces and push a fresh session.update on the same WebSocket.
        self.assistant_config = target_config
        self.assistant_id = target_config.assistant_id
        self.system_message = prepend_handoff_preamble(target_config.system_prompt)
        self.provider = get_provider(target_config.llm_model)
        self.dispatcher = ToolDispatcher(
            ctx=ToolContext(
                assistant_config=target_config,
                assistant_id=target_config.assistant_id,
                session_id=self.session_id,
            )
        )
        if self.provider_ws:
            await self._enable_turn_detection()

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
            voice = config.voice
            if self.provider == ModelProviderEnum.YANDEX:
                session_update = await self._build_yandex_session_update(
                    config, voice, build_vad_config(config.vad_mode)
                )
            else:
                session_update = await self._build_openai_session_update(
                    config, voice, build_vad_config(config.vad_mode)
                )
            await self.provider_ws.send(orjson.dumps(session_update).decode())
            logger.info(f"Web call {self.session_id} - Enabled turn detection")

    async def _record_session_cost(self) -> None:
        await CostService.record_cost(
            self.assistant_config.workspace_id,
            None,  # no call record for playground sessions
            CostCategoryEnum.PLAYGROUND,
            self.assistant_config.llm_model,
            self.state.tokens.to_units(),
            {"session_type": "web_call_playground"},
        )

    async def send_to_browser(self, data: dict) -> None:
        with contextlib.suppress(Exception):
            await self.websocket.send_json(data)
