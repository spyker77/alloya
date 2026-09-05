import asyncio

import pytest

from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE

pytestmark = [pytest.mark.e2e, pytest.mark.playback]

AUDIO_SECONDS = 30.0  # FAKE_YANDEX_AUDIO_MS=30000, set by `make e2e-playback`
NUDGE_AT = LIMITS.SILENCE_TIMEOUT - TIMEOUTS.IDLE_REENGAGE_LEAD
SLACK = 6.0


async def test_the_idle_check_in_waits_for_what_the_caller_HEARD_not_for_what_we_sent(
    seeded_workspace,
    dial_loopback,
    assistant_timeline,
):
    await dial_loopback(room="e2e-playback")

    seen: list[tuple[str, object]] = []
    for _ in range(70):
        seen = await assistant_timeline(seeded_workspace)
        if any(IDLE_REENGAGE_LINE in c for c, _ in seen):
            break
        await asyncio.sleep(1)

    greeting = next(((c, t) for c, t in seen if IDLE_REENGAGE_LINE not in c), None)
    nudge = next(((c, t) for c, t in seen if IDLE_REENGAGE_LINE in c), None)
    assert greeting is not None and nudge is not None

    gap = (nudge[1] - greeting[1]).total_seconds()
    assert gap >= AUDIO_SECONDS + NUDGE_AT - SLACK
