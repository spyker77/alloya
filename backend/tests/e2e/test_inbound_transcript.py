import asyncio

import pytest

from src.enums.telephony import EndCallReasonEnum
from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE
from tests.e2e.conftest import await_participant, caller_rooms
from tests.e2e.seed import OPENING_LINE

pytestmark = [pytest.mark.e2e, pytest.mark.telephony]


async def test_silent_inbound_call_triggers_reengagement_nudge(
    seeded_workspace,
    dial_loopback,
    call_assistant_transcripts,
    finalized_call,
):
    before = await caller_rooms()
    await dial_loopback(room="e2e-idle")
    async with asyncio.timeout(10):
        while not (dispatched := await caller_rooms() - before):
            await asyncio.sleep(0.2)
    (room,) = dispatched
    assert await await_participant(room, "alloya-bridge")

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == room)
    lines = await call_assistant_transcripts(seeded_workspace, room)
    assert OPENING_LINE in lines
    assert any(IDLE_REENGAGE_LINE in line for line in lines)
    assert call.end_call_reason == EndCallReasonEnum.SILENCE_TIMEOUT
