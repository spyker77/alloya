import asyncio

import pytest

from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE

pytestmark = [pytest.mark.e2e, pytest.mark.playback]

AUDIO_SECONDS = 30.0
NUDGE_AT = LIMITS.SILENCE_TIMEOUT - TIMEOUTS.IDLE_REENGAGE_LEAD
SLACK = 6.0


async def test_the_idle_check_in_waits_for_what_the_caller_HEARD_not_for_what_we_sent(
    seeded_workspace,
    dial_and_await_room,
    assistant_timeline,
    provider_shape,
):
    await provider_shape(audio_ms=int(AUDIO_SECONDS * 1000))
    room = await dial_and_await_room(room="e2e-playback")
    assert room

    seen: list[tuple[str, object]] = []
    for _ in range(70):
        seen = await assistant_timeline(seeded_workspace, room)
        if any(IDLE_REENGAGE_LINE in c for c, _ in seen):
            break
        await asyncio.sleep(1)

    greeting = next(((c, t) for c, t in seen if IDLE_REENGAGE_LINE not in c), None)
    nudge = next(((c, t) for c, t in seen if IDLE_REENGAGE_LINE in c), None)
    assert greeting is not None and nudge is not None

    gap = (nudge[1] - greeting[1]).total_seconds()
    assert gap >= AUDIO_SECONDS + NUDGE_AT - SLACK
