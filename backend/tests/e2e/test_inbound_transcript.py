import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.e2e.fake_yandex import GREETING

from src.enums.telephony import EndCallReasonEnum
from src.handlers.call_helpers.control_plane import IDLE_REENGAGE_LINE
from src.infrastructure.db import engine
from src.models.message import Message

pytestmark = [pytest.mark.e2e, pytest.mark.telephony]


async def test_inbound_call_produces_assistant_transcript(seeded_workspace, dial_loopback, assistant_transcripts):
    await dial_loopback()

    transcripts: list[str] = []
    for _ in range(40):
        transcripts = await assistant_transcripts(seeded_workspace)
        if any(GREETING in t for t in transcripts):
            break
        await asyncio.sleep(1)

    assert any(GREETING in t for t in transcripts)


async def test_silent_inbound_call_triggers_reengagement_nudge(
    seeded_workspace,
    dial_and_await_room,
    assistant_transcripts,
    finalized_call,
):
    marker = IDLE_REENGAGE_LINE
    room = await dial_and_await_room(room="e2e-idle")
    assert room

    seen: list[str] = []
    for _ in range(60):
        seen = await assistant_transcripts(seeded_workspace)
        if any(marker in t for t in seen):
            break
        await asyncio.sleep(1)

    assert any(marker in t for t in seen)

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == room)

    async with AsyncSession(engine) as db:
        rows = await db.execute(select(Message.content).where(Message.call_id == call.id))
        own_lines = list(rows.scalars())
    assert any(marker in line for line in own_lines)
    assert call.end_call_reason == EndCallReasonEnum.SILENCE_TIMEOUT
