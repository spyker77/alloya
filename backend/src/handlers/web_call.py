import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import orjson
import websockets
from fastapi import WebSocket
from fastapi.websockets import WebSocketDisconnect

from src.ai.models import DEFAULT_TRANSCRIPTION_MODEL, ModelProviderEnum
from src.ai.tool_definitions import END_CALL, SEARCH_KNOWLEDGE
from src.enums.assistant import FirstMessageModeEnum
from src.handlers.call_helpers.constants import TIMEOUTS, build_vad_config
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput
from src.handlers.call_helpers.provider import build_ws_connection_params, get_provider, send_tool_response
from src.handlers.call_helpers.session import build_gemini_setup
from src.handlers.call_helpers.state import TokenUsage
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.schemas.call import AssistantConfig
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


class WebCallHandler:
    """Browser-based voice call handler for testing assistants.

    Differs from CallWebSocketHandler: uses PCM16 24kHz (browser-native),
    creates no Call records, saves no recordings, stateless (no DB writes).
    """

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
            ws_url, ws_headers = build_ws_connection_params(
                self.assistant_config.llm_model,
                self.assistant_config.temperature,
            )
            async with websockets.connect(ws_url, additional_headers=ws_headers) as provider_ws:
                self.provider_ws = provider_ws
                self.state.connected = True

                await self.send_to_browser({"type": "session.started", "session_id": self.session_id})

                await self.initialize_session(provider_ws)

                await asyncio.gather(
                    self.receive_from_browser(provider_ws),
                    self.send_to_browser_from_openai(provider_ws),
                )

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

        if self.provider == ModelProviderEnum.GOOGLE:
            setup = await self._build_gemini_setup(config)
            await ws.send(orjson.dumps(setup).decode())
            raw = await ws.recv()
            resp = orjson.loads(raw)
            if "setupComplete" in resp:
                logger.info(f"Web call {self.session_id} - Gemini session established")
        elif self.provider == ModelProviderEnum.YANDEX:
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

    async def _build_gemini_setup(self, config) -> dict:
        tools = await self.dispatcher.build_tools("realtime")
        return build_gemini_setup(
            model=config.llm_model,
            system_message=self.system_message,
            voice=config.voice,
            vad_mode=config.vad_mode,
            tools=tools,
        )

    async def _build_openai_session_update(self, config, voice: str, turn_detection) -> dict:
        return {
            "type": "session.update",
            "session": {
                "type": "realtime",
                "model": config.llm_model,
                "output_modalities": ["audio"],
                "audio": {
                    "input": {
                        "format": {"type": "audio/pcm", "rate": 24000},
                        "turn_detection": turn_detection,
                        "transcription": {"model": DEFAULT_TRANSCRIPTION_MODEL},
                    },
                    "output": {
                        "format": {"type": "audio/pcm", "rate": 24000},
                        "voice": voice,
                    },
                },
                "instructions": self.system_message,
                "tools": await self.dispatcher.build_tools("realtime"),
            },
        }

    async def _build_yandex_session_update(self, config, voice: str, turn_detection) -> dict:
        # Yandex: OpenAI-compatible protocol with PCM16 — 24kHz in (browser AudioWorklet), 44.1kHz out.
        return {
            "type": "session.update",
            "session": {
                "type": "realtime",
                "model": config.llm_model,
                "output_modalities": ["audio"],
                "audio": {
                    "input": {
                        "format": {"type": "audio/pcm", "rate": 24000},
                        "turn_detection": turn_detection,
                        "transcription": {"model": config.llm_model},
                    },
                    "output": {
                        "format": {"type": "audio/pcm", "rate": 44100},
                        "voice": voice,
                    },
                },
                "instructions": self.system_message,
                "tools": await self.dispatcher.build_tools("realtime"),
            },
        }

    async def _send_greeting(self, ws, message: str) -> None:
        logger.info(f"Web call {self.session_id} - Sending greeting: {message[:50]}...")

        await asyncio.sleep(TIMEOUTS.SESSION_INIT_WAIT)
        self.state.waiting_for_initial_greeting = True

        if self.provider == ModelProviderEnum.GOOGLE:
            prompt = {"realtimeInput": {"text": f"Say exactly the following and nothing else: {message}"}}
            await ws.send(orjson.dumps(prompt).decode())
        else:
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
                        if self.provider == ModelProviderEnum.GOOGLE:
                            # Browser sends PCM16 24kHz — Gemini accepts it directly.
                            audio_msg = {
                                "realtimeInput": {"audio": {"data": data["audio"], "mimeType": "audio/pcm;rate=24000"}}
                            }
                            await provider_ws.send(orjson.dumps(audio_msg).decode())
                        else:
                            audio_append = {"type": "input_audio_buffer.append", "audio": data["audio"]}
                            await provider_ws.send(orjson.dumps(audio_append).decode())

                elif event_type == "end":
                    logger.info(f"Web call {self.session_id} - Browser requested end")
                    break

        except WebSocketDisconnect:
            logger.info(f"Browser disconnected from web call {self.session_id}")
        except RuntimeError:
            # Starlette raises RuntimeError("WebSocket is not connected") when
            # the browser closes during iter_text() (e.g. tab switch / navigate).
            logger.info(f"Browser connection closed for web call {self.session_id}")
        except Exception:
            logger.exception(f"Error receiving from browser in web call {self.session_id}")
        finally:
            # Signal the OpenAI loop to stop so it doesn't run indefinitely after disconnect.
            self.state.finalized = True

    async def send_to_browser_from_openai(self, provider_ws) -> None:
        try:
            async for raw_message in provider_ws:
                response = orjson.loads(raw_message)

                if self.provider == ModelProviderEnum.GOOGLE:
                    await self._handle_gemini_message(response)
                else:
                    await self._handle_openai_message(response)

                if self.state.finalized:
                    break

        except Exception:
            logger.exception(f"Error in send_to_browser for web call {self.session_id}")

    async def _handle_openai_message(self, response: dict) -> None:
        event_type = response.get("type")
        match event_type:
            case "error":
                logger.error(f"Web call {self.session_id} - OpenAI error: {response}")
            case "response.audio.delta" if "delta" in response:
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
                logger.debug(f"Web call {self.session_id} - {event_type}")

    async def _handle_gemini_message(self, msg: dict) -> None:
        if "setupComplete" in msg:
            return

        if "usageMetadata" in msg:
            self.state.tokens.update_from_gemini(msg["usageMetadata"])

        if "toolCall" in msg:
            for fc in msg["toolCall"].get("functionCalls", []):
                item = {
                    "type": "function_call",
                    "call_id": fc.get("id", ""),
                    "name": fc.get("name", ""),
                    "arguments": orjson.dumps(fc.get("args", {})).decode(),
                }
                await self._handle_tool_call(item)
            return

        server_content = msg.get("serverContent", {})
        if not server_content:
            return

        # Both Gemini and browser use PCM16 24kHz — pass audio through.
        for part in server_content.get("modelTurn", {}).get("parts", []):
            if "inlineData" in part:
                audio_b64 = part["inlineData"].get("data", "")
                if audio_b64:
                    await self.send_to_browser({"type": "audio", "audio": audio_b64})

        input_tx = server_content.get("inputTranscription", {})
        if input_tx.get("text"):
            self.state.messages.append(MessageBuilder.caller_message(input_tx["text"]))
            await self.send_to_browser({"type": "transcript", "speaker": "user", "text": input_tx["text"]})

        output_tx = server_content.get("outputTranscription", {})
        if output_tx.get("text"):
            self.state.messages.append(MessageBuilder.assistant_message(output_tx["text"]))
            await self.send_to_browser({"type": "transcript", "speaker": "assistant", "text": output_tx["text"]})

        if server_content.get("interrupted"):
            await self.send_to_browser({"type": "user_speaking", "speaking": True})

        if server_content.get("turnComplete") and self.state.waiting_for_initial_greeting:
            self.state.waiting_for_initial_greeting = False

    async def _handle_response_done(self, response: dict) -> None:
        usage = response.get("response", {}).get("usage", {})
        if usage:
            self.state.tokens.update_from_openai(usage)

        output_items = response.get("response", {}).get("output", [])
        transcripts = []

        for item in output_items:
            if item.get("type") in ("function_call", "tool_call"):
                await self._handle_tool_call(item)

            for content in item.get("content", []):
                if content.get("type") == "output_audio" and "transcript" in content:
                    transcripts.append(content["transcript"])
                elif content.get("type") == "output_text" and "text" in content:
                    transcripts.append(content["text"])

        full_text = " ".join(t.strip() for t in transcripts if t and t.strip())
        if full_text:
            self.state.messages.append(MessageBuilder.assistant_message(full_text))
            await self.send_to_browser({"type": "transcript", "speaker": "assistant", "text": full_text})

        # Enable VAD in background after greeting to avoid blocking the event loop.
        if self.state.waiting_for_initial_greeting:
            self.state.waiting_for_initial_greeting = False
            self.vad_enable_task = asyncio.create_task(self._delayed_enable_turn_detection())

    async def _handle_tool_call(self, item: dict) -> None:
        # Every tool call must get a function_call_output + response.create back,
        # otherwise the Realtime API hangs waiting for the result.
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

            case SEARCH_KNOWLEDGE.name:
                query = args.get("query", "")
                await self.send_to_browser(
                    {"type": "tool_call", "name": tool_name, "message": f"Searching knowledge base: {query}"}
                )
                output, _timing = await self.dispatcher.search_knowledge(query)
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
            provider=self.provider,
            tool_call_id=call_id or "",
            tool_name=tool_name,
            output=output,
            call_id=self.session_id,
        )

    async def _delayed_enable_turn_detection(self) -> None:
        try:
            await asyncio.sleep(TIMEOUTS.VAD_ENABLE_GRACE)
            if self.provider_ws and not self.state.finalized:
                await self._enable_turn_detection()
        except Exception:
            logger.debug(f"Web call {self.session_id} - Error enabling turn detection")

    async def _enable_turn_detection(self) -> None:
        if self.provider == ModelProviderEnum.GOOGLE:
            return  # gemini VAD is always active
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
        model = self.assistant_config.llm_model
        price_text, price_audio, price_total = self.state.tokens.calculate_cost(model)

        if price_total <= 0:
            return

        cost_details = {
            "price_text_usd": round(price_text, 6),
            "price_audio_usd": round(price_audio, 6),
            "price_total_usd": round(price_total, 6),
            "tokens": self.state.tokens.to_dict(),
            "session_type": "web_call_test",
        }

        await CostService.record_realtime_tokens(
            self.assistant_config.workspace_id,
            None,  # no call record for test sessions
            cost_details,
            model,
        )
        logger.info(f"Web call {self.session_id} - Recorded test session cost: ${price_total:.6f}")

    async def send_to_browser(self, data: dict) -> None:
        try:
            await self.websocket.send_json(data)
        except Exception:
            logger.debug("Failed to send to browser")
