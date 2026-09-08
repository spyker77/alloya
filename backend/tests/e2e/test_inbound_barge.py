import asyncio

import pytest
from tests.e2e.caller import speaking_caller

from src.handlers.call_helpers.response_output import CUT_MARKER

pytestmark = [pytest.mark.e2e, pytest.mark.barge]


async def test_a_barged_in_answer_is_persisted_as_cut_not_as_fully_heard(
    seeded_workspace,
    dial_and_await_room,
    assistant_transcripts,
):
    caller_room = "e2e-barge"
    assert await dial_and_await_room(room=caller_room)

    seen: list[str] = []
    async with speaking_caller(caller_room, "barge-caller") as turn:
        await turn()
        for _ in range(45):
            seen = await assistant_transcripts(seeded_workspace)
            if any(CUT_MARKER in t for t in seen):
                break
            await asyncio.sleep(1)

    assert any(CUT_MARKER in t for t in seen)
