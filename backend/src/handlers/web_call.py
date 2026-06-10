import asyncio
import base64
import contextlib
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import orjson
import websockets
from fastapi import WebSocket
from fastapi.websockets import WebSocketDisconnect

from src.ai.models import ModelProviderEnum
from src.ai.prompt_assembler import TRANSFER_LIMIT_MESSAGE, prepend_handoff_preamble
from src.ai.tool_call_parsing import RealtimeLeakGuard, extract_realtime_tool_leak
from src.ai.tool_definitions import END_CALL, TRANSFER_TO_ASSISTANT_NAME
from src.enums.assistant import FirstMessageModeEnum
from src.enums.billing import CostCategoryEnum
from src.handlers.call_helpers.constants import MAX_TRANSFERS_PER_CALL, REALTIME_WS, TIMEOUTS, build_vad_config
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput
from src.handlers.call_helpers.provider import build_ws_connection_params, get_provider, send_tool_response
from src.handlers.call_helpers.session import (
    BROWSER_AUDIO_FORMAT,
    build_openai_session_update,
    build_yandex_session_update,
)
from src.handlers.call_helpers.state import TokenUsage
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher, tool_names_from_realtime_tools
from src.infrastructure.db import db_context
from src.schemas.call import AssistantConfig
from src.services.call import CallService
from src.services.cost_tracking import CostService
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


@dataclass
class WebCallState:
    session_id: str
    connected: bool = False
    start_time: datetime | None = None
    end_time: datetime | None = None
    messages: list[MessageInput] = field(default_factory=list)
    last_assistant_item: str | None = None
    waiting_for_initial_greeting: bool = False
    finalized: bool = False
    tokens: TokenUsage = field(default_factory=TokenUsage)
    leak_guard: RealtimeLeakGuard = field(default_factory=RealtimeLeakGuard)  # gate audio on leaked tool-call text


