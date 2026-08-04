import asyncio

import pytest

from src.handlers.call_helpers.control_plane import PROVIDER_STALLED_LINE, RECONNECT_BRIDGE_LINE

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

    assert any(RECONNECT_BRIDGE_LINE in t for t in seen), (
        f"the caller spoke and the model answered nothing, twice — the response-owed watchdog should have "
        f"escalated to a session reconnect. Reaching a reconnect proves the escalation is real over the whole "
        f"stack: _reconnect_requested alone is inert because the pump only reads it BETWEEN provider events, "
        f"and a stalled session sends none. assistant messages: {seen}"
    )
    assert any(PROVIDER_STALLED_LINE in t for t in seen), (
        f"the reconnected session was just as silent, so the ladder had to reach its last rung and admit the "
        f"fault rather than hold a caller on a line that will never speak again. Without this the caller sits "
        f"in dead air until the silence monitor times out. assistant messages: {seen}"
    )
