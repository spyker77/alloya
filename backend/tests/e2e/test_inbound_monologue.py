import asyncio
import logging
import time
from pathlib import Path

import pytest
from tests.e2e.speaking_participant import (
    CARRIER_ECHO_DELAY_MS,
    CARRIER_ECHO_GAIN,
    decode_to_pcm,
    speaking_participant,
)
from tests.e2e.turn_tape import audio_runs, first_audible_at

from src.config import CONFIG

pytestmark = [pytest.mark.e2e, pytest.mark.monologue]
logger = logging.getLogger(__name__)

TRAILING_SILENCE_S = 0.8
ANSWER_TIMEOUT_S = 25
ANSWER_AUDIO_TIMEOUT_S = 6


def caller_monologue() -> bytes:
    fixture = Path(__file__).parent / "hesitant-monologue.mp3"
    return decode_to_pcm(fixture.read_bytes())


async def test_a_hesitant_monologue_on_an_echoing_line_is_one_turn_answered_once_and_never_talked_over(
    seeded_workspace,
    dial_and_await_room,
    assistant_transcripts,
    finalized_call,
):
    caller_room = "e2e-monologue"
    dispatch_room = await dial_and_await_room(room=caller_room)
    assert dispatch_room

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "monologue-caller",
        echo_gain=CARRIER_ECHO_GAIN,
        echo_delay_ms=CARRIER_ECHO_DELAY_MS,
    ) as say:
        await asyncio.sleep(5)
        before = len(await assistant_transcripts(seeded_workspace))
        assert before == 1
        speech_started = time.monotonic()
        await say.pcm(caller_monologue(), trailing_silence_s=TRAILING_SILENCE_S)
        speech_ended = time.monotonic() - TRAILING_SILENCE_S
        seen: list[str] = []
        for _ in range(ANSWER_TIMEOUT_S * 2):
            seen = await assistant_transcripts(seeded_workspace)
            if len(seen) > before:
                break
            await asyncio.sleep(0.5)
        answered_at = time.monotonic()
        for _ in range(ANSWER_AUDIO_TIMEOUT_S * 10):
            if first_audible_at(say.line.heard, speech_ended) is not None:
                break
            await asyncio.sleep(0.1)
        runs = audio_runs(say.line.heard)
        during = [(s - speech_started, e - s) for s, e in runs if speech_started <= s <= speech_ended]
        first_audio = first_audible_at(say.line.heard, speech_ended)
        logger.info(
            f"monologue tape: our audio during the caller's turn {[(round(at, 1), round(length, 2)) for at, length in during]}, "
            f"first audio after speech {round(first_audio - speech_ended, 2) if first_audio is not None else None}s, "
            f"answer transcript after {round(answered_at - speech_ended, 1)}s, {say.line.describe()}; "
            f"answer: {seen[before:]!r}"
        )

    assert len(seen) == before + 1
    assert during == []

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == dispatch_room)
    assert say.line.echoed_frames > 0
    assert sum(call.cost_details["caller_turns"].values()) == 1
