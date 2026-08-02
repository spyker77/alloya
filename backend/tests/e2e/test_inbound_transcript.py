import asyncio

import pytest
from tests.e2e.fake_yandex import GREETING

from src.handlers.call_helpers.control_plane import IDLE_REENGAGE_LINE

pytestmark = [pytest.mark.e2e, pytest.mark.telephony]


async def test_inbound_call_produces_assistant_transcript(seeded_workspace, dial_loopback, assistant_transcripts):
    await dial_loopback()

    transcripts: list[str] = []
    for _ in range(40):
        transcripts = await assistant_transcripts(seeded_workspace)
        if any(GREETING in t for t in transcripts):
            break
        await asyncio.sleep(1)

    assert any(GREETING in t for t in transcripts), (
        f"inbound call to the seeded assistant produced no assistant transcript containing the greeting — "
        f"the bridge/attach/media-WS/Yandex chain is broken. assistant messages seen: {transcripts}"
    )


async def test_silent_inbound_call_triggers_reengagement_nudge(seeded_workspace, dial_loopback, assistant_transcripts):
    marker = IDLE_REENGAGE_LINE
    await dial_loopback(room="e2e-idle")

    seen: list[str] = []
    for _ in range(40):
        seen = await assistant_transcripts(seeded_workspace)
        if any(marker in t for t in seen):
            break
        await asyncio.sleep(1)

    assert any(marker in t for t in seen), (
        f"silent inbound call produced no re-engagement nudge (marker {marker!r} never appeared) — the "
        f"silence-monitor idle nudge did not fire over the real stack. assistant messages: {seen}"
    )
