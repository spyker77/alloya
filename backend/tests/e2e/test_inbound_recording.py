import logging

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.ai.models import SYNTHESIS_MODEL
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import SpeakerEnum
from src.infrastructure.db import engine
from src.infrastructure.storage import get_file
from src.models.cost_event import CostEvent
from src.models.message import Message
from tests.e2e.seed import OPENING_LINE
from tests.e2e.speaking_participant import recording_channels

pytestmark = [pytest.mark.e2e, pytest.mark.recording]

logger = logging.getLogger(__name__)


async def test_recording_enabled_call_records_the_whole_call_and_bills_it(
    seeded_recording_workspace,
    dial_and_await_room,
    finalized_call,
):
    room = await dial_and_await_room(room="e2e-recording")
    assert room
    call = await finalized_call(
        seeded_recording_workspace,
        lambda row: row.call_sid == room and row.recording_key is not None,
    )

    assert call.recording_key == f"recordings/{call.id}.mp3"
    assert call.recording_peaks
    stored = await get_file(call.recording_key)
    assert stored and stored[:2] in (b"\xff\xfb", b"\xff\xf3", b"ID")
    assert recording_channels(stored) == 2

    wallclock = (call.ended_at - call.started_at).total_seconds()
    ratio = call.recording_duration / wallclock
    logger.info(
        "RECORDING MEASUREMENT: recording=%.2fs wallclock=%.2fs ratio=%.3f billed_duration=%ds",
        call.recording_duration,
        wallclock,
        ratio,
        call.duration,
    )

    assert ratio == pytest.approx(1.0, abs=0.1)
    assert call.duration == int(wallclock)
    assert "usage" not in (call.cost_details or {})
    async with AsyncSession(engine) as db:
        costs = list(await db.scalars(select(CostEvent).where(CostEvent.call_id == call.id)))
        messages = (await db.execute(select(Message.speaker, Message.content).where(Message.call_id == call.id))).all()
    assert (SpeakerEnum.ASSISTANT, OPENING_LINE) in messages
    assert not any(speaker is SpeakerEnum.CALLER for speaker, _ in messages)
    sources = {cost.source for cost in costs if (cost.detail or {}).get("cost_known") is True}
    assert SYNTHESIS_MODEL in sources
    assert not any(cost.category == CostCategoryEnum.REALTIME_TOKENS for cost in costs)
