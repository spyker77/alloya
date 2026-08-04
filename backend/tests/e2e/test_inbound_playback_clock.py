import asyncio

import pytest

from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.control_plane import IDLE_REENGAGE_LINE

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
    assert greeting is not None and nudge is not None, (
        f"the call did not produce both a greeting and an idle check-in over the real stack. messages: {seen}"
    )

    gap = (nudge[1] - greeting[1]).total_seconds()
    assert gap >= AUDIO_SECONDS + NUDGE_AT - SLACK, (
        f"the idle check-in landed {gap:.1f}s after the answer row was written, while the carrier still had "
        f"~{AUDIO_SECONDS:.0f}s of that answer to play — so at most ~{max(0.0, gap - AUDIO_SECONDS):.1f}s of it "
        f"was real caller silence, not the {NUDGE_AT:.0f}s the ladder requires. The backend streams the whole "
        f"answer into the carrier queue in seconds and writes the row at the END of that send, so a clock "
        f"anchored on SENT runs ~{AUDIO_SECONDS:.0f}s ahead of the caller's ear: the check-in interrupts the "
        f"assistant's own voice, and on a longer answer the same error reaches the {LIMITS.SILENCE_TIMEOUT}s "
        f"hangup and drops a caller who is still listening. Anchored on HEARD the gap must be "
        f"~{AUDIO_SECONDS + NUDGE_AT:.0f}s. messages: {seen}"
    )
