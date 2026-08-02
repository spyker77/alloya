import asyncio
import logging

import pytest
from livekit import api
from tests.e2e.conftest import CALLED, CALLER_ROOM_PREFIX, await_participant, room_names
from tests.e2e.seed import seed_escalating_assistant

from src.infrastructure.livekit import livekit_api

logger = logging.getLogger(__name__)

pytestmark = [pytest.mark.e2e, pytest.mark.escalate]

OPERATOR = "+70000000001"  # the loopback trunk's only number, so the operator leg re-enters our own SIP edge
OPERATOR_IDENTITY = f"transfer-{OPERATOR}"  # LiveKitControlClient.transfer_call names the leg it dials in


@pytest.fixture(scope="session")
async def escalating_workspace():
    return await seed_escalating_assistant(CALLED, OPERATOR)


async def _rooms() -> list[str]:
    lk = livekit_api()
    try:
        res = await lk.room.list_rooms(api.ListRoomsRequest())
        return [r.name for r in res.rooms]
    finally:
        await lk.aclose()


async def test_escalated_call_survives_and_bills_the_whole_conversation(
    escalating_workspace,
    dial_loopback,
    loopback_trunk,
    finalized_call,
):
    await dial_loopback()

    call_room = await _await_dispatch_room()
    assert call_room, "the inbound call never reached a dispatch room — the rig never got the call up"
    assert await await_participant(call_room, OPERATOR_IDENTITY), (
        f"operator leg never joined {call_room} — the escalate did not complete, so there is nothing to price"
    )

    rooms = await _rooms()
    logger.warning("rooms mid-escalation: %s", rooms)
    assert rooms, "every room was torn down — the escalate hung up on the caller"

    call = await _await_finalized(finalized_call, escalating_workspace)

    assert call.duration > 0, "a transferred call must still record a duration"
    details = call.cost_details or {}
    leg = details.get("transfer_leg")
    assert leg is not None, "no transfer_leg recorded — the operator leg would be unpriced carrier cost"
    assert leg["to"] == OPERATOR
    assert leg["seconds"] >= 0
    logger.warning("finalized transferred call: duration=%s transfer_leg=%s", call.duration, leg)


async def _await_dispatch_room(timeout: float = 25.0) -> str:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        room = next((r for r in await room_names() if r.startswith(CALLER_ROOM_PREFIX)), None)
        if room:
            return room
        await asyncio.sleep(0.5)
    return ""


async def _await_finalized(finalized_call, workspace_id):
    lk = livekit_api()
    try:  # the humans hang up: drop the room so the bridge leaves and the handler finalizes
        for room in await _rooms():
            await lk.room.delete_room(api.DeleteRoomRequest(room=room))
    finally:
        await lk.aclose()
    # The operator leg is priced from cost_details, which the finalizer commits after the COMPLETED row.
    return await finalized_call(workspace_id, lambda row: (row.cost_details or {}).get("transfer_leg") is not None)
