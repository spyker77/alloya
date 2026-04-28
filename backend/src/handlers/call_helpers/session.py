import asyncio
import logging
import time

import orjson

from src.ai.models import DEFAULT_TRANSCRIPTION_MODEL, ModelProviderEnum, resolve_voice
from src.ai.tool_definitions import openai_tools_to_gemini_declarations
from src.enums.assistant import FirstMessageModeEnum, VadModeEnum
from src.handlers.call_helpers.constants import GEMINI_VAD_PRESETS, TIMEOUTS, build_vad_config
from src.handlers.call_helpers.provider import get_provider
from src.utils.text_utils import substitute_variables

logger = logging.getLogger(__name__)


def build_openai_session_update(
    model: str,
    voice: str,
    system_message: str,
    tools: list[dict],
    turn_detection: dict | None,
) -> dict:
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "model": model,
            "output_modalities": ["audio"],
            "audio": {
                "input": {
                    "format": {"type": "audio/pcmu"},
                    "turn_detection": turn_detection,
                    "transcription": {"model": DEFAULT_TRANSCRIPTION_MODEL},
                },
                "output": {"format": {"type": "audio/pcmu"}, "voice": voice},
            },
            "instructions": system_message,
            "tools": tools,
        },
    }


def build_yandex_session_update(
    model: str,
    voice: str,
    system_message: str,
    tools: list[dict],
    turn_detection: dict | None,
) -> dict:
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "model": model,
            "output_modalities": ["audio"],
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "turn_detection": turn_detection,
                    "transcription": {"model": model},
                },
                "output": {
                    "format": {"type": "audio/pcm", "rate": 44100},
                    "voice": voice,
                },
            },
            "instructions": system_message,
            "tools": tools,
        },
    }


def build_gemini_setup(
    model: str,
    system_message: str,
    voice: str,
    vad_mode: VadModeEnum,
    tools: list[dict],
) -> dict:
    gemini_voice = resolve_voice(model, voice)
    vad_config = GEMINI_VAD_PRESETS.get(vad_mode, GEMINI_VAD_PRESETS[VadModeEnum.MEDIUM])
    function_declarations = openai_tools_to_gemini_declarations(tools)

    setup: dict = {
        "setup": {
            "model": f"models/{model}",
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": gemini_voice}},
                },
            },
            "systemInstruction": {
                "parts": [{"text": system_message}],
            },
            "realtimeInputConfig": {
                "automaticActivityDetection": vad_config,
            },
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
        },
    }
    if function_declarations:
        setup["setup"]["tools"] = [{"functionDeclarations": function_declarations}]
    return setup


