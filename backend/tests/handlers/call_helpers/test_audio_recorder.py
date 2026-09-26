import struct
import threading
import time
from dataclasses import dataclass
from functools import partial

import pytest

from src.enums.telephony import AudioSourceEnum
from src.handlers.call_helpers.audio import FRAME_SECONDS, CallRecorder
from src.handlers.call_helpers.constants import AUDIO
from tests.handlers.call_helpers._recording_audio import (
    CALLER_HZ,
    OURS_HZ,
    decode_channels,
    rms,
    seconds,
    sine,
    tone_level,
)


def _tone(seconds: float, amplitude: int = 6000) -> bytes:
    samples = int(AUDIO.SAMPLE_RATE * seconds)
    return b"".join(struct.pack("<h", amplitude if i % 2 else -amplitude) for i in range(samples))


@dataclass(frozen=True)
class Leg:
    speak_seconds: float
    gap_seconds: float
    cycles: int


def _feed(recorder: CallRecorder, leg: Leg, direction: str, stop: threading.Event) -> None:
    source = AudioSourceEnum.CALLER if direction == "in" else AudioSourceEnum.OPERATOR
    enqueue = partial(recorder.enqueue, source)
    frame = _tone(FRAME_SECONDS)
    for _ in range(leg.cycles):
        deadline = time.monotonic()
        for _ in range(int(leg.speak_seconds / FRAME_SECONDS)):
            if stop.is_set():
                return
            enqueue(frame)
            deadline += FRAME_SECONDS
            time.sleep(max(0.0, deadline - time.monotonic()))
        if stop.is_set():
            return
        time.sleep(leg.gap_seconds)


def _run_scenario(legs: dict[str, Leg]) -> tuple[float, float]:
    recorder = CallRecorder()
    stop = threading.Event()
    recorder.start()
    started = time.monotonic()

    feeders = [threading.Thread(target=_feed, args=(recorder, leg, direction, stop)) for direction, leg in legs.items()]
    for f in feeders:
        f.start()
    for f in feeders:
        f.join()

    wallclock = time.monotonic() - started
    return recorder.stop().duration, wallclock


SCENARIOS = {
    "continuous_both": {
        "in": Leg(speak_seconds=1.5, gap_seconds=0.0, cycles=1),
        "out": Leg(speak_seconds=1.5, gap_seconds=0.0, cycles=1),
    },
    "caller_only": {"in": Leg(speak_seconds=1.5, gap_seconds=0.0, cycles=1)},
    "carrier_gap": {"in": Leg(speak_seconds=0.5, gap_seconds=1.0, cycles=2)},
    "turn_taking": {
        "in": Leg(speak_seconds=0.4, gap_seconds=0.4, cycles=2),
        "out": Leg(speak_seconds=0.4, gap_seconds=0.4, cycles=2),
    },
    "trailing_silence": {"in": Leg(speak_seconds=0.5, gap_seconds=1.2, cycles=1)},
}


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_recording_spans_the_call_whatever_the_carrier_delivers(name):
    duration, wallclock = _run_scenario(SCENARIOS[name])

    assert duration == pytest.approx(wallclock, abs=0.25)


def test_recorder_records_the_silence_it_lived_through():
    recorder = CallRecorder()
    recorder.start()
    time.sleep(0.5)

    recording = recorder.stop()

    assert recording.duration == pytest.approx(0.5, abs=0.15)
    assert len(recording.peaks) == AUDIO.WAVEFORM_PEAKS


def test_no_received_audio_is_ever_dropped():
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue(AudioSourceEnum.CALLER, _tone(1.0))
    time.sleep(0.2)

    assert recorder.stop().duration >= 1.0


def test_both_parties_share_one_timeline_without_doubling_it():
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue(AudioSourceEnum.CALLER, _tone(1.0))
    recorder.enqueue(AudioSourceEnum.OPERATOR, _tone(1.0))

    assert recorder.stop().duration == pytest.approx(1.0, abs=0.15)


def test_recording_is_a_real_mp3_with_a_waveform():
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue(AudioSourceEnum.CALLER, _tone(1.0))

    recording = recorder.stop()

    assert recording.duration >= 1.0
    assert recording.mp3 and recording.mp3[:2] in (b"\xff\xfb", b"\xff\xf3", b"ID")
    assert len(recording.peaks) == AUDIO.WAVEFORM_PEAKS


def test_offset_tracks_the_call_timeline():
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue(AudioSourceEnum.CALLER, _tone(1.0))

    deadline = time.monotonic() + 5.0
    while recorder.get_offset_ms() < 1000 and time.monotonic() < deadline:
        time.sleep(0.01)
    offset_ms = recorder.get_offset_ms()
    recorder.stop()

    assert offset_ms == pytest.approx(1000, abs=60)


@pytest.mark.parametrize("ours", [AudioSourceEnum.ASSISTANT, AudioSourceEnum.OPERATOR])
def test_each_party_lands_on_its_own_channel_even_when_they_talk_over_each_other(ours):
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue(AudioSourceEnum.CALLER, sine(1.0, CALLER_HZ, 12000))
    recorder.enqueue(ours, sine(1.0, OURS_HZ, 12000))

    left, right = decode_channels(recorder.stop().mp3)

    assert tone_level(left, CALLER_HZ) > 30 * tone_level(right, CALLER_HZ)
    assert tone_level(right, OURS_HZ) > 30 * tone_level(left, OURS_HZ)


def test_a_turn_stays_on_the_timeline_where_it_was_spoken():
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue(AudioSourceEnum.CALLER, sine(0.5, CALLER_HZ, 12000))
    time.sleep(1.0)
    recorder.enqueue(AudioSourceEnum.ASSISTANT, sine(0.5, OURS_HZ, 12000))
    time.sleep(0.6)

    left, right = decode_channels(recorder.stop().mp3)

    assert rms(seconds(left, 0.05, 0.45)) > 50 * rms(seconds(left, 0.65, 1.5))
    assert rms(seconds(right, 0.0, 0.9)) < 0.02 * rms(seconds(right, 1.1, 1.4))


def test_the_waveform_draws_both_parties_where_they_spoke():
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue(AudioSourceEnum.CALLER, sine(0.5, CALLER_HZ, 12000))
    time.sleep(1.0)
    recorder.enqueue(AudioSourceEnum.ASSISTANT, sine(0.5, OURS_HZ, 12000))
    time.sleep(0.6)

    recording = recorder.stop()
    per_second = len(recording.peaks) / recording.duration
    caller_turn, silence, our_turn = (
        recording.peaks[int(start * per_second) : int(end * per_second)]
        for start, end in ((0.1, 0.4), (0.65, 0.9), (1.1, 1.4))
    )

    assert min(caller_turn) > 0.5
    assert min(our_turn) > 0.5
    assert max(silence) < 0.05
