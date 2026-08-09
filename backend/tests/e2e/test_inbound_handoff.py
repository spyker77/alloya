import asyncio

import pytest
from tests.e2e.seed import SPECIALIST_NAME

from src.handlers.call_helpers.control_plane import IDLE_REENGAGE_LINE

pytestmark = [pytest.mark.e2e, pytest.mark.handoff]

HANDOFF_LINE = SPECIALIST_NAME
NUDGE_LINE = IDLE_REENGAGE_LINE


async def _poll_messages(workspace_messages, workspace_id, predicate, tries: int = 45) -> list[str]:
    messages: list[str] = []
    for _ in range(tries):
        messages = await workspace_messages(workspace_id)
        if predicate(messages):
            break
        await asyncio.sleep(1)
    return messages


async def test_inbound_call_hands_off_to_the_specialist(seeded_team, dial_loopback, workspace_messages):
    await dial_loopback(room="e2e-handoff")

    messages = await _poll_messages(
        workspace_messages,
        seeded_team.workspace_id,
        lambda ms: any(HANDOFF_LINE in m for m in ms),
    )

    assert any(HANDOFF_LINE in m for m in messages)


async def test_specialist_reengages_after_handoff(seeded_team, dial_loopback, workspace_messages):
    await dial_loopback(room="e2e-idle-handoff")

    messages = await _poll_messages(
        workspace_messages,
        seeded_team.workspace_id,
        lambda ms: any(HANDOFF_LINE in m for m in ms) and any(NUDGE_LINE in m for m in ms),
    )

    assert any(HANDOFF_LINE in m for m in messages)
    assert any(NUDGE_LINE in m for m in messages)
