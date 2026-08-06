import math
import struct

from src.handlers.call_helpers.audio import encode_pcm_to_mp3
from src.handlers.call_helpers.constants import AUDIO


def _tone(seconds: float) -> bytes:
    n = int(AUDIO.SAMPLE_RATE * seconds)
    return b"".join(
        struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * t / AUDIO.SAMPLE_RATE))) for t in range(n)
    )


def test_a_recording_survives_the_real_encoder():
    mp3 = encode_pcm_to_mp3(_tone(1.0))

    assert mp3 is not None
    assert mp3[:3] == b"ID3"
    assert len(mp3) > 1000


def test_the_ai_disclosure_is_embedded_in_every_recording():
    mp3 = encode_pcm_to_mp3(_tone(0.5))

    assert mp3 is not None
    assert b"synthetic speech produced by an AI system" in mp3
    assert b"TPE1" in mp3


def test_an_empty_buffer_does_not_crash_the_recorder():
    mp3 = encode_pcm_to_mp3(b"")

    assert mp3 is None or mp3[:3] == b"ID3"
