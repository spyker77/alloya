import asyncio

import pytest

from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE
from tests.e2e.caller import speaking_caller
from tests.e2e.seed import OPENING_LINE, SPECIALIST_NAME, SPECIALIST_ROSTER_INDEX

pytestmark = [pytest.mark.e2e, pytest.mark.handoff]

HANDOFF_LINE = SPECIALIST_NAME
NUDGE_LINE = IDLE_REENGAGE_LINE
HANDOFF_TIMEOUT_S = 20
NUDGE_TIMEOUT_S = 45


async def _await_messages(workspace_messages, workspace_id, call_sid, predicate) -> list[str]:
    seen: list[str] = []
    for _ in range(NUDGE_TIMEOUT_S):
        seen = await workspace_messages(workspace_id, call_sid)
        if predicate(seen):
            break
        await asyncio.sleep(1)
    return seen


async def test_the_specialist_checks_in_when_the_caller_goes_quiet_after_the_handoff(
    seeded_team,
    dial_and_await_room,
    workspace_messages,
    provider_instructions,
    provider_shape,
    classifier_shape,
):
    await provider_shape(script="1")
    await classifier_shape(action="route", target_index=SPECIALIST_ROSTER_INDEX)
    caller_room = "e2e-idle-handoff"
    room = await dial_and_await_room(room=caller_room)
    assert room

    async with speaking_caller(caller_room, "idle-handoff-caller") as turn:
        await _await_messages(workspace_messages, seeded_team.workspace_id, room, lambda ms: OPENING_LINE in ms)
        assert OPENING_LINE in await workspace_messages(seeded_team.workspace_id, room)
        await turn()
        messages, pushed = [], []
        for _ in range(HANDOFF_TIMEOUT_S):
            messages = await workspace_messages(seeded_team.workspace_id, room)
            pushed = await provider_instructions()
            if any(HANDOFF_LINE in message for message in messages) and any(
                SPECIALIST_NAME in instructions for instructions in pushed
            ):
                break
            await asyncio.sleep(1)
        assert any(HANDOFF_LINE in message for message in messages)
        assert any(SPECIALIST_NAME in instructions for instructions in pushed)
        messages = await _await_messages(
            workspace_messages,
            seeded_team.workspace_id,
            room,
            lambda ms: any(HANDOFF_LINE in m for m in ms) and any(NUDGE_LINE in m for m in ms),
        )

    assert any(HANDOFF_LINE in m for m in messages)
    assert any(NUDGE_LINE in m for m in messages)
