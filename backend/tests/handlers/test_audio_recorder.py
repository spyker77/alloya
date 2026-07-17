import struct
import time

from src.handlers.call_helpers.audio import CallRecorder
from src.handlers.call_helpers.constants import AUDIO


def _tone(seconds: float, amplitude: int = 6000) -> bytes:
    samples = int(AUDIO.SAMPLE_RATE * seconds)
    return b"".join(struct.pack("<h", amplitude if i % 2 else -amplitude) for i in range(samples))


def _drain(recorder: CallRecorder):
    return recorder.stop_and_get_mp3()


def test_recorder_duration_is_the_audio_it_was_fed():
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue_in(_tone(1.0))

    mp3, peaks, duration = _drain(recorder)

    assert duration == 1.0
    assert mp3 and mp3[:2] in (b"\xff\xfb", b"\xff\xf3", b"ID")  # a real MP3 frame/ID3 header, not empty bytes
    assert len(peaks) == AUDIO.WAVEFORM_PEAKS


def test_recorder_mixes_both_legs_onto_one_timeline_without_doubling_it():
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue_in(_tone(1.0))
    recorder.enqueue_out(_tone(1.0))

    _, _, duration = _drain(recorder)

    assert duration == 1.0


def test_recorder_only_records_audio_it_receives():
    recorder = CallRecorder()
    recorder.start()

    _, peaks, duration = _drain(recorder)

    assert duration == 0.0
    assert peaks == []


def test_recorder_offset_tracks_the_audio_written_so_far():
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue_in(_tone(1.0))

    deadline = time.monotonic() + 5.0
    while recorder.get_offset_ms() < 1000 and time.monotonic() < deadline:
        time.sleep(0.01)  # the mixer is a real background thread; wait for it to drain rather than guess
    offset_ms = recorder.get_offset_ms()
    recorder.stop_and_get_mp3()

    assert offset_ms == 1000  # 1.0s of 8kHz PCM16 = 16000 B, and get_offset_ms divides by 16
