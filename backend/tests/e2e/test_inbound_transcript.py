import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.telephony import EndCallReasonEnum
from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE
from src.infrastructure.db import engine
from src.models.message import Message
from tests.e2e.fake_yandex import GREETING

pytestmark = [pytest.mark.e2e, pytest.mark.telephony]


async def test_silent_inbound_call_triggers_reengagement_nudge(
    seeded_workspace,
    dial_and_await_room,
    call_assistant_transcripts,
    finalized_call,
):
    marker = IDLE_REENGAGE_LINE
    room = await dial_and_await_room(room="e2e-idle")
    assert room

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
