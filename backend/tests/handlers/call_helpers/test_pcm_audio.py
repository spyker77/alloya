import struct

import numpy as np
import pytest

from src.handlers.call_helpers.pcm_audio import (
    PcmResampler,
    compute_peaks,
    lin2ulaw,
    pcm16_mix,
    pcm16_rms,
    resample_pcm16,
    ulaw2lin,
)


def _pcm16_bytes(*samples: int) -> bytes:
    return struct.pack(f"<{len(samples)}h", *samples)


def _silence(num_samples: int) -> bytes:
    return b"\x00" * (num_samples * 2)


def test_ulaw2lin_single_byte_produces_two_bytes():
    result = ulaw2lin(b"\x00")
    assert len(result) == 2


def test_ulaw2lin_output_length_is_double_input():
    data = bytes(range(256))
    result = ulaw2lin(data)
    assert len(result) == 512


@pytest.mark.parametrize(
    "ulaw_byte,expected_pcm",
    [
        (0xFF, 0),
        (0x7F, 0),
    ],
    ids=["mulaw-silence", "mulaw-negative-silence"],
)
def test_ulaw2lin_known_silence_values(ulaw_byte, expected_pcm):
    result = ulaw2lin(bytes([ulaw_byte]))
    (sample,) = struct.unpack("<h", result)
    assert sample == expected_pcm


def test_ulaw2lin_positive_and_negative_are_symmetric():
    pos = ulaw2lin(b"\x00")
    neg = ulaw2lin(b"\x80")
    (pos_sample,) = struct.unpack("<h", pos)
    (neg_sample,) = struct.unpack("<h", neg)
    assert pos_sample == -neg_sample or pos_sample == neg_sample == 0


def test_ulaw2lin_all_256_values_decode_within_int16_range():
    result = ulaw2lin(bytes(range(256)))
    for i in range(256):
        (sample,) = struct.unpack("<h", result[i * 2 : i * 2 + 2])
        assert -32768 <= sample <= 32767


def test_ulaw2lin_empty_input():
    assert ulaw2lin(b"") == b""


def test_ulaw2lin_deterministic():
    data = bytes(range(256))
    assert ulaw2lin(data) == ulaw2lin(data)


def test_mix_silence_plus_silence_is_silence():
    silence = _silence(10)
    assert pcm16_mix(silence, silence) == silence


def test_mix_signal_plus_silence_is_signal():
    signal = _pcm16_bytes(1000, -2000, 3000)
    silence = _silence(3)
    assert pcm16_mix(signal, silence) == signal
    assert pcm16_mix(silence, signal) == signal


def test_mix_additive():
    a = _pcm16_bytes(100, 200, -300)
    b = _pcm16_bytes(50, -100, 150)
    result = struct.unpack("<3h", pcm16_mix(a, b))
    assert result == (150, 100, -150)


@pytest.mark.parametrize(
    "a,b,expected",
    [
        (32000, 32000, 32767),
        (-32000, -32000, -32768),
        (32767, 1, 32767),
        (-32768, -1, -32768),
    ],
    ids=["positive-overflow", "negative-overflow", "max-plus-one", "min-minus-one"],
)
def test_mix_saturation_clamping(a, b, expected):
    result = pcm16_mix(_pcm16_bytes(a), _pcm16_bytes(b))
    (sample,) = struct.unpack("<h", result)
    assert sample == expected


def test_mix_output_length_equals_input():
    a = _silence(160)
    b = _silence(160)
    assert len(pcm16_mix(a, b)) == len(a)


def test_mix_commutative():
    a = _pcm16_bytes(1234, -5678, 9012)
    b = _pcm16_bytes(-4321, 8765, -2109)
    assert pcm16_mix(a, b) == pcm16_mix(b, a)


def test_rms_silence_is_zero():
    assert pcm16_rms(_silence(100)) == 0.0


def test_rms_empty_is_zero():
    assert pcm16_rms(b"") == 0.0


def test_rms_dc_signal():
    data = _pcm16_bytes(*([1000] * 100))
    assert pcm16_rms(data) == pytest.approx(1000.0, abs=1.0)


@pytest.mark.parametrize(
    "amplitude",
    [100, 1000, 10000, 32767],
    ids=["quiet", "moderate", "loud", "max"],
)
def test_rms_scales_with_amplitude(amplitude):
    data = _pcm16_bytes(*([amplitude] * 50))
    assert pcm16_rms(data) == pytest.approx(float(amplitude), abs=1.0)


def test_rms_negative_signal_same_as_positive():
    pos = _pcm16_bytes(*([5000] * 50))
    neg = _pcm16_bytes(*([-5000] * 50))
    assert pcm16_rms(pos) == pytest.approx(pcm16_rms(neg))


def test_rms_accepts_bytearray():
    data = bytearray(_pcm16_bytes(*([1000] * 10)))
    assert pcm16_rms(data) == pytest.approx(1000.0, abs=1.0)


