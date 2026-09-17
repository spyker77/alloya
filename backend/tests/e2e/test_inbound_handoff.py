import asyncio

import pytest
from tests.e2e.caller import speaking_caller
from tests.e2e.seed import SPECIALIST_NAME, SPECIALIST_ROSTER_INDEX

from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE

pytestmark = [pytest.mark.e2e, pytest.mark.handoff]

HANDOFF_LINE = SPECIALIST_NAME
NUDGE_LINE = IDLE_REENGAGE_LINE
TURN_TIMEOUT_S = 45


async def _await_messages(workspace_messages, workspace_id, call_sid, predicate) -> list[str]:
    seen: list[str] = []
    for _ in range(TURN_TIMEOUT_S):
        seen = await workspace_messages(workspace_id, call_sid)
        if predicate(seen):
            break
        await asyncio.sleep(1)
    return seen


async def test_a_speaking_caller_is_handed_off_to_the_specialist(
    seeded_team,
    dial_and_await_room,
    workspace_messages,
    provider_shape,
    classifier_shape,
):
    await provider_shape(script="1")
    await classifier_shape(action="route", target_index=SPECIALIST_ROSTER_INDEX)
    caller_room = "e2e-handoff"
    room = await dial_and_await_room(room=caller_room)
    assert room

    async with speaking_caller(caller_room, "handoff-caller") as turn:
        await turn()
        messages = await _await_messages(
            workspace_messages,
            seeded_team.workspace_id,
            room,
            lambda ms: any(HANDOFF_LINE in m for m in ms),
        )

    assert any(HANDOFF_LINE in m for m in messages)


async def test_the_specialist_checks_in_when_the_caller_goes_quiet_after_the_handoff(
    seeded_team,
    dial_and_await_room,
    workspace_messages,
    provider_shape,
    classifier_shape,
):
    await provider_shape(script="1")
    await classifier_shape(action="route", target_index=SPECIALIST_ROSTER_INDEX)
    caller_room = "e2e-idle-handoff"
    room = await dial_and_await_room(room=caller_room)
    assert room

    async with speaking_caller(caller_room, "idle-handoff-caller") as turn:
        await turn()
        messages = await _await_messages(
            workspace_messages,
            seeded_team.workspace_id,
            room,
            lambda ms: any(HANDOFF_LINE in m for m in ms) and any(NUDGE_LINE in m for m in ms),
        )

    assert any(HANDOFF_LINE in m for m in messages)
    assert any(NUDGE_LINE in m for m in messages)
