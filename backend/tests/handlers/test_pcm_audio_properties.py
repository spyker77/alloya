import numpy as np
from hypothesis import given, settings
from hypothesis import strategies as st

from src.handlers.call_helpers.pcm_audio import lin2ulaw, pcm16_mix, pcm16_rms, resample_pcm16, ulaw2lin

SAMPLES = st.lists(st.integers(min_value=-32768, max_value=32767), min_size=1, max_size=400)
RATES = st.sampled_from([8000, 16000, 24000, 48000])


def _pcm(values) -> bytes:
    return np.array(values, dtype=np.int16).tobytes()


@given(values=SAMPLES)
def test_ulaw_round_trip_stays_within_codec_tolerance(values):
    original = np.array(values, dtype=np.int16).astype(np.int32)
    restored = np.frombuffer(ulaw2lin(lin2ulaw(_pcm(values))), dtype=np.int16).astype(np.int32)
    assert restored.shape == original.shape
    scale = np.maximum(np.abs(original), 1)
    assert np.all(np.abs(restored - original) <= scale * 0.25 + 256)


@given(values=SAMPLES)
def test_ulaw_encoding_halves_the_byte_count_exactly(values):
    assert len(lin2ulaw(_pcm(values))) == len(values)  # 1 byte per sample, from 2


@given(values=SAMPLES, src=RATES, dst=RATES)
@settings(max_examples=150)
def test_resampling_preserves_duration(values, src, dst):
    out = resample_pcm16(_pcm(values), src, dst)
    assert len(out) % 2 == 0
    expected = len(values) * dst / src
    assert abs(len(out) // 2 - expected) <= max(2.0, expected * 0.02)


@given(values=SAMPLES, rate=RATES)
def test_resampling_to_the_same_rate_is_the_identity(values, rate):
    data = _pcm(values)
    assert resample_pcm16(data, rate, rate) == data


@given(a=SAMPLES, b=SAMPLES)
def test_mixing_never_overflows_or_changes_length(a, b):
    n = min(len(a), len(b))
    out = pcm16_mix(_pcm(a[:n]), _pcm(b[:n]))
    mixed = np.frombuffer(out, dtype=np.int16)
    assert len(mixed) == n
    assert np.all(mixed >= -32768) and np.all(mixed <= 32767)


@given(values=SAMPLES)
def test_rms_is_non_negative_and_bounded_by_the_peak(values):
    rms = pcm16_rms(_pcm(values))
    assert rms >= 0.0
    assert rms <= max(abs(v) for v in values) + 1e-6
