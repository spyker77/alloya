import logging

import pytest

from src.infrastructure.storage import get_file

pytestmark = [pytest.mark.e2e, pytest.mark.recording]

logger = logging.getLogger(__name__)


async def test_recording_enabled_call_records_the_whole_call_and_bills_it(
    seeded_recording_workspace,
    dial_and_await_room,
    finalized_call,
):
    room = await dial_and_await_room(room="e2e-recording")
    assert room, "the inbound call never opened a new dispatch room — rig problem, not a verdict"
    call = await finalized_call(
        seeded_recording_workspace,
        lambda row: row.call_sid == room and row.recording_key is not None,
    )

    assert call.recording_key == f"recordings/{call.id}.mp3"
    assert call.recording_peaks
    stored = await get_file(call.recording_key)
    assert stored and stored[:2] in (b"\xff\xfb", b"\xff\xf3", b"ID")  # a real mp3 reached the bucket, not 0 bytes

    wallclock = (call.ended_at - call.started_at).total_seconds()
    ratio = call.recording_duration / wallclock
    logger.info(
        "RECORDING MEASUREMENT: recording=%.2fs wallclock=%.2fs ratio=%.3f billed_duration=%ds",
        call.recording_duration,
        wallclock,
        ratio,
        call.duration,
    )

    assert ratio == pytest.approx(1.0, abs=0.1), (
        f"recording {call.recording_duration:.2f}s vs call {wallclock:.2f}s (ratio {ratio:.3f}) — «Длительность» "
        f"and the player disagree, which is the dispute the recording is supposed to settle"
    )
    assert call.duration == int(wallclock)  # billed on the call, never on the artifact
