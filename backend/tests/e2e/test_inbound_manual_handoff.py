import asyncio

import pytest

from tests.e2e.caller import speaking_caller
from tests.e2e.seed import SPECIALIST_NAME, SPECIALIST_ROSTER_INDEX

pytestmark = [pytest.mark.e2e, pytest.mark.manualhandoff]

TURN_TIMEOUT_S = 20


async def test_our_own_endpointing_carries_a_caller_all_the_way_through_a_handoff(
    seeded_team,
    dial_and_await_room,
    workspace_messages,
    provider_instructions,
    provider_shape,
    classifier_shape,
):
    await provider_shape(script="1")
    await classifier_shape(action="route", target_index=SPECIALIST_ROSTER_INDEX)
    caller_room = "e2e-manual-handoff"
    room = await dial_and_await_room(room=caller_room)
    assert room

    async with speaking_caller(caller_room, "manual-turn-handoff") as turn:
        await turn()

        seen: list[str] = []
        for _ in range(TURN_TIMEOUT_S):
            seen = await workspace_messages(seeded_team.workspace_id, room)
            if any(SPECIALIST_NAME in message for message in seen):
                break
            await asyncio.sleep(1)

        pushed = await provider_instructions()

    assert any(SPECIALIST_NAME in message for message in seen)
    assert len(set(pushed)) >= 2
