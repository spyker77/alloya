import numpy as np
import pytest

from tests.manual.smart_turn import _audio as audio
from tests.manual.smart_turn.tune import CONDITIONS


def tone(seconds: float) -> np.ndarray:
    t = np.arange(int(16000 * seconds)) / 16000
    return (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


@pytest.mark.parametrize(("echo_cancel", "suppress"), [(False, False), (True, False), (False, True), (True, True)])
def test_the_carrier_leg_returns_the_clip_at_the_detector_rate(echo_cancel, suppress):
    clip = tone(1.0)

    out = audio.through_carrier_leg(clip, echo_cancel, suppress)

    assert out.dtype == np.float32
    assert abs(len(out) - len(clip)) <= 16000 * audio.FRAME_MS // 1000
    assert float(np.abs(out).max()) <= 1.0


def test_every_leg_stage_is_a_named_sweep_condition():
    assert {"via-leg-none", "via-leg-aec", "via-leg-ns", "via-leg"} <= set(CONDITIONS)


def test_the_suppressor_alone_changes_the_signal_and_the_plain_leg_does_not():
    clip = tone(0.5)
    plain = audio.through_carrier_leg(clip, False, False)
    suppressed = audio.through_carrier_leg(clip, False, True)
    n = min(len(plain), len(suppressed), len(clip))

    assert np.corrcoef(plain[:n], clip[:n])[0, 1] > 0.99
    assert not np.allclose(plain[:n], suppressed[:n], atol=1e-3)
