import numpy as np

from src.handlers.call_helpers.audio import encode_call_recording, interleave_channels
from src.handlers.call_helpers.constants import AUDIO
from tests.handlers.call_helpers._recording_audio import (
    CALLER_HZ,
    OURS_HZ,
    channel_count,
    decode_channels,
    rms,
    sine,
    tone_level,
)


def test_a_recording_survives_the_real_encoder_as_stereo():
    mp3 = encode_call_recording(sine(1.0, CALLER_HZ, 12000), sine(1.0, OURS_HZ, 12000))

    assert mp3 is not None
    assert mp3[:3] == b"ID3"
    assert channel_count(mp3) == 2


def test_the_ai_disclosure_and_the_channel_layout_are_embedded_in_every_recording():
    mp3 = encode_call_recording(sine(0.5, CALLER_HZ, 12000), bytes(AUDIO.SAMPLE_RATE))

    assert mp3 is not None
    assert b"synthetic speech produced by an AI system" in mp3
    assert b"Left channel: the caller. Right channel: the assistant and, after a transfer, the employee." in mp3
    assert b"TPE1" in mp3


def test_an_empty_call_does_not_crash_the_encoder():
    mp3 = encode_call_recording(b"", b"")

    assert mp3 is None or mp3[:3] == b"ID3"


def test_each_party_keeps_its_own_channel_through_the_encoder():
    left, right = decode_channels(encode_call_recording(sine(1.0, CALLER_HZ, 12000), sine(1.0, OURS_HZ, 12000)))

    assert tone_level(right, CALLER_HZ) < 0.03 * tone_level(left, CALLER_HZ)
    assert tone_level(left, OURS_HZ) < 0.03 * tone_level(right, OURS_HZ)


def test_a_party_that_never_spoke_leaves_its_channel_silent():
    left, right = decode_channels(encode_call_recording(sine(1.0, CALLER_HZ, 12000), bytes(2 * AUDIO.SAMPLE_RATE)))

    assert rms(right) < 0.01 * rms(left)


def test_the_shorter_track_is_padded_with_the_silence_it_lived_through():
    frames = np.frombuffer(
        interleave_channels(sine(0.5, CALLER_HZ, 12000), sine(1.0, OURS_HZ, 12000)),
        dtype=np.int16,
    ).reshape(-1, 2)

    assert frames.shape == (AUDIO.SAMPLE_RATE, 2)
    assert frames[: AUDIO.SAMPLE_RATE // 2, 0].any()
    assert not frames[AUDIO.SAMPLE_RATE // 2 :, 0].any()
    assert frames[:, 1].any()
