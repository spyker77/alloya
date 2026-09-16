import asyncio
import base64
import time

import orjson
import pytest
from tests.e2e.caller import caller_speech_pcm

from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS

pytestmark = [pytest.mark.e2e, pytest.mark.webbarge]

RATE = 24000
FRAME_MS = 20
FRAME_BYTES = RATE * FRAME_MS // 1000 * 2
SILENCE_FRAME = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
NUDGE_AT = LIMITS.SILENCE_TIMEOUT - TIMEOUTS.IDLE_REENGAGE_LEAD
BARGE_SECONDS = 1.0
STOP_WITHIN_SECONDS = 1.5


async def _send(ws, audio: str) -> None:
    await ws.send(orjson.dumps({"type": "audio", "audio": audio}).decode())


async def test_a_caller_talking_over_our_injected_check_in_stops_it_on_the_web_leg(web_call, speechkit_shape):
    await speechkit_shape(chunks=300)
    voice = caller_speech_pcm(int(BARGE_SECONDS * 1000), RATE)
    events: list[tuple[float, str]] = []
    injected_started = asyncio.Event()
    async with web_call() as (_workspace_id, ws):

        async def pump() -> None:
            async for raw in ws:
                message = orjson.loads(raw)
                kind = message.get("type")
                if kind == "audio" and message.get("injected"):
                    events.append((time.monotonic(), "injected"))
                    injected_started.set()
                elif kind == "stop_playback":
                    events.append((time.monotonic(), "stop_playback"))
                elif kind == "user_speaking" and message.get("speaking"):
                    events.append((time.monotonic(), "user_speaking"))

        reader = asyncio.create_task(pump())
        try:
            deadline = time.monotonic() + NUDGE_AT + 25
            while not injected_started.is_set() and time.monotonic() < deadline:
                await _send(ws, SILENCE_FRAME)
                await asyncio.sleep(FRAME_MS / 1000)
            assert injected_started.is_set()

            barge_start = time.monotonic()
            for offset in range(0, len(voice), FRAME_BYTES):
                await _send(ws, base64.b64encode(voice[offset : offset + FRAME_BYTES]).decode())
                await asyncio.sleep(FRAME_MS / 1000)
            for _ in range(int(STOP_WITHIN_SECONDS * 1000 / FRAME_MS)):
                await _send(ws, SILENCE_FRAME)
                await asyncio.sleep(FRAME_MS / 1000)
        finally:
            reader.cancel()

    stops = [t for t, kind in events if kind == "stop_playback" and t >= barge_start]
    assert stops
    assert stops[0] - barge_start < STOP_WITHIN_SECONDS
    assert any(kind == "user_speaking" and t >= barge_start for t, kind in events)
    assert max(t for t, kind in events if kind == "injected") <= stops[0] + TIMEOUTS.INJECTED_CHUNK_SECONDS
