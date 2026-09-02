import asyncio
from pathlib import Path

import pytest
from tests.e2e.fake_yandex import ANSWER, ORDER_TURNS
from tests.e2e.speaking_participant import SAMPLE_RATE, decode_to_pcm, speaking_participant, speech_like_pcm

from src.config import CONFIG

pytestmark = [pytest.mark.e2e, pytest.mark.manualturn]

CALLER_SPEECH_MS = 1200
TRAILING_SILENCE_S = 0.5
SOAK_TURNS = 6
TURN_TIMEOUT_S = 20
REAL_COMPLETE_SPEECH_S = 3.5


def real_complete_speech_pcm() -> bytes:
    """A real spoken phrase; Smart Turn is semantic, so a synthetic harmonic is not an endpoint oracle."""
    fixture = Path(__file__).parents[1] / "test-audio.mp3"
    return decode_to_pcm(fixture.read_bytes())[: int(SAMPLE_RATE * REAL_COMPLETE_SPEECH_S) * 2]


async def test_our_own_endpointing_hears_a_real_caller_and_answers(
    seeded_workspace,
    dial_and_await_room,
    assistant_transcripts,
    workspace_messages,
    finalized_call,
):
    caller_room = "e2e-manual"
    dispatch_room = await dial_and_await_room(room=caller_room)
    assert dispatch_room

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "manual-turn-caller",
    ) as say:
        await asyncio.sleep(5)
        await say.pcm(real_complete_speech_pcm(), trailing_silence_s=TRAILING_SILENCE_S)

        seen: list[str] = []
        for _ in range(20):
            seen = await assistant_transcripts(seeded_workspace)
            if any(ANSWER in transcript for transcript in seen):
                break
            await asyncio.sleep(1)

    assert any(ANSWER in transcript for transcript in seen)
    assert any(ORDER_TURNS[0] in message for message in await workspace_messages(seeded_workspace))

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == dispatch_room)
    assert call.cost_details["caller_audio"]["speech"] >= 1

    reasons = call.cost_details["caller_turns"]
    assert sum(reasons.values()) == 1
    assert sum(call.cost_details["caller_eou_scores"].values()) >= 1
    assert call.cost_details["eou_rung_thresholds"] == list(CONFIG.EOU_RUNG_THRESHOLDS)


async def test_a_long_conversation_records_every_caller_turn_exactly_once(
    seeded_workspace,
    dial_and_await_room,
    assistant_transcripts,
    workspace_messages,
):
    caller_room = "e2e-manual-soak"
    assert await dial_and_await_room(room=caller_room)

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "manual-turn-soak",
    ) as say:
        await asyncio.sleep(5)
        for _turn in range(SOAK_TURNS):
            before = len(await assistant_transcripts(seeded_workspace))
            await say.pcm(speech_like_pcm(CALLER_SPEECH_MS), trailing_silence_s=TRAILING_SILENCE_S)
            for _ in range(TURN_TIMEOUT_S):
                if len(await assistant_transcripts(seeded_workspace)) > before:
                    break
                await asyncio.sleep(1)
            assert len(await assistant_transcripts(seeded_workspace)) > before

        messages = await workspace_messages(seeded_workspace)

    spoken = [utterance for utterance in ORDER_TURNS[:SOAK_TURNS] if any(utterance in m for m in messages)]
    repeated = {u: sum(u in m for m in messages) for u in spoken if sum(u in m for m in messages) > 1}

    assert len(spoken) == SOAK_TURNS
    assert repeated == {}
