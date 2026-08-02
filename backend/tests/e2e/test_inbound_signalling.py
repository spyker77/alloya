import asyncio

import pytest
from tests.e2e.conftest import CALLER_ROOM_PREFIX

pytestmark = [pytest.mark.e2e, pytest.mark.telephony]


async def test_inbound_invite_creates_dispatch_room(called, dial_loopback, list_rooms):
    await dial_loopback()

    dispatched = ""
    for _ in range(10):  # the individual rule names the room after the CALLER, so match on that, not on `called`
        dispatched = next((r for r in await list_rooms() if r.startswith(CALLER_ROOM_PREFIX)), "")
        if dispatched:
            break
        await asyncio.sleep(1)

    assert dispatched, (
        f"inbound INVITE to {called} created no dispatch room — trunk/dispatch binding is broken "
        f"(exactly the prod regression). rooms seen: {await list_rooms()}"
    )
