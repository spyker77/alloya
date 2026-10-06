import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.telephony import EndCallReasonEnum
from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE
from src.infrastructure.db import engine
from src.models.message import Message
from tests.e2e.conftest import await_participant, caller_rooms
from tests.e2e.fake_yandex import GREETING

pytestmark = [pytest.mark.e2e, pytest.mark.telephony]

DISPATCH_TIMEOUT_SECONDS = 10


async def test_silent_inbound_call_triggers_reengagement_nudge(
    seeded_workspace,
    dial_loopback,
    call_assistant_transcripts,
    finalized_call,
):
    marker = IDLE_REENGAGE_LINE
    before = await caller_rooms()
    await dial_loopback(room="e2e-idle")
    dispatched = set()
    async with asyncio.timeout(DISPATCH_TIMEOUT_SECONDS):
        while not dispatched:
            dispatched = await caller_rooms() - before
            if not dispatched:
                await asyncio.sleep(1)
    assert len(dispatched) == 1, dispatched
    room = dispatched.pop()
    assert await await_participant(room, "alloya-bridge")

    for _ in range(40):
        greeting = await call_assistant_transcripts(seeded_workspace, room)
        if any(GREETING in line for line in greeting):
            break
        await asyncio.sleep(1)
    assert any(GREETING in line for line in greeting)
    seen: list[str] = []
    for _ in range(60):
        seen = await call_assistant_transcripts(seeded_workspace, room)
        if any(marker in t for t in seen):
            break
        await asyncio.sleep(1)

    assert any(marker in t for t in seen)

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == room)

    async with AsyncSession(engine) as db:
        rows = await db.execute(select(Message.content).where(Message.call_id == call.id))
        own_lines = list(rows.scalars())
    assert any(marker in line for line in own_lines)
    assert any(GREETING in line for line in own_lines)
    assert call.end_call_reason == EndCallReasonEnum.SILENCE_TIMEOUT
