import asyncio

import pytest
from tests.e2e.caller import caller_speech_pcm, speaking_caller
from tests.e2e.fake_yandex import ANSWER, ORDER_TURNS
from tests.e2e.speaking_participant import SAMPLE_RATE, speaking_participant

from src.config import CONFIG

pytestmark = [pytest.mark.e2e, pytest.mark.manualturn]

TRAILING_SILENCE_S = 0.5
SOAK_TURNS = 6
TURN_TIMEOUT_S = 20
REAL_COMPLETE_SPEECH_MS = 3500


async def test_our_own_endpointing_hears_a_real_caller_and_answers(
    seeded_workspace,
    dial_and_await_room,
    call_assistant_transcripts,
    workspace_messages,
    finalized_call,
    provider_shape,
):
    await provider_shape(script="orders")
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
        await say.pcm(caller_speech_pcm(REAL_COMPLETE_SPEECH_MS, SAMPLE_RATE), trailing_silence_s=TRAILING_SILENCE_S)

        seen: list[str] = []
        for _ in range(20):
            seen = await call_assistant_transcripts(seeded_workspace, dispatch_room)
            if any(ANSWER in transcript for transcript in seen):
                break
            await asyncio.sleep(1)

    assert any(ANSWER in transcript for transcript in seen)
    assert any(ORDER_TURNS[0] in message for message in await workspace_messages(seeded_workspace, dispatch_room))

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == dispatch_room)
    assert call.cost_details["caller_audio"]["speech"] >= 1

    reasons = call.cost_details["caller_turns"]
    assert sum(reasons.values()) == 1
    assert sum(call.cost_details["caller_eou_scores"].values()) >= 1
    assert call.cost_details["eou_rung_thresholds"] == list(CONFIG.EOU_RUNG_THRESHOLDS)


async def test_a_long_conversation_records_every_caller_turn_exactly_once(
    seeded_workspace,
    dial_and_await_room,
    call_assistant_transcripts,
    workspace_messages,
    provider_shape,
):
    await provider_shape(script="orders")
    caller_room = "e2e-manual-soak"
    dispatch_room = await dial_and_await_room(room=caller_room)
    assert dispatch_room

    async with speaking_caller(caller_room, "manual-turn-soak") as turn:
        for _turn in range(SOAK_TURNS):
            before = len(await call_assistant_transcripts(seeded_workspace, dispatch_room))
            await turn()
            for _ in range(TURN_TIMEOUT_S):
                if len(await call_assistant_transcripts(seeded_workspace, dispatch_room)) > before:
                    break
                await asyncio.sleep(1)
            assert len(await call_assistant_transcripts(seeded_workspace, dispatch_room)) > before

        messages = await workspace_messages(seeded_workspace, dispatch_room)

    spoken = [utterance for utterance in ORDER_TURNS[:SOAK_TURNS] if any(utterance in m for m in messages)]
    repeated = {u: sum(u in m for m in messages) for u in spoken if sum(u in m for m in messages) > 1}

    assert len(spoken) == SOAK_TURNS
    assert repeated == {}
