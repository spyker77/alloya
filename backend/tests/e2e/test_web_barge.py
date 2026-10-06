import asyncio
import contextlib
import time

import orjson
import pytest

from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from tests.e2e.caller import WEB_SAMPLE_RATE, caller_speech_pcm, send_web_audio, send_web_silence

pytestmark = [pytest.mark.e2e, pytest.mark.webbarge]

NUDGE_AT = LIMITS.SILENCE_TIMEOUT - TIMEOUTS.IDLE_REENGAGE_LEAD
BARGE_SECONDS = 1.0
STOP_WITHIN_SECONDS = 1.5


async def test_a_caller_talking_over_our_injected_check_in_stops_it_on_the_web_leg(web_call, speechkit_shape):
    await speechkit_shape(chunks=300)
    voice = caller_speech_pcm(int(BARGE_SECONDS * 1000), WEB_SAMPLE_RATE)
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
            await send_web_silence(ws, NUDGE_AT + 25, injected_started)
            assert injected_started.is_set()

            barge_start = time.monotonic()
            await send_web_audio(ws, voice)
            await send_web_silence(ws, STOP_WITHIN_SECONDS, asyncio.Event())
        finally:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader

    stops = [t for t, kind in events if kind == "stop_playback" and t >= barge_start]
    assert stops
    assert stops[0] - barge_start < STOP_WITHIN_SECONDS
    assert any(kind == "user_speaking" and t >= barge_start for t, kind in events)
    assert max(t for t, kind in events if kind == "injected") <= stops[0] + TIMEOUTS.INJECTED_CHUNK_SECONDS
