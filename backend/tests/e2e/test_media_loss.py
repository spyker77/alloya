import asyncio
import logging

import pytest
from livekit import api
from sqlalchemy import select
from tests.e2e.conftest import await_participant as _await_participant
from tests.e2e.conftest import room_participants as _participants

from src.enums.telephony import CallOutcomeEnum, CallStatusEnum, EndCallReasonEnum
from src.infrastructure.db import db_context
from src.infrastructure.livekit import livekit_api
from src.models.call import Call

logger = logging.getLogger(__name__)

pytestmark = [pytest.mark.e2e, pytest.mark.medialoss]

BRIDGE_IDENTITY = "alloya-bridge"


async def _remove(room: str, identity: str) -> None:
    lk = livekit_api()
    try:
        await lk.room.remove_participant(api.RoomParticipantIdentity(room=room, identity=identity))
    finally:
        await lk.aclose()


async def _await_live_call(workspace_id, room: str, timeout: float = 40.0) -> Call | None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        async with db_context() as db:
            rows = await db.execute(
                select(Call).where(
                    Call.workspace_id == workspace_id,
                    Call.call_sid == room,
                    Call.status == CallStatusEnum.PROCESSING,
                )
            )
            live = rows.scalars().first()
        if live is not None:
            return live
        await asyncio.sleep(0.5)
    return None


async def _caller_identity(room: str) -> str:
    present = await _participants(room)
    logger.warning("participants in %s: %s", room, present)
    return next(identity for identity in present if identity != BRIDGE_IDENTITY)


async def test_losing_the_bridge_is_recorded_as_media_loss_not_as_the_caller_hanging_up(
    seeded_workspace,
    dial_and_await_room,
    finalized_call,
):
    room = await dial_and_await_room(room="e2e-media-loss")
    assert room
    assert await _await_participant(room, BRIDGE_IDENTITY)
    assert await _await_live_call(seeded_workspace, room) is not None

    await _remove(room, BRIDGE_IDENTITY)

    # Pin the verdict to THIS room: an unpinned predicate happily returns a previous test's call.
    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == room)

    assert call.end_call_reason == EndCallReasonEnum.MEDIA_LOST
    # The reason is only half the record: the outcome column used to say the caller never answered.
    assert call.outcome == CallOutcomeEnum.ERROR
    assert "не ответил" not in (call.outcome_summary or "")


async def test_a_caller_who_hangs_up_is_still_recorded_as_a_hangup(
    seeded_workspace,
    dial_and_await_room,
    finalized_call,
):
    room = await dial_and_await_room(room="e2e-media-loss-control")
    assert room
    assert await _await_participant(room, BRIDGE_IDENTITY)
    assert await _await_live_call(seeded_workspace, room) is not None

    await _remove(room, await _caller_identity(room))

    call = await finalized_call(seeded_workspace, lambda c: c.call_sid == room)

    assert call.end_call_reason == EndCallReasonEnum.USER_HANGUP
    assert call.outcome == CallOutcomeEnum.NO_CONNECTION