def test_peaks_empty_input():
    assert compute_peaks(b"", num_peaks=10) == []


def test_peaks_silence_returns_zeros():
    data = _silence(1000)
    peaks = compute_peaks(data, num_peaks=10)
    assert all(p == 0.0 for p in peaks)


def test_peaks_count():
    data = _silence(8000)
    peaks = compute_peaks(data, num_peaks=100)
    assert len(peaks) == 100


def test_peaks_normalized_range():
    samples = [int(1000 + 15000 * (i / 2000)) for i in range(2000)]
    data = _pcm16_bytes(*samples)

    peaks = compute_peaks(data, num_peaks=10)

    assert all(0.0 <= p <= 1.0 for p in peaks)
    assert max(peaks) == 1.0


def test_peaks_uniform_signal_produces_equal_peaks():
    data = _pcm16_bytes(*([10000] * 2000))
    peaks = compute_peaks(data, num_peaks=10)
    for p in peaks:
        assert p == pytest.approx(1.0, abs=0.01)


def test_peaks_loud_bucket_gets_peak_one():
    quiet = [100] * 1000
    loud = [30000] * 1000
    data = _pcm16_bytes(*(quiet + loud))
    peaks = compute_peaks(data, num_peaks=2)

    assert peaks[1] == 1.0
    assert peaks[0] < peaks[1]


def test_peaks_fewer_samples_than_requested():
    data = _pcm16_bytes(100, 200, 300)
    peaks = compute_peaks(data, num_peaks=200)
    assert len(peaks) == 3


@pytest.mark.parametrize("num_peaks", [1, 10, 50, 200])
def test_peaks_various_counts(num_peaks):
    data = _pcm16_bytes(*([5000] * 4000))
    peaks = compute_peaks(data, num_peaks=num_peaks)
    assert len(peaks) == num_peaks


def test_peaks_accepts_bytearray():
    data = bytearray(_pcm16_bytes(*([5000] * 400)))
    peaks = compute_peaks(data, num_peaks=10)
    assert len(peaks) == 10
    assert all(0.0 <= p <= 1.0 for p in peaks)


def test_peaks_values_rounded_to_three_decimals():
    samples = [int(1000 + 10000 * (i / 1000)) for i in range(1000)]
    data = _pcm16_bytes(*samples)
    peaks = compute_peaks(data, num_peaks=10)
    for p in peaks:
        assert p == round(p, 3)


def test_lin2ulaw_output_length_equals_half_input():
    data = _pcm16_bytes(0, 1000, -1000, 16000)
    result = lin2ulaw(data)
    assert len(result) == 4


def test_lin2ulaw_empty_input():
    assert lin2ulaw(b"") == b""


def test_lin2ulaw_silence_encodes_to_0xff():
    result = lin2ulaw(_pcm16_bytes(0))
    assert result[0] == 0xFF


@pytest.mark.parametrize(
    "sample",
    [0, 100, 1000, 8000, 16000, 32000, -100, -1000, -8000, -16000, -32000],
    ids=["zero", "quiet+", "mid+", "loud+", "very-loud+", "max+", "quiet-", "mid-", "loud-", "very-loud-", "max-"],
)
def test_lin2ulaw_round_trip_within_quantization_error(sample):
    encoded = lin2ulaw(_pcm16_bytes(sample))
    decoded = ulaw2lin(encoded)
    (result,) = struct.unpack("<h", decoded)
    error = abs(sample - result)
    assert error < 300


def test_lin2ulaw_positive_negative_symmetry():
    pos = lin2ulaw(_pcm16_bytes(8000))
    neg = lin2ulaw(_pcm16_bytes(-8000))
    pos_decoded = struct.unpack("<h", ulaw2lin(pos))[0]
    neg_decoded = struct.unpack("<h", ulaw2lin(neg))[0]
    assert pos_decoded == -neg_decoded


def test_lin2ulaw_deterministic():
    data = _pcm16_bytes(*range(-1000, 1000))
    assert lin2ulaw(data) == lin2ulaw(data)


def test_resample_same_rate_returns_unchanged():
    data = _pcm16_bytes(100, 200, 300)
    assert resample_pcm16(data, 8000, 8000) == data


def test_resample_empty_input():
    assert resample_pcm16(b"", 24000, 8000) == b""


def test_resample_downsample_reduces_length():
    data = _pcm16_bytes(*([1000] * 240))
    result = resample_pcm16(data, 24000, 8000)
    result_samples = len(result) // 2
    assert result_samples == 80


def test_resample_upsample_increases_length():
    data = _pcm16_bytes(*([1000] * 80))
    result = resample_pcm16(data, 8000, 16000)
    result_samples = len(result) // 2
    assert result_samples == 160