class CallSessionManager:
    def __init__(self, call_handler):
        self.handler = call_handler

    def _build_initial_message(self, config) -> str | None:
        # When recording is enabled the consent message is always spoken —
        # either merged with the greeting or on its own.
        consent = config.recording_consent_message if config.recording_enabled else None

        first_message = config.first_message
        if first_message and self.handler.call.call_variables:
            first_message = substitute_variables(first_message, self.handler.call.call_variables)

        speaks_first = config.first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST and first_message
        greeting = first_message if speaks_first else None

        if consent and greeting:
            return f"{consent} {greeting}"
        return consent or greeting

    async def initialize_session(self, ws, tools: list):
        config = self.handler.assistant_config
        initial_message = self._build_initial_message(config)
        provider = get_provider(config.llm_model)

        if provider == ModelProviderEnum.GOOGLE:
            # Embed greeting in system instruction so Gemini speaks it as its natural
            # first turn. Gemini's VAD is always active and there's no equivalent of
            # OpenAI's response.create to force exact text output.
            system_message = self.handler.system_message
            if initial_message:
                system_message = (
                    f"IMPORTANT: Your very first message to the caller MUST be exactly: "
                    f'"{initial_message}". Say nothing else before this.\n\n'
                    f"{system_message}"
                )

            setup = build_gemini_setup(
                model=config.llm_model,
                system_message=system_message,
                voice=config.voice,
                vad_mode=config.vad_mode,
                tools=tools,
            )
            await ws.send(orjson.dumps(setup).decode())
            raw = await ws.recv()
            resp = orjson.loads(raw)
            if "setupComplete" in resp:
                logger.info(f"Gemini session established for call {self.handler.call_id}")

            if initial_message:
                self.handler.state.waiting_for_initial_greeting = True
                await ws.send(orjson.dumps({"realtimeInput": {"text": "Begin the call."}}).decode())
        elif provider == ModelProviderEnum.YANDEX:
            turn_detection = None if initial_message else build_vad_config(config.vad_mode)
            session_update = build_yandex_session_update(
                model=config.llm_model,
                voice=config.voice,
                system_message=self.handler.system_message,
                tools=tools,
                turn_detection=turn_detection,
            )
            await ws.send(orjson.dumps(session_update).decode())

            if initial_message:
                await self._send_initial_message(ws, initial_message, provider)
        else:
            # Disable VAD while the assistant speaks first (consent and/or greeting).
            turn_detection = None if initial_message else build_vad_config(config.vad_mode)
            session_update = build_openai_session_update(
                model=config.llm_model,
                voice=config.voice,
                system_message=self.handler.system_message,
                tools=tools,
                turn_detection=turn_detection,
            )
            await ws.send(orjson.dumps(session_update).decode())

            if initial_message:
                await self._send_initial_message(ws, initial_message, provider)

    async def _send_initial_message(self, ws, message: str, provider: ModelProviderEnum):
        logger.info(f"Sending initial assistant message for call {self.handler.call_id}: {message[:100]}...")

        await asyncio.sleep(TIMEOUTS.SESSION_INIT_WAIT)
        self.handler.state.waiting_for_initial_greeting = True

        if provider == ModelProviderEnum.GOOGLE:
            prompt = {"realtimeInput": {"text": f"Say exactly the following and nothing else: {message}"}}
            await ws.send(orjson.dumps(prompt).decode())
        else:
            response_create = {
                "type": "response.create",
                "response": {"instructions": f"Say exactly the following and nothing else:\n\n{message}"},
            }
            await ws.send(orjson.dumps(response_create).decode())

    async def wait_for_greeting_playback_then_enable_vad(self):
        try:
            logger.info(f"Waiting for greeting playback to complete for call {self.handler.call_id}")
            deadline = time.monotonic() + TIMEOUTS.GREETING_PLAYBACK_MAX

            # Polling mark_queue (mutated by websocket handler) against a deadline — asyncio.Event
            # would require a cross-task refactor; polling is acceptable here.
            while self.handler.state.mark_queue and time.monotonic() < deadline:
                await asyncio.sleep(TIMEOUTS.MARK_QUEUE_POLL_INTERVAL)

            await asyncio.sleep(TIMEOUTS.GREETING_FINAL_GRACE)
            logger.info(f"Greeting playback completed for call {self.handler.call_id}, enabling turn detection")

            if self.handler.provider_ws:
                await self.enable_turn_detection(self.handler.provider_ws)
        except Exception:
            logger.exception(f"Error waiting for greeting playback for call {self.handler.call_id}")
            if self.handler.provider_ws:
                await self.enable_turn_detection(self.handler.provider_ws)

    async def enable_turn_detection(self, ws):
        provider = get_provider(self.handler.assistant_config.llm_model)
        if provider == ModelProviderEnum.GOOGLE:
            return  # gemini VAD is always active (configured at setup), so this is a no-op

        logger.info(f"Enabling turn detection for call {self.handler.call_id}")
        config = self.handler.assistant_config
        tools = await self.handler.tools_executor.build_tools_list()

        if provider == ModelProviderEnum.YANDEX:
            session_update = build_yandex_session_update(
                model=config.llm_model,
                voice=config.voice,
                system_message=self.handler.system_message,
                tools=tools,
                turn_detection=build_vad_config(config.vad_mode),
            )
        else:
            session_update = build_openai_session_update(
                model=config.llm_model,
                voice=config.voice,
                system_message=self.handler.system_message,
                tools=tools,
                turn_detection=build_vad_config(config.vad_mode),
            )
        await ws.send(orjson.dumps(session_update).decode())
