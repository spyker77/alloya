import asyncio

import pytest
from tests.e2e.seed import SPECIALIST_NAME
from tests.e2e.speaking_participant import speaking_participant, speech_like_pcm

from src.config import CONFIG

pytestmark = [pytest.mark.e2e, pytest.mark.manualhandoff]

CALLER_SPEECH_MS = 1200
TRAILING_SILENCE_S = 0.5
TURN_TIMEOUT_S = 20


async def test_our_own_endpointing_carries_a_caller_all_the_way_through_a_handoff(
    seeded_team,
    dial_and_await_room,
    workspace_messages,
    provider_instructions,
):
    caller_room = "e2e-manual-handoff"
    assert await dial_and_await_room(room=caller_room)

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "manual-turn-handoff",
    ) as say:
        await asyncio.sleep(5)
        await say.pcm(speech_like_pcm(CALLER_SPEECH_MS), trailing_silence_s=TRAILING_SILENCE_S)

        seen: list[str] = []
        for _ in range(TURN_TIMEOUT_S):
            seen = await workspace_messages(seeded_team.workspace_id)
            if any(SPECIALIST_NAME in message for message in seen):
                break
            await asyncio.sleep(1)

        pushed = await provider_instructions()

    assert any(SPECIALIST_NAME in message for message in seen)
    assert len(set(pushed)) >= 2
