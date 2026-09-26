import logging

import pytest

from src.config import CONFIG
from src.infrastructure.storage import get_file
from tests.e2e.conftest import await_participant
from tests.e2e.speaking_participant import SAMPLE_RATE, decode_channel_to_pcm, speaking_participant, tone_energy_ratio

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
    assert room

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        room,
        OPERATOR_IDENTITY,
    ) as say:
        assert await await_participant(room, OPERATOR_IDENTITY)
        await say(OPERATOR_SPEECH_SECONDS, OPERATOR_TONE_HZ)

    call = await finalized_call(
        seeded_recording_workspace,
        lambda row: row.call_sid == room and row.recording_key is not None,
    )
    assert call.call_sid == room

    recording = await get_file(call.recording_key)
    ours = tone_energy_ratio(decode_channel_to_pcm(recording, 1, SAMPLE_RATE), OPERATOR_TONE_HZ)
    caller = tone_energy_ratio(decode_channel_to_pcm(recording, 0, SAMPLE_RATE), OPERATOR_TONE_HZ)
    logger.warning(
        "OPERATOR AUDIO: room=%s recording=%.2fs our_side_tone_ratio=%.4f caller_side_tone_ratio=%.4f",
        room,
        call.recording_duration,
        ours,
        caller,
    )

    assert ours > OPERATOR_TONE_MIN_RATIO
