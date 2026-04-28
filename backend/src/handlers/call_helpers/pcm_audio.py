import numpy as np
import soxr

# µ-law ITU-T G.711 constants.
_LIN2ULAW_BIAS = 0x84
_LIN2ULAW_CLIP = 32635

# Encode lookup table: maps every signed 16-bit value (offset by 32768) to a µ-law byte.
_LIN2ULAW_TABLE = np.empty(65536, dtype=np.uint8)

# Decode lookup table: µ-law byte → PCM16 sample.
_ULAW_TABLE: np.ndarray = np.empty(256, dtype=np.int16)

for _byte in range(256):
    _b = ~_byte & 0xFF
    _sign = _b & 0x80
    _exponent = (_b >> 4) & 0x07
    _mantissa = _b & 0x0F
    _sample = ((_mantissa << 3) + _LIN2ULAW_BIAS) << _exponent
    _sample -= _LIN2ULAW_BIAS
    _ULAW_TABLE[_byte] = np.int16(-_sample if _sign else _sample)


def ulaw2lin(data: bytes) -> bytes:
    """Decode µ-law (G.711) bytes to 16-bit signed little-endian PCM."""
    indices = np.frombuffer(data, dtype=np.uint8)
    return _ULAW_TABLE[indices].tobytes()


def lin2ulaw(data: bytes) -> bytes:
    """Encode 16-bit signed little-endian PCM to µ-law (G.711) bytes."""
    indices = np.frombuffer(data, dtype=np.int16).astype(np.int32) + 32768
    return _LIN2ULAW_TABLE[indices].tobytes()


for _i in range(65536):
    _sample = _i - 32768
    _sign = 0x80 if _sample < 0 else 0
    _mag = min(abs(_sample), _LIN2ULAW_CLIP) + _LIN2ULAW_BIAS
    _exp = 7
    _exp_mask = 0x4000
    while _exp > 0:
        if _mag & _exp_mask:
            break
        _exp -= 1
        _exp_mask >>= 1
    _man = (_mag >> (_exp + 3)) & 0x0F
    _LIN2ULAW_TABLE[_i] = (~(_sign | (_exp << 4) | _man)) & 0xFF


def resample_pcm16(data: bytes, from_rate: int, to_rate: int) -> bytes:
    """Resample 16-bit PCM audio using high-quality sinc interpolation (libsoxr)."""
    if from_rate == to_rate:
        return data

    samples = np.frombuffer(data, dtype=np.int16)
    if len(samples) == 0:
        return data

    resampled = soxr.resample(samples, from_rate, to_rate, quality="HQ")
    return resampled.astype(np.int16).tobytes()


def pcm16_mix(a: bytes, b: bytes) -> bytes:
    """Mix two equal-length 16-bit PCM frames with saturation clamping."""
    sa = np.frombuffer(a, dtype=np.int16).astype(np.int32)
    sb = np.frombuffer(b, dtype=np.int16).astype(np.int32)
    return np.clip(sa + sb, -32768, 32767).astype(np.int16).tobytes()


def pcm16_rms(data: bytes | bytearray) -> float:
    """Compute the RMS amplitude of a 16-bit PCM buffer."""
    samples = np.frombuffer(data, dtype=np.int16)
    if len(samples) == 0:
        return 0.0
    return float(np.sqrt(np.mean(samples.astype(np.int64) ** 2)))


def compute_peaks(pcm_data: bytes | bytearray, num_peaks: int) -> list[float]:
    """Compute normalized waveform peaks from raw PCM16 mono audio.

    Divides the audio into ``num_peaks`` buckets, computes the RMS amplitude of
    each bucket, then normalizes the result to the 0.0-1.0 range.
    """
    samples = np.frombuffer(pcm_data, dtype=np.int16)
    n = len(samples)
    if n == 0:
        return []

    samples_per_bucket = max(1, n // num_peaks)
    actual_buckets = min(num_peaks, n)

    # Trim to exact bucket boundaries and reshape for vectorized RMS.
    trimmed = samples[: actual_buckets * samples_per_bucket].astype(np.int64)
    buckets = trimmed.reshape(actual_buckets, samples_per_bucket)
    rms_vals = np.sqrt(np.mean(buckets**2, axis=1))

    max_val = rms_vals.max()
    if max_val > 0:
        rms_vals /= max_val

    return [round(float(v), 3) for v in rms_vals]