def test_resample_output_within_int16_range():
    data = _pcm16_bytes(*([32000] * 240 + [-32000] * 240))
    result = resample_pcm16(data, 24000, 8000)
    samples = struct.unpack(f"<{len(result) // 2}h", result)
    assert all(-32768 <= s <= 32767 for s in samples)


def _tone(rate: int, seconds: float, hz: float) -> bytes:
    n = int(rate * seconds)
    return (np.sin(2 * np.pi * hz * np.arange(n) / rate) * 12000).astype(np.int16).tobytes()


def _frames(pcm: bytes, frame_bytes: int) -> list[bytes]:
    return [pcm[i : i + frame_bytes] for i in range(0, len(pcm) - frame_bytes + 1, frame_bytes)]


def _boundary_jumps(pcm: bytes, frame_samples: int) -> float:
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float64)
    edges = np.arange(frame_samples, len(samples), frame_samples)
    return float(np.max(np.abs(samples[edges] - samples[edges - 1])))


def test_the_streaming_resampler_is_continuous_where_one_shot_frames_are_not():
    tone = _tone(8000, 1.0, 440.0)
    frames = _frames(tone, 160 * 2)
    stream = PcmResampler(8000, 16000)
    streamed = b"".join(stream.push(frame) for frame in frames)
    one_shot = b"".join(resample_pcm16(frame, 8000, 16000) for frame in frames)

    inner_step = float(np.max(np.abs(np.diff(np.frombuffer(streamed, dtype=np.int16).astype(np.float64)))))
    assert _boundary_jumps(streamed, 320) <= inner_step
    assert _boundary_jumps(one_shot, 320) > 2 * inner_step
    assert len(streamed) == len(tone) * 2


def test_the_streaming_resampler_is_exact_deterministic_and_resettable():
    tone = _tone(24000, 0.48, 300.0)
    whole = PcmResampler(24000, 16000).push(tone)
    framed = PcmResampler(24000, 16000)
    concatenated = b"".join(framed.push(frame) for frame in _frames(tone, 960 * 2))

    assert len(concatenated) == len(whole) == len(tone) * 2 // 3
    lsb = np.abs(
        np.frombuffer(concatenated, dtype=np.int16).astype(np.int32)
        - np.frombuffer(whole, dtype=np.int16).astype(np.int32)
    )
    assert int(lsb.max()) <= 1
    framed.reset()
    assert framed.push(tone[: 960 * 2]) == PcmResampler(24000, 16000).push(tone[: 960 * 2])
    assert PcmResampler(8000, 8000).push(tone[:100]) == tone[:100]
    assert PcmResampler(8000, 16000).push(b"") == b""
    for from_rate, to_rate in ((24000, 8000), (8000, 8000)):
        fragmented = PcmResampler(from_rate, to_rate)
        chunks = [tone[offset : offset + 321] for offset in range(0, len(tone), 321)]
        result = b"".join(fragmented.push(chunk) for chunk in chunks)
        fragmented.finish()
        expected = PcmResampler(from_rate, to_rate).push(tone)
        assert (
            np.max(
                np.abs(
                    np.frombuffer(result, dtype=np.int16).astype(np.int32)
                    - np.frombuffer(expected, dtype=np.int16).astype(np.int32)
                )
            )
            <= 1
        )
        assert fragmented.push(b"\x01") == b""
        with pytest.raises(ValueError, match="Incomplete PCM16"):
            fragmented.finish()
        fragmented.reset()
        fragmented.finish()
        assert fragmented.push(tone[:100]) == PcmResampler(from_rate, to_rate).push(tone[:100])


def _spectrum_db(pcm: bytes, rate: int) -> tuple[np.ndarray, np.ndarray]:
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float64)[rate // 10 :]
    spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
    return np.fft.rfftfreq(len(samples), 1 / rate), 20 * np.log10(spectrum + 1e-9)


@pytest.mark.parametrize(
    ("from_rate", "to_rate"), [(8000, 16000), (8000, 24000), (24000, 16000), (24000, 8000), (16000, 8000)]
)
def test_the_streaming_resampler_keeps_the_tone_and_rejects_images_and_aliases(from_rate, to_rate):
    tone = _tone(from_rate, 1.0, 1000.0)
    out = PcmResampler(from_rate, to_rate).push(tone)
    frequencies, spectrum = _spectrum_db(out, to_rate)
    peak = frequencies[int(np.argmax(spectrum))]
    assert abs(peak - 1000.0) < 5.0
    in_rms = pcm16_rms(tone[from_rate // 10 * 2 :])
    out_rms = pcm16_rms(out[to_rate // 10 * 2 :])
    assert abs(out_rms - in_rms) / in_rms < 0.02
    floor = spectrum[(frequencies > 1500) & (frequencies < to_rate / 2 - 100)]
    assert float(spectrum.max() - floor.max()) > 60.0
