import asyncio
import base64
import time
from pathlib import Path

import orjson
import pytest

from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.lines import CALLER_REPEAT_LINE
from tests.e2e.fake_yandex import ANSWER, FOLLOWUP_ANSWER_CHUNKS, WordlessEnum
from tests.e2e.speaking_participant import decode_to_pcm

pytestmark = [pytest.mark.e2e, pytest.mark.webturns]

RATE = 24000
FRAME_MS = 20
FRAME_BYTES = RATE * FRAME_MS // 1000 * 2
SILENCE_FRAME = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
QUESTION_MS = 2000
WORDLESS_BURST_MS = 900
ANSWER_TIMEOUT_S = 12.0
FOLLOWUP_ANSWERS = frozenset("".join(chunks) for chunks in FOLLOWUP_ANSWER_CHUNKS)
DUPLICATE_WOULD_LAND_WITHIN = 6.0
BEFORE_THE_IDLE_CHECK_IN = LIMITS.SILENCE_TIMEOUT - TIMEOUTS.IDLE_REENGAGE_LEAD - 2.0


def real_caller_audio(ms: int, skip_ms: int = 400) -> list[str]:
    pcm = decode_to_pcm((Path(__file__).parent / "hesitant-monologue.mp3").read_bytes(), RATE)
    start = RATE * skip_ms // 1000 * 2
    chunk = pcm[start : start + RATE * ms // 1000 * 2]
    return [base64.b64encode(chunk[at : at + FRAME_BYTES]).decode() for at in range(0, len(chunk), FRAME_BYTES)]


async def send_frames(ws, payloads: list[str]) -> None:
    for payload in payloads:
        await ws.send(orjson.dumps({"type": "audio", "audio": payload}).decode())
        await asyncio.sleep(FRAME_MS / 1000)


async def hold_the_line(ws, seconds: float, until: asyncio.Event | None = None) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        await ws.send(orjson.dumps({"type": "audio", "audio": SILENCE_FRAME}).decode())
        await asyncio.sleep(FRAME_MS / 1000)
        if until is not None and until.is_set():
            return


@pytest.mark.parametrize("wordless", list(WordlessEnum))
async def test_a_wordless_commit_during_our_answer_earns_no_second_answer(web_call, provider_shape, wordless):
    await provider_shape(script="wordless", audible=True, wordless=wordless)
    said: list[tuple[float, str, str]] = []
    answer_audio = asyncio.Event()
    async with web_call() as (_workspace_id, ws):

        async def pump() -> None:
            async for raw in ws:
                message = orjson.loads(raw)
                kind = message.get("type")
                if kind == "audio" and not message.get("injected"):
                    answer_audio.set()
                elif kind == "transcript":
                    said.append((time.monotonic(), message.get("speaker", ""), message.get("text", "")))

        reader = asyncio.create_task(pump())
        try:
            await send_frames(ws, real_caller_audio(QUESTION_MS))
            await hold_the_line(ws, min(ANSWER_TIMEOUT_S, BEFORE_THE_IDLE_CHECK_IN), answer_audio)
            await send_frames(ws, real_caller_audio(WORDLESS_BURST_MS))
            await hold_the_line(ws, DUPLICATE_WOULD_LAND_WITHIN)
        finally:
            reader.cancel()

    asked = [text for _, who, text in said if who == "user" and text.strip()]
    answers = [text for _, who, text in said if who == "assistant" and text.strip()]

    assert answer_audio.is_set()
    assert asked
    assert answers.count(ANSWER) <= 1
    assert not any(text in FOLLOWUP_ANSWERS for text in answers)
    assert CALLER_REPEAT_LINE not in answers
