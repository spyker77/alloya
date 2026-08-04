import asyncio

import pytest

from src.handlers.call_helpers.control_plane import PROVIDER_STALLED_LINE, RECONNECT_BRIDGE_LINE

pytestmark = [pytest.mark.e2e, pytest.mark.acksilent]


async def test_an_ack_buys_the_provider_no_immunity(
    seeded_workspace,
    dial_loopback,
    assistant_transcripts,
):
    await dial_loopback(room="e2e-acksilent")

    seen: list[str] = []
    for _ in range(60):
        seen = await assistant_transcripts(seeded_workspace)
        if any(PROVIDER_STALLED_LINE in t for t in seen):
            break
        await asyncio.sleep(1)

    assert any(RECONNECT_BRIDGE_LINE in t for t in seen)
    assert any(PROVIDER_STALLED_LINE in t for t in seen)
