import numpy as np
import pytest

from src.config import CONFIG
from src.handlers.call_helpers.audio_echo import (
    FAR_END_LATE_S,
    FRAME_S,
    EchoCanceller,
    FarEndReference,
    build_echo_canceller,
)
from src.handlers.call_helpers.constants import AUDIO
from tests.e2e.audio import INJECTED_VOICE_HZ, speech_like_pcm

RATE = AUDIO.SAMPLE_RATE
FRAME = RATE * 20 // 1000


class Dial:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def frames(n: int) -> list[bytes]:
    return [bytes([i]) * (FRAME * 2) for i in range(1, n + 1)]


def test_far_end_frames_come_back_in_playout_order_at_their_scheduled_time():
    dial = Dial()
    reference = FarEndReference(clock=dial)
    first, second, third = frames(3)
    reference.record(first + second + third, plays_in_s=0.3)

    assert reference.frame_at(dial.now) == reference.silence
    assert reference.frame_at(dial.now + 0.3) == first
    assert reference.frame_at(dial.now + 0.3 + FRAME_S) == second
    assert reference.frame_at(dial.now + 0.3 + 2 * FRAME_S) == third
    assert reference.frame_at(dial.now + 0.3 + 3 * FRAME_S) == reference.silence


def test_frames_captured_back_to_back_play_contiguously_even_when_the_queue_reading_lags():
    dial = Dial()
    reference = FarEndReference(clock=dial)
    first, second = frames(2)
    reference.record(first, plays_in_s=0.2)
    reference.record(second, plays_in_s=0.2)

    assert reference.frame_at(dial.now + 0.2) == first
    assert reference.frame_at(dial.now + 0.2 + FRAME_S) == second


def test_a_cleared_backlog_never_returns_as_reference():
    dial = Dial()
    reference = FarEndReference(clock=dial)
    reference.record(b"".join(frames(5)), plays_in_s=0.1)
    reference.clear()

    assert reference.frame_at(dial.now + 0.5) == reference.silence


def test_a_late_consumer_skips_what_already_played():
    dial = Dial()
    reference = FarEndReference(clock=dial)
    first, second, third = frames(3)
    reference.record(first + second + third, plays_in_s=0.0)

    assert reference.frame_at(dial.now + FAR_END_LATE_S + 2 * FRAME_S - 0.001) == third


def delayed(signal: np.ndarray, delay_ms: int, gain: float) -> np.ndarray:
    shift = RATE * delay_ms // 1000
    echo = np.zeros_like(signal)
    echo[shift:] = (signal[: len(signal) - shift].astype(np.float32) * gain).astype(np.int16)
    return echo


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(x.astype(np.float32) ** 2)) + 1e-9)


def cancel(far: np.ndarray, near: np.ndarray) -> np.ndarray:
    canceller = EchoCanceller(RATE)
    out = np.zeros_like(near)
    for start in range(0, len(near) - FRAME + 1, FRAME):
        out[start : start + FRAME] = np.frombuffer(
            canceller.process(near[start : start + FRAME].tobytes(), far[start : start + FRAME].tobytes()),
            dtype=np.int16,
        )
    return out


@pytest.mark.parametrize("delay_ms", [120, 300])
def test_our_own_echo_on_the_carrier_model_is_cancelled_by_twenty_decibels(delay_ms):
    far = np.frombuffer(speech_like_pcm(4000, RATE, INJECTED_VOICE_HZ), dtype=np.int16)
    echo = delayed(far, delay_ms, 0.5)

    out = cancel(far, echo)

    settled = slice(RATE * 2, len(far))
    assert 20 * np.log10(rms(echo[settled]) / rms(out[settled])) >= 20


def test_the_caller_survives_talking_over_our_echo():
    far = np.frombuffer(speech_like_pcm(8000, RATE, INJECTED_VOICE_HZ), dtype=np.int16)
    rng = np.random.default_rng(7)
    t = np.arange(RATE * 3) / RATE
    burst = (rng.standard_normal(RATE * 3) * 6000 * (0.5 + 0.5 * np.sin(2 * np.pi * 4 * t))).astype(np.int16)
    caller = np.zeros_like(far)
    caller[RATE * 4 : RATE * 7] = burst
    near = (delayed(far, 120, 0.5).astype(np.int32) + caller.astype(np.int32)).clip(-32768, 32767).astype(np.int16)

    out = cancel(far, near)

    talking = slice(RATE * 4, RATE * 7)
    assert rms(out[talking]) / rms(caller[talking]) >= 0.5


def test_a_quiet_line_passes_through_untouched_in_level():
    rng = np.random.default_rng(3)
    caller = (rng.standard_normal(RATE * 3) * 3000).astype(np.int16)
    far = np.zeros_like(caller)

    out = cancel(far, caller)

    assert rms(out[RATE:]) / rms(caller[RATE:]) >= 0.8


def test_cancellation_can_be_switched_off_for_a_rig_that_proves_the_engine_guard(monkeypatch):
    monkeypatch.setattr(CONFIG, "TELEPHONY_ECHO_CANCELLATION", False)
    assert build_echo_canceller() is None
    monkeypatch.setattr(CONFIG, "TELEPHONY_ECHO_CANCELLATION", True)
    assert isinstance(build_echo_canceller(), EchoCanceller)
