import asyncio
import logging
import time

import orjson

from src.ai.models import DEFAULT_TRANSCRIPTION_MODEL
from src.ai.prompt_assembler import build_opening_directive
from src.enums.assistant import FirstMessageModeEnum
from src.handlers.call_helpers.constants import TIMEOUTS, build_vad_config
from src.handlers.call_helpers.provider import trigger_response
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

    async def push_session_update(self, ws, turn_detection: dict | None, system_message: str) -> None:
        tools = await self.handler.tools_executor.build_tools_list()
        session_update = self.handler.realtime.build_session_update(
            config=self.handler.assistant_config,
            system_message=system_message,
            tools=tools,
            turn_detection=turn_detection,
            audio_format=TELEPHONY_AUDIO_FORMAT,
        )
        await ws.send(orjson.dumps(session_update).decode())

    async def initialize_session(self, ws) -> None:
        config = self.handler.assistant_config
        initial_message = self._build_initial_message(config)
        # Disable VAD while the assistant speaks first (consent and/or greeting).
        turn_detection = None if initial_message else build_vad_config()
        opening_prompt = self.handler.system_message
        if initial_message:
            opening_prompt = f"{opening_prompt}\n\n{build_opening_directive(initial_message)}"
        await self.push_session_update(ws, turn_detection, opening_prompt)
        await self.handler._cp_inject_call_facts(ws)  # facts the model needs but must not ask the caller for
        if initial_message:
            await self._trigger_first_response(ws, initial_message)

    async def _trigger_first_response(self, ws, message: str):
        logger.info(f"Triggering opening line for call {self.handler.call_id}: {message[:100]}...")

        await asyncio.sleep(TIMEOUTS.SESSION_INIT_WAIT)
        self.handler.state.waiting_for_initial_greeting = True
        await ws.send(orjson.dumps(trigger_response()).decode())

    async def wait_for_greeting_playback_then_enable_vad(self) -> None:
        try:
            logger.info(f"Waiting for greeting playback to complete for call {self.handler.call_id}")
            deadline = time.monotonic() + TIMEOUTS.GREETING_PLAYBACK_MAX

            while self.handler.state.marks_pending and time.monotonic() < deadline:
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
        logger.info(f"Enabling turn detection for call {self.handler.call_id}")
        vad = build_vad_config()
        await self.push_session_update(ws, vad, self.handler.system_message)

    async def send_reconnect_config(self, ws, system_message: str) -> None:
        vad = build_vad_config()
        await self.push_session_update(ws, vad, system_message)