class WebCallHandler:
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
        self.transfer_count = 0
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
            async with websockets.connect(
                ws_url,
                additional_headers=ws_headers,
                open_timeout=REALTIME_WS.OPEN_TIMEOUT,
                ping_interval=REALTIME_WS.PING_INTERVAL,
                ping_timeout=REALTIME_WS.PING_TIMEOUT,
                close_timeout=REALTIME_WS.CLOSE_TIMEOUT,
            ) as provider_ws:
                self.provider_ws = provider_ws
                self.state.connected = True

                await self.send_to_browser({"type": "session.started", "session_id": self.session_id})

                await self.initialize_session(provider_ws)

                # First task to finish ends the call; cancel the other so finally records cost.
                tasks = {
                    asyncio.create_task(self.receive_from_browser(provider_ws)),
                    asyncio.create_task(self.send_to_browser_from_openai(provider_ws)),
                }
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
        tools = await self.dispatcher.build_tools("realtime", include_twilio_tools=True)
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
        tools = await self.dispatcher.build_tools("realtime", include_twilio_tools=True)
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
                logger.error(f"Web call {self.session_id} - provider error: {response}")
                await self.send_to_browser({"type": "error", "message": "Realtime provider error"})
                self.state.finalized = True
            case "response.output_text.delta" if "delta" in response:
                self.state.leak_guard.feed_text_delta(response["delta"], self.tool_names)
            case "response.audio.delta" | "response.output_audio.delta" if "delta" in response:
                if self.provider == ModelProviderEnum.YANDEX:  # per-second billing
                    self.state.tokens.add_output_audio(len(base64.b64decode(response["delta"])), 24000)
                if self.state.leak_guard.suppress_audio:
                    return  # leaked tool-call JSON — never play it to the user
                await self.send_to_browser({"type": "audio", "audio": response["delta"]})
            case "conversation.item.input_audio_transcription.completed":
                transcript = response.get("transcript", "")
                if transcript:
                    self.state.messages.append(MessageBuilder.caller_message(transcript))
                    await self.send_to_browser({"type": "transcript", "speaker": "user", "text": transcript})
            case "response.done":
                await self._handle_response_done(response)
            case "input_audio_buffer.speech_started":
                await self.send_to_browser({"type": "user_speaking", "speaking": True})
            case "input_audio_buffer.speech_stopped":
                await self.send_to_browser({"type": "user_speaking", "speaking": False})
            case "session.created" | "session.updated":
                pass

    async def _handle_response_done(self, response: dict) -> None:
        usage = response.get("response", {}).get("usage", {})
        if usage:
            self.state.tokens.update_from_openai(usage, cached_inclusive=self.provider != ModelProviderEnum.YANDEX)

        output_items = response.get("response", {}).get("output", [])
        transcripts = []
        had_structured_call = False

        for item in output_items:
            if item.get("type") in ("function_call", "tool_call"):
                had_structured_call = True
                await self._handle_tool_call(item)

            for content in item.get("content", []):
                if content.get("type") == "output_audio" and "transcript" in content:
                    transcripts.append(content["transcript"])
                elif content.get("type") == "output_text" and "text" in content:
                    transcripts.append(content["text"])

        full_text = " ".join(t.strip() for t in transcripts if t and t.strip())

        if not had_structured_call:
            # Recover a tool call the model leaked as text (its audio was already gated).
            visible, leaked = extract_realtime_tool_leak(full_text, self.tool_names)
            if leaked is not None:
                full_text = visible
                logger.info(f"Web call {self.session_id} - Recovered leaked tool call: {leaked.name}")
                await self._handle_tool_call(
                    {"name": leaked.name, "arguments": leaked.arguments, "call_id": leaked.call_id}
                )

        if full_text:
            self.state.messages.append(MessageBuilder.assistant_message(full_text))
            await self.send_to_browser({"type": "transcript", "speaker": "assistant", "text": full_text})

        self.state.leak_guard.reset()

        # Enable VAD in background after greeting to avoid blocking the event loop.
        if self.state.waiting_for_initial_greeting:
            self.state.waiting_for_initial_greeting = False
            self.vad_enable_task = asyncio.create_task(self._delayed_enable_turn_detection())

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

            case _ if tool_name == TRANSFER_TO_ASSISTANT_NAME:
                # Swap (incl. session.update) before _send_tool_response emits response.create.
                output = await self._handle_assistant_handoff(args)
                await self.send_to_browser({"type": "tool_call", "name": tool_name, "message": output})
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

    async def _send_tool_response(self, call_id: str | None, tool_name: str, output: str) -> None:
        await send_tool_response(
            ws=self.provider_ws,
            tool_call_id=call_id or "",
            tool_name=tool_name,
            output=output,
            call_id=self.session_id,
        )

    async def _handle_assistant_handoff(self, args: dict) -> str:
        target_name = (args.get("target") or "").strip()
        teammate = next(
            (
                t
                for t in self.assistant_config.teammates
                if t.name == target_name and t.assistant_id != self.assistant_id
            ),
            None,
        )
        if teammate is None:
            return "Не удалось перевести: такого специалиста нет в команде."
        if self.transfer_count >= MAX_TRANSFERS_PER_CALL:
            return TRANSFER_LIMIT_MESSAGE

        async with db_context() as db:
            target_config = await CallService(db).load_assistant_config(
                teammate.assistant_id, self.assistant_config.workspace_id
            )
        if target_config is None or target_config.team_id != self.assistant_config.team_id:
            return "Этот специалист сейчас недоступен."

        await self._swap_active_assistant(target_config)
        self.transfer_count += 1
        await self.send_to_browser({"type": "handoff", "assistant": target_config.name})
        logger.info(f"Web call {self.session_id} - *** TRANSFER_TO_ASSISTANT -> {target_config.name} ***")
        return f"Разговор передан специалисту: {target_config.name}."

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
