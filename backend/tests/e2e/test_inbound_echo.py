import asyncio
import logging
import time
from pathlib import Path

import pytest
from tests.e2e.fake_yandex import ANSWER, FOLLOWUP_ANSWER_CHUNKS, ORDER_TURNS
from tests.e2e.speaking_participant import (
    CARRIER_ECHO_DELAY_MS,
    CARRIER_ECHO_GAIN,
    SAMPLE_RATE,
    decode_to_pcm,
    speaking_participant,
)
from tests.e2e.turn_tape import AUDIBLE_RMS, first_audible_at, longest_run_from

from src.config import CONFIG
from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE

pytestmark = [pytest.mark.e2e]
logger = logging.getLogger(__name__)

CHECK_IN_AT_S = LIMITS.SILENCE_TIMEOUT - TIMEOUTS.IDLE_REENGAGE_LEAD
CLIP_SECONDS = 300 * 640 / 2 / SAMPLE_RATE
CLIP_SURVIVAL_SHARE = 0.8
TALK_OVER_AT_S = 2.0
CONFIRM_LAG_S = 3.0
CALLER_PHRASE_S = 3.5
TRAILING_SILENCE_S = 0.5
ANSWER_TIMEOUT_S = 20


def caller_phrase() -> bytes:
    fixture = Path(__file__).parents[1] / "test-audio.mp3"
    return decode_to_pcm(fixture.read_bytes())[: int(SAMPLE_RATE * CALLER_PHRASE_S) * 2]


async def answered(call_assistant_transcripts, workspace_id, call_sid, text: str) -> list[str]:
    seen: list[str] = []
    for _ in range(ANSWER_TIMEOUT_S):
        seen = await call_assistant_transcripts(workspace_id, call_sid)
        if any(text in transcript for transcript in seen):
            return seen
        await asyncio.sleep(1)
    return seen


async def line_settled(line, quiet_for_s: float = 1.5, timeout_s: float = 10.0) -> float:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        now = time.monotonic()
        recent = [t for t, level in line.heard if level >= AUDIBLE_RMS and t >= now - quiet_for_s]
        if not recent and line.heard:
            return now
        await asyncio.sleep(0.1)
    return time.monotonic()


async def check_in_started(line, since: float) -> float:
    deadline = time.monotonic() + CHECK_IN_AT_S + 25
    while time.monotonic() < deadline:
        started = first_audible_at(line.heard, since)
        if started is not None:
            return started
        await asyncio.sleep(0.2)
    raise AssertionError(f"the idle check-in never played: {line.describe()}")


@pytest.mark.echo
async def test_our_check_in_plays_through_its_own_echo_on_the_carrier(
    seeded_workspace,
    dial_and_await_room,
    call_assistant_transcripts,
    workspace_messages,
    finalized_call,
    provider_shape,
    speechkit_shape,
):
    await provider_shape(script="echo", audible=True, audio_ms=1500)
    await speechkit_shape(chunks=300, audio="speech")
    caller_room = "e2e-echo"
    dispatch_room = await dial_and_await_room(room=caller_room)
    assert dispatch_room

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "echo-caller",
        echo_gain=CARRIER_ECHO_GAIN,
        echo_delay_ms=CARRIER_ECHO_DELAY_MS,
    ) as say:
        await asyncio.sleep(5)
        await say.pcm(caller_phrase(), trailing_silence_s=TRAILING_SILENCE_S)
        seen = await answered(call_assistant_transcripts, seeded_workspace, dispatch_room, ANSWER)
        assert any(ANSWER in transcript for transcript in seen)
        turns_before = len(seen)
        quiet_from = await line_settled(say.line)

        started = await check_in_started(say.line, quiet_from)
        await asyncio.sleep(CLIP_SECONDS + 2)
        played = longest_run_from(say.line.heard, started)
        echoed = say.line.echoed_frames
        after = await call_assistant_transcripts(seeded_workspace, dispatch_room)
        logger.info(f"echo tape: check-in played {played:.1f}s of {CLIP_SECONDS:.0f}s, {say.line.describe()}")

    assert echoed > CLIP_SECONDS * 1000 / 20 * CLIP_SURVIVAL_SHARE
    assert played >= CLIP_SECONDS * CLIP_SURVIVAL_SHARE
    assert after[turns_before:] == [IDLE_REENGAGE_LINE]
    assert not any(ORDER_TURNS[1] in message for message in await workspace_messages(seeded_workspace, dispatch_room))

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == dispatch_room)
    assert sum(call.cost_details["caller_turns"].values()) == 1


@pytest.mark.echotalk
async def test_a_caller_who_talks_over_the_check_in_on_the_carrier_is_still_answered(
    seeded_workspace,
    dial_and_await_room,
    call_assistant_transcripts,
    workspace_messages,
    finalized_call,
    provider_shape,
    speechkit_shape,
):
    await provider_shape(script="orders", audible=True, audio_ms=1500)
    await speechkit_shape(chunks=300, audio="speech")
    caller_room = "e2e-echo-talkover"
    dispatch_room = await dial_and_await_room(room=caller_room)
    assert dispatch_room

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "echo-talkover-caller",
        echo_gain=CARRIER_ECHO_GAIN,
        echo_delay_ms=CARRIER_ECHO_DELAY_MS,
    ) as say:
        await asyncio.sleep(5)
        await say.pcm(caller_phrase(), trailing_silence_s=TRAILING_SILENCE_S)
        seen = await answered(call_assistant_transcripts, seeded_workspace, dispatch_room, ANSWER)
        assert any(ANSWER in transcript for transcript in seen)
        quiet_from = await line_settled(say.line)

        started = await check_in_started(say.line, quiet_from)
        await asyncio.sleep(TALK_OVER_AT_S)
        await say.pcm(caller_phrase(), trailing_silence_s=TRAILING_SILENCE_S)
        await asyncio.sleep(CLIP_SECONDS)
        played = longest_run_from(say.line.heard, started)
        logger.info(f"talk-over tape: check-in played {played:.1f}s of {CLIP_SECONDS:.0f}s, {say.line.describe()}")
        followup = "".join(FOLLOWUP_ANSWER_CHUNKS[0])
        seen = await answered(call_assistant_transcripts, seeded_workspace, dispatch_room, followup)
        messages = await workspace_messages(seeded_workspace, dispatch_room)

    assert TALK_OVER_AT_S + CALLER_PHRASE_S <= played <= TALK_OVER_AT_S + CALLER_PHRASE_S + CONFIRM_LAG_S
    assert any(ORDER_TURNS[1] in message for message in messages)
    assert any(followup in transcript for transcript in seen)
    caller_index = next(i for i, message in enumerate(messages) if ORDER_TURNS[1] in message)
    assert any(followup in message for message in messages[caller_index + 1 :])

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == dispatch_room)
    assert sum(call.cost_details["caller_turns"].values()) == 2
