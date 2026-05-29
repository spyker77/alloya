import asyncio
import logging
import time

import orjson

from src.ai.models import DEFAULT_TRANSCRIPTION_MODEL, ModelProviderEnum
from src.enums.assistant import FirstMessageModeEnum
from src.handlers.call_helpers.constants import TIMEOUTS, build_vad_config
from src.handlers.call_helpers.provider import get_provider
from src.utils.text_utils import substitute_variables

logger = logging.getLogger(__name__)

# Telephony carries G.711 mulaw end-to-end; the browser playground streams PCM16 at 24kHz.
TELEPHONY_AUDIO_FORMAT = {"type": "audio/pcmu"}
BROWSER_AUDIO_FORMAT = {"type": "audio/pcm", "rate": 24000}


def build_openai_session_update(
    model: str,
    voice: str,
    system_message: str,
    tools: list[dict],
    turn_detection: dict | None,
    audio_format: dict,
) -> dict:
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "model": model,
            "output_modalities": ["audio"],
            "audio": {
                "input": {
                    "format": audio_format,
                    "turn_detection": turn_detection,
                    "transcription": {"model": DEFAULT_TRANSCRIPTION_MODEL},
                },
                "output": {"format": audio_format, "voice": voice},
            },
            "instructions": system_message,
            "tools": tools,
        },
    }


def build_yandex_session_update(
    voice: str,
    amplua: str,
    system_message: str,
    tools: list[dict],
    turn_detection: dict | None,
) -> dict:
    return {
        "type": "session.update",
        "session": {
            "output_modalities": ["audio"],
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "turn_detection": turn_detection,
                },
                "output": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "voice": voice,
                    "role": amplua,
                },
            },
            "instructions": system_message,
            "tools": tools,
        },
    }


class CallSessionManager:
    def __init__(self, call_handler):
        self.handler = call_handler

    def _build_initial_message(self, config) -> str | None:
        consent = config.recording_consent_message if config.recording_enabled else None

        first_message = config.first_message
        if first_message and self.handler.call.call_variables:
            first_message = substitute_variables(first_message, self.handler.call.call_variables)

        speaks_first = config.first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST and first_message
        greeting = first_message if speaks_first else None

        if consent and greeting:
            return f"{consent} {greeting}"
        return consent or greeting

    async def initialize_session(self, ws, tools: list) -> None:
        config = self.handler.assistant_config
        initial_message = self._build_initial_message(config)
        provider = get_provider(config.llm_model)

        if provider == ModelProviderEnum.YANDEX:
            turn_detection = None if initial_message else build_vad_config(config.vad_mode)
            session_update = build_yandex_session_update(
                voice=config.voice,
                amplua=config.amplua,
                system_message=self.handler.system_message,
                tools=tools,
                turn_detection=turn_detection,
            )
            await ws.send(orjson.dumps(session_update).decode())

            if initial_message:
                await self._send_initial_message(ws, initial_message)
        else:
            # Disable VAD while the assistant speaks first (consent and/or greeting).
            turn_detection = None if initial_message else build_vad_config(config.vad_mode)
            session_update = build_openai_session_update(
                model=config.llm_model,
                voice=config.voice,
                system_message=self.handler.system_message,
                tools=tools,
                turn_detection=turn_detection,
                audio_format=TELEPHONY_AUDIO_FORMAT,
            )
            await ws.send(orjson.dumps(session_update).decode())

            if initial_message:
                await self._send_initial_message(ws, initial_message)

    async def _send_initial_message(self, ws, message: str):
        logger.info(f"Sending initial assistant message for call {self.handler.call_id}: {message[:100]}...")

        await asyncio.sleep(TIMEOUTS.SESSION_INIT_WAIT)
        self.handler.state.waiting_for_initial_greeting = True

        response_create = {
            "type": "response.create",
            "response": {"instructions": f"Say exactly the following and nothing else:\n\n{message}"},
        }
        await ws.send(orjson.dumps(response_create).decode())

    async def wait_for_greeting_playback_then_enable_vad(self) -> None:
        try:
            logger.info(f"Waiting for greeting playback to complete for call {self.handler.call_id}")
            deadline = time.monotonic() + TIMEOUTS.GREETING_PLAYBACK_MAX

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

    async def enable_turn_detection(self, ws) -> None:
        provider = get_provider(self.handler.assistant_config.llm_model)
        logger.info(f"Enabling turn detection for call {self.handler.call_id}")
        config = self.handler.assistant_config
        tools = await self.handler.tools_executor.build_tools_list()

        if provider == ModelProviderEnum.YANDEX:
            session_update = build_yandex_session_update(
                voice=config.voice,
                amplua=config.amplua,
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
                audio_format=TELEPHONY_AUDIO_FORMAT,
            )
        await ws.send(orjson.dumps(session_update).decode())
