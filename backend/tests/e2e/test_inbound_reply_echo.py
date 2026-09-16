import asyncio
import logging
from pathlib import Path

import pytest
from tests.e2e.speaking_participant import (
    CARRIER_ECHO_DELAY_MS,
    CARRIER_ECHO_GAIN,
    SAMPLE_RATE,
    decode_to_pcm,
    speaking_participant,
)

from src.config import CONFIG

logger = logging.getLogger("e2e.test_inbound_reply_echo")
pytestmark = [pytest.mark.e2e, pytest.mark.replyecho]

GREETING_SETTLE_S = 3.0
SILENT_LISTEN_S = 12.0
UTTERANCE_MS = 2500
ANSWER_TIMEOUT_S = 15


def caller_utterance() -> bytes:
    fixture = Path(__file__).parent / "hesitant-monologue.mp3"
    return decode_to_pcm(fixture.read_bytes())[: SAMPLE_RATE * 2 * UTTERANCE_MS // 1000]


async def _wait_for_transcripts(call_assistant_transcripts, workspace, call_sid, count: int) -> list[str]:
    seen: list[str] = []
    for _ in range(ANSWER_TIMEOUT_S * 2):
        seen = await call_assistant_transcripts(workspace, call_sid)
        if len(seen) >= count:
            break
        await asyncio.sleep(0.5)
    return seen


async def test_a_silent_caller_on_an_echoing_line_is_never_answered_as_if_they_spoke(
    dial_and_await_room,
    seeded_workspace,
    call_assistant_transcripts,
    finalized_call,
    provider_shape,
):
    await provider_shape(script="orders", audible=True, audio_ms=1500)
    caller_room = "e2e-replyecho-silent"
    dispatch_room = await dial_and_await_room(room=caller_room)
    assert dispatch_room

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "silent-caller",
        echo_gain=CARRIER_ECHO_GAIN,
        echo_delay_ms=CARRIER_ECHO_DELAY_MS,
    ) as say:
        await asyncio.sleep(GREETING_SETTLE_S + SILENT_LISTEN_S)
        seen = await call_assistant_transcripts(seeded_workspace, dispatch_room)
        logger.info(f"reply-echo tape (silent caller): assistant said {seen!r}; {say.line.describe()}")

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == dispatch_room)
    assert say.line.echoed_frames > 0
    assert sum(call.cost_details["caller_turns"].values()) == 0
    assert len(seen) == 1


async def test_one_utterance_on_an_echoing_line_is_one_turn_and_one_answer(
    dial_and_await_room,
    seeded_workspace,
    call_assistant_transcripts,
    finalized_call,
    provider_shape,
):
    await provider_shape(script="orders", audible=True, audio_ms=1500)
    caller_room = "e2e-replyecho-once"
    dispatch_room = await dial_and_await_room(room=caller_room)
    assert dispatch_room

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "one-utterance-caller",
        echo_gain=CARRIER_ECHO_GAIN,
        echo_delay_ms=CARRIER_ECHO_DELAY_MS,
    ) as say:
        await asyncio.sleep(GREETING_SETTLE_S)
        await say.pcm(caller_utterance(), trailing_silence_s=1.0)
        await _wait_for_transcripts(call_assistant_transcripts, seeded_workspace, dispatch_room, 2)
        await asyncio.sleep(SILENT_LISTEN_S / 2)
        seen = await call_assistant_transcripts(seeded_workspace, dispatch_room)
        logger.info(f"reply-echo tape (one utterance): assistant said {seen!r}; {say.line.describe()}")

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == dispatch_room)
    assert say.line.echoed_frames > 0
    assert sum(call.cost_details["caller_turns"].values()) == 1
    assert len(seen) == 2
