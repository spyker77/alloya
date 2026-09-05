import asyncio

import pytest

from src.handlers.call_helpers.lines import PROVIDER_STALLED_LINE, RECONNECT_BRIDGE_LINE

pytestmark = [pytest.mark.e2e, pytest.mark.stall]


async def test_a_provider_that_answers_nothing_never_leaves_the_caller_in_silence(
    seeded_workspace,
    dial_loopback,
    assistant_transcripts,
):
    await dial_loopback(room="e2e-stall")

    seen: list[str] = []
    for _ in range(60):
        seen = await assistant_transcripts(seeded_workspace)
        if any(PROVIDER_STALLED_LINE in t for t in seen):
            break
        await asyncio.sleep(1)

    assert any(RECONNECT_BRIDGE_LINE in t for t in seen)
    assert any(PROVIDER_STALLED_LINE in t for t in seen)
