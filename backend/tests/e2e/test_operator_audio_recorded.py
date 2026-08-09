import logging

import pytest
from tests.e2e.conftest import await_participant
from tests.e2e.speaking_participant import decode_to_pcm, speaking_participant, tone_energy_ratio

from src.config import CONFIG
from src.infrastructure.storage import get_file

logger = logging.getLogger(__name__)

pytestmark = [pytest.mark.e2e, pytest.mark.recording]

OPERATOR_IDENTITY = "operator-under-test"
OPERATOR_TONE_HZ = 1777
OPERATOR_SPEECH_SECONDS = 6.0
OPERATOR_TONE_MIN_RATIO = 0.10


async def test_a_second_participants_voice_reaches_the_recording(
    seeded_recording_workspace,
    dial_and_await_room,
    loopback_trunk,
    finalized_call,
):
    room = await dial_and_await_room(room="e2e-operator")
    assert room, "the inbound call never opened a new dispatch room — rig problem, not a verdict"

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        room,
        OPERATOR_IDENTITY,
    ) as say:
        assert await await_participant(room, OPERATOR_IDENTITY), "the speaking participant never joined"
        await say(OPERATOR_SPEECH_SECONDS, OPERATOR_TONE_HZ)

    call = await finalized_call(
        seeded_recording_workspace,
        lambda row: row.call_sid == room and row.recording_key is not None,
    )
    assert call.call_sid == room, f"waited for the recording of {room} but got {call.call_sid}"

    ratio = tone_energy_ratio(decode_to_pcm(await get_file(call.recording_key)), OPERATOR_TONE_HZ)
    logger.warning("OPERATOR AUDIO: room=%s recording=%.2fs tone_ratio=%.4f", room, call.recording_duration, ratio)

    assert ratio > OPERATOR_TONE_MIN_RATIO, (
        f"no {OPERATOR_TONE_HZ}Hz energy in the tape (ratio {ratio:.4f}) — the second participant spoke for "
        f"{OPERATOR_SPEECH_SECONDS:.0f}s and none of it was recorded"
    )
