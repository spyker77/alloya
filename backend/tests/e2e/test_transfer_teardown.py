import asyncio
import logging

import pytest
from livekit import api
from tests.e2e.conftest import await_participant as _await_participant
from tests.e2e.conftest import room_participants as _participants

from src.handlers.call_helpers.telephony.livekit_control import LiveKitControlClient
from src.infrastructure.livekit import livekit_api

logger = logging.getLogger(__name__)

pytestmark = [pytest.mark.e2e, pytest.mark.transfer]

ROOM = "transfer-teardown-probe"


async def test_delete_room_drops_the_transferred_sip_leg(dial_loopback, loopback_trunk):
    await dial_loopback(room=ROOM)
    assert await _await_participant(ROOM, "caller"), "loopback caller never joined — rig problem, not a verdict"

    control = LiveKitControlClient()
    assert await control.transfer_call(ROOM, "+70000000001"), "transfer_call did not dispatch the INVITE"

    joined = await _await_participant(ROOM, "transfer-+70000000001")
    before = await _participants(ROOM)
    logger.warning("participants BEFORE delete_room: %s (operator joined=%s)", before, joined)

    await control.terminate_call(ROOM)
    await asyncio.sleep(2.0)  # give the server time to propagate the teardown
    after = await _participants(ROOM)
    logger.warning("participants AFTER delete_room: %s", after)

    # The verdict this whole investigation hangs on, recorded either way.
    assert after == [], (
        f"delete_room LEFT participants behind: {after}. The dial-then-delete transfer may survive after all — "
        "re-read the escalate teardown before changing it."
    )


async def test_remove_participant_is_scoped_to_one_leg(dial_loopback, loopback_trunk):
    room = f"{ROOM}-scoped"
    await dial_loopback(room=room)
    assert await _await_participant(room, "caller"), "loopback caller never joined — rig problem, not a verdict"

    control = LiveKitControlClient()
    assert await control.transfer_call(room, "+70000000001")
    assert await _await_participant(room, "transfer-+70000000001"), "operator never joined"

    lk = livekit_api()
    try:
        await lk.room.remove_participant(api.RoomParticipantIdentity(room=room, identity="transfer-+70000000001"))
        await asyncio.sleep(2.0)
        survivors = await _participants(room)
        logger.warning("participants after remove_participant(one leg): %s", survivors)
        assert "caller" in survivors, f"remove_participant took down more than its target: {survivors}"
        assert "transfer-+70000000001" not in survivors, "the targeted leg was not removed"
    finally:
        await lk.room.delete_room(api.DeleteRoomRequest(room=room))
        await lk.aclose()
        await asyncio.sleep(2.0)


async def test_monitor_mode_keeps_caller_operator_and_bridge_together(dial_loopback, loopback_trunk):
    room = f"{ROOM}-monitor"
    await dial_loopback(room=room)
    assert await _await_participant(room, "caller"), "loopback caller never joined — rig problem, not a verdict"

    control = LiveKitControlClient()
    assert await control.transfer_call(room, "+70000000001")
    assert await _await_participant(room, "transfer-+70000000001"), "operator never joined"

    await asyncio.sleep(3.0)  # the window in which the old code would have deleted the room
    survivors = await _participants(room)
    logger.warning("participants after a transfer with NO delete_room: %s", survivors)
    assert "caller" in survivors and "transfer-+70000000001" in survivors, (
        f"the bridged call did not survive: {survivors}"
    )

    lk = livekit_api()
    try:
        await lk.room.delete_room(api.DeleteRoomRequest(room=room))
    finally:
        await lk.aclose()
