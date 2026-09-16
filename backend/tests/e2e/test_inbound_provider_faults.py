import asyncio
import logging

import pytest

from src.handlers.call_helpers.lines import PROVIDER_STALLED_LINE, RECONNECT_BRIDGE_LINE

pytestmark = [pytest.mark.e2e]
logger = logging.getLogger(__name__)

STALLED_LINE_TIMEOUT_S = 60


@pytest.mark.parametrize(
    "fault",
    [
        pytest.param("silent", id="silent", marks=pytest.mark.stall),
        pytest.param("ack_then_silent", id="ack-then-silent", marks=pytest.mark.acksilent),
    ],
)
async def test_a_provider_that_goes_quiet_never_leaves_the_caller_in_silence(
    fault,
    seeded_workspace,
    dial_and_await_room,
    call_assistant_transcripts,
    provider_shape,
):
    await provider_shape(fault=fault, script="1")
    room = await dial_and_await_room(room=f"e2e-{fault.replace('_', '-')}")
    assert room

    seen: list[str] = []
    for _ in range(STALLED_LINE_TIMEOUT_S):
        seen = await call_assistant_transcripts(seeded_workspace, room)
        if any(PROVIDER_STALLED_LINE in t for t in seen):
            break
        await asyncio.sleep(1)
    logger.info(f"stall tape: fault={fault} room={room} assistant said {seen!r}")

    assert any(RECONNECT_BRIDGE_LINE in t for t in seen)
    assert any(PROVIDER_STALLED_LINE in t for t in seen)
