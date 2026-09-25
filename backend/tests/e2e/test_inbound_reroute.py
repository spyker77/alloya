import asyncio

import pytest

from tests.e2e.caller import speaking_caller
from tests.e2e.seed import SPECIALIST_NAME, SPECIALIST_ROSTER_INDEX

pytestmark = [pytest.mark.e2e, pytest.mark.reroute]

HANDOFF_LINE = SPECIALIST_NAME
TURN_TIMEOUT_S = 45
SECOND_SWAP_GRACE_S = 8


def _handoff_count(messages: list[str]) -> int:
    return len([m for m in messages if HANDOFF_LINE in m])


async def test_a_waiting_caller_does_not_get_routed_again(
    seeded_team,
    dial_and_await_room,
    workspace_messages,
    provider_shape,
    classifier_shape,
):
    await provider_shape(script="waiting")
    await classifier_shape(action="route", target_sequence=[SPECIALIST_ROSTER_INDEX, 0])
    caller_room = "e2e-reroute"
    room = await dial_and_await_room(room=caller_room)
    assert room

    async with speaking_caller(caller_room, "reroute-caller") as turn:
        await turn()

        routed = 0
        for _ in range(TURN_TIMEOUT_S):
            routed = _handoff_count(await workspace_messages(seeded_team.workspace_id, room))
            if routed:
                break
            await asyncio.sleep(1)
        assert routed == 1

        await turn()
        await asyncio.sleep(SECOND_SWAP_GRACE_S)
        after_waiting = _handoff_count(await workspace_messages(seeded_team.workspace_id, room))

    assert after_waiting == 1
