import struct
import threading
import time
from dataclasses import dataclass
from functools import partial

import pytest

from src.enums.telephony import AudioSourceEnum
from src.handlers.call_helpers.audio import FRAME_SECONDS, CallRecorder
from src.handlers.call_helpers.constants import AUDIO


def _tone(seconds: float, amplitude: int = 6000) -> bytes:
    # PCM16 mono @ AUDIO.SAMPLE_RATE — alternating sign so it survives the energy/peak maths as real signal.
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
    _, _, duration = recorder.stop_and_get_mp3()
    return duration, wallclock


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

    assert duration == pytest.approx(wallclock, abs=0.25), (
        f"{name}: recorded {duration:.2f}s of a {wallclock:.2f}s call (ratio {duration / wallclock:.3f}) — "
        f"the recording is not a faithful timeline, so «Длительность» and the player will disagree"
    )


def test_recorder_records_the_silence_it_lived_through():
    recorder = CallRecorder()
    recorder.start()
    time.sleep(0.5)  # a connected call where nobody speaks and the carrier delivers nothing

    _, peaks, duration = recorder.stop_and_get_mp3()

    assert duration == pytest.approx(0.5, abs=0.15)
    assert len(peaks) == AUDIO.WAVEFORM_PEAKS


def test_no_received_audio_is_ever_dropped():
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue(AudioSourceEnum.CALLER, _tone(1.0))  # 1s dumped instantly, before the clock has advanced
    time.sleep(0.2)

    _, _, duration = recorder.stop_and_get_mp3()

    assert duration >= 1.0, f"a 1s burst was truncated to {duration:.2f}s — received audio must never be dropped"


def test_recorder_mixes_both_legs_onto_one_timeline_without_doubling_it():
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue(AudioSourceEnum.CALLER, _tone(1.0))
    recorder.enqueue(AudioSourceEnum.OPERATOR, _tone(1.0))

    _, _, duration = recorder.stop_and_get_mp3()

    assert duration == pytest.approx(1.0, abs=0.15)


def test_recording_is_a_real_mp3_with_a_waveform():
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue(AudioSourceEnum.CALLER, _tone(1.0))

    mp3, peaks, duration = recorder.stop_and_get_mp3()

    assert duration >= 1.0
    assert mp3 and mp3[:2] in (b"\xff\xfb", b"\xff\xf3", b"ID")  # a real MP3 frame/ID3 header, not empty bytes
    assert len(peaks) == AUDIO.WAVEFORM_PEAKS


def test_offset_tracks_the_call_timeline():
    recorder = CallRecorder()
    recorder.start()
    recorder.enqueue(AudioSourceEnum.CALLER, _tone(1.0))

    deadline = time.monotonic() + 5.0
    while recorder.get_offset_ms() < 1000 and time.monotonic() < deadline:
        time.sleep(0.01)  # the mixer is a real background thread; wait for it rather than guess
    offset_ms = recorder.get_offset_ms()
    recorder.stop_and_get_mp3()

    assert offset_ms == pytest.approx(1000, abs=60)
