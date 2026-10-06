import asyncio
import contextlib
import time
from pathlib import Path

import orjson
import pytest

from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.lines import CALLER_REPEAT_LINE
from tests.e2e.caller import WEB_SAMPLE_RATE, send_web_audio, send_web_silence
from tests.e2e.fake_yandex import ANSWER, DEFAULT_CALLER_SCRIPT, FOLLOWUP_ANSWER_CHUNKS
from tests.e2e.seed import OPENING_LINE
from tests.e2e.speaking_participant import decode_to_pcm

pytestmark = [pytest.mark.e2e, pytest.mark.webturns]

CALLER_SKIP_MS = 400
QUESTION_MS = 2000
WORDLESS_BURST_MS = 900
ANSWER_TIMEOUT_S = 12.0
FOLLOWUP_ANSWERS = frozenset("".join(chunks) for chunks in FOLLOWUP_ANSWER_CHUNKS)
DUPLICATE_WOULD_LAND_WITHIN = 6.0
BEFORE_THE_IDLE_CHECK_IN = LIMITS.SILENCE_TIMEOUT - TIMEOUTS.IDLE_REENGAGE_LEAD - 2.0


def _caller_audio(ms: int) -> bytes:
    pcm = decode_to_pcm((Path(__file__).parent / "hesitant-monologue.mp3").read_bytes(), WEB_SAMPLE_RATE)
    start = WEB_SAMPLE_RATE * CALLER_SKIP_MS // 1000 * 2
    return pcm[start : start + WEB_SAMPLE_RATE * ms // 1000 * 2]


async def test_a_wordless_commit_during_our_answer_earns_no_second_answer(web_call, provider_shape):
    await provider_shape(script="wordless", audible=True, audio_ms=3000, stream_ms=20)
    said: list[tuple[float, str, str]] = []
    answer_audio = asyncio.Event()
    greeted = asyncio.Event()
    caller_transcribed = asyncio.Event()
    async with web_call() as (_workspace_id, ws):

        async def pump() -> None:
            async for raw in ws:
                message = orjson.loads(raw)
                kind = message.get("type")
                if kind == "audio" and not message.get("injected") and caller_transcribed.is_set():
                    answer_audio.set()
                elif kind == "transcript":
                    said.append((time.monotonic(), message.get("speaker", ""), message.get("text", "")))
                    if message.get("speaker") == "user" and message.get("text") == DEFAULT_CALLER_SCRIPT:
                        caller_transcribed.set()
                    if message.get("speaker") == "assistant" and message.get("text") == OPENING_LINE:
                        greeted.set()

        reader = asyncio.create_task(pump())
        try:
            await send_web_silence(ws, ANSWER_TIMEOUT_S, greeted)
            assert greeted.is_set()
            await send_web_silence(ws, 3.5, asyncio.Event())
            await send_web_audio(ws, _caller_audio(QUESTION_MS))
            await send_web_silence(ws, min(ANSWER_TIMEOUT_S, BEFORE_THE_IDLE_CHECK_IN), answer_audio)
            await send_web_audio(ws, _caller_audio(WORDLESS_BURST_MS))
            await send_web_silence(ws, DUPLICATE_WOULD_LAND_WITHIN, asyncio.Event())
        finally:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader

    asked = [text for _, who, text in said if who == "user" and text.strip()]
    answers = [text for _, who, text in said if who == "assistant" and text.strip()]

    assert answer_audio.is_set()
    assert asked == [DEFAULT_CALLER_SCRIPT]
    assert answers.count(ANSWER) <= 1
    assert not any(text in FOLLOWUP_ANSWERS for text in answers)
    assert CALLER_REPEAT_LINE not in answers
