import asyncio

import pytest
from tests.e2e.seed import SPECIALIST_NAME

pytestmark = [pytest.mark.e2e, pytest.mark.reroute]

HANDOFF_LINE = f"Передано специалисту: {SPECIALIST_NAME}"


def _handoff_count(messages: list[str]) -> int:
    return len([m for m in messages if HANDOFF_LINE in m])


async def test_a_waiting_caller_does_not_get_routed_again(seeded_team, dial_loopback, workspace_messages):
    before = _handoff_count(await workspace_messages(seeded_team.workspace_id))
    await dial_loopback(room="e2e-reroute")

    added = 0
    for _ in range(45):
        added = _handoff_count(await workspace_messages(seeded_team.workspace_id)) - before
        if added:
            break
        await asyncio.sleep(1)
    await asyncio.sleep(6)  # let a SECOND swap land if the guard is broken, instead of racing the assertion
    added = _handoff_count(await workspace_messages(seeded_team.workspace_id)) - before

    assert added == 1, (
        f"this call added {added} handoffs (want exactly 1). 0 means it never handed off at all — the tape or "
        f"the dial is broken, not the guard. >1 means target index 0 swapped, so a caller who only says «жду "
        f"специалиста» gets bounced between members."
    )
