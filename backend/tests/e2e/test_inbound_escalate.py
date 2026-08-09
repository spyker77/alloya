import asyncio
import logging

import pytest
from livekit import api
from sqlalchemy import select
from tests.e2e.conftest import CALLED, await_participant, room_names
from tests.e2e.seed import seed_escalating_assistant

from src.enums.telephony import CallStatusEnum
from src.handlers.call_helpers.constants import LIMITS
from src.infrastructure.db import db_context
from src.infrastructure.livekit import livekit_api
from src.models.call import Call
from src.models.call_session import CallSession
from src.services.call_session import HEARTBEAT_INTERVAL_SECONDS

logger = logging.getLogger(__name__)


pytestmark = [pytest.mark.e2e, pytest.mark.escalate]

OPERATOR = "+70000000001"  # the loopback trunk's only number, so the operator leg re-enters our own SIP edge
OPERATOR_IDENTITY = f"transfer-{OPERATOR}"  # LiveKitControlClient.transfer_call names the leg it dials in
OPERATOR_HANGUP_GRACE_SECONDS = 60.0


@pytest.fixture(scope="session")
async def escalating_workspace():
    return await seed_escalating_assistant(CALLED, OPERATOR)


async def test_escalated_call_survives_and_bills_the_whole_conversation(
    escalating_workspace,
    dial_and_await_room,
    loopback_trunk,
    finalized_call,
):
    call_room = await dial_and_await_room()
    assert call_room, "the inbound call never reached a dispatch room — the rig never got the call up"
    assert await await_participant(call_room, OPERATOR_IDENTITY), (
        f"operator leg never joined {call_room} — the escalate did not complete, so there is nothing to price"
    )

    rooms = await room_names()
    logger.warning("rooms mid-escalation: %s", rooms)
    assert rooms, "every room was torn down — the escalate hung up on the caller"

    live = await _live_call(escalating_workspace, call_room)
    assert live is not None, "no PROCESSING call while the operator is on the line"
    before = await _session_heartbeat(live.id)
    assert before is not None, "the escalated call has no session row to keep alive"

    await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS + 5)

    after = await _session_heartbeat(live.id)
    assert after > before, "the heartbeat stopped in monitor mode — the reaper will terminalize this live call"
    async with db_context() as db:
        still = (await db.execute(select(Call).where(Call.id == live.id))).scalar_one()
    assert still.status == CallStatusEnum.PROCESSING, "the call was terminalized while it was still in progress"

    call = await _await_finalized(finalized_call, escalating_workspace, call_room)

    assert call.duration > 0, "a transferred call must still record a duration"
    details = call.cost_details or {}
    leg = details.get("transfer_leg")
    assert leg is not None, "no transfer_leg recorded — the operator leg would be unpriced carrier cost"
    assert leg["to"] == OPERATOR
    assert leg["seconds"] >= 0

    assert leg["at_ms"] is not None, "no transfer offset recorded — the UI cannot place the handover marker"
    assert 0 < leg["at_ms"] <= call.recording_duration * 1000, (
        f"transfer marker at {leg['at_ms']}ms falls outside the {call.recording_duration:.1f}s recording"
    )
    assert call.duration < LIMITS.MAX_CALL_LENGTH, (
        "the call ran to the max-duration failsafe — the operator hung up and nothing ended the call, so the "
        "caller was left holding a dead line, billed"
    )
    assert leg["seconds"] < OPERATOR_HANGUP_GRACE_SECONDS, (
        f"operator leg billed {leg['seconds']}s after a hangup that ended it — dead air booked as carrier cost"
    )
    logger.warning("finalized transferred call: duration=%s transfer_leg=%s", call.duration, leg)


async def _await_finalized(finalized_call, workspace_id, call_room):
    lk = livekit_api()
    try:  # ONLY the operator hangs up; the caller keeps holding the line, as a real caller would
        await lk.room.remove_participant(api.RoomParticipantIdentity(room=call_room, identity=OPERATOR_IDENTITY))
    finally:
        await lk.aclose()
    # transfer_leg lands on the COMPLETED row before the recording finishes encoding, so wait for both.
    return await finalized_call(
        workspace_id,
        lambda row: (
            row.call_sid == call_room
            and (row.cost_details or {}).get("transfer_leg") is not None
            and row.recording_duration is not None
        ),
        timeout=OPERATOR_HANGUP_GRACE_SECONDS,
    )


async def _live_call(workspace_id, call_room):
    async with db_context() as db:
        rows = await db.execute(
            select(Call).where(
                Call.workspace_id == workspace_id,
                Call.status == CallStatusEnum.PROCESSING,
                Call.call_sid == call_room,
            )
        )
        return rows.scalars().first()


async def _session_heartbeat(call_id):
    async with db_context() as db:
        row = (
            (
                await db.execute(
                    select(CallSession).where(CallSession.call_id == call_id).order_by(CallSession.created_at)
                )
            )
            .scalars()
            .first()
        )
    return row.last_heartbeat_at if row else None
