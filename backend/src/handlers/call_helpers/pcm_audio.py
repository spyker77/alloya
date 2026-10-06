import math

import numpy as np
import soxr

LIN2ULAW_BIAS = 0x84
LIN2ULAW_CLIP = 32635

LIN2ULAW_TABLE = np.empty(65536, dtype=np.uint8)

ULAW_TABLE: np.ndarray = np.empty(256, dtype=np.int16)

for _byte in range(256):
    _b = ~_byte & 0xFF
    _sign = _b & 0x80
    _exponent = (_b >> 4) & 0x07
    _mantissa = _b & 0x0F
    _sample = ((_mantissa << 3) + LIN2ULAW_BIAS) << _exponent
    _sample -= LIN2ULAW_BIAS
    ULAW_TABLE[_byte] = np.int16(-_sample if _sign else _sample)


def ulaw2lin(data: bytes) -> bytes:
    indices = np.frombuffer(data, dtype=np.uint8)
    return ULAW_TABLE[indices].tobytes()


def lin2ulaw(data: bytes) -> bytes:
    indices = np.frombuffer(data, dtype=np.int16).astype(np.int32) + 32768
    return LIN2ULAW_TABLE[indices].tobytes()


for _i in range(65536):
    _sample = _i - 32768
    _sign = 0x80 if _sample < 0 else 0
    _mag = min(abs(_sample), LIN2ULAW_CLIP) + LIN2ULAW_BIAS
    _exp = 7
    _exp_mask = 0x4000
    while _exp > 0:
        if _mag & _exp_mask:
            break
        _exp -= 1
        _exp_mask >>= 1
    _man = (_mag >> (_exp + 3)) & 0x0F
    LIN2ULAW_TABLE[_i] = (~(_sign | (_exp << 4) | _man)) & 0xFF


def resample_pcm16(data: bytes, from_rate: int, to_rate: int) -> bytes:
    if from_rate == to_rate:
        return data

    samples = np.frombuffer(data, dtype=np.int16)
    if len(samples) == 0:
        return data

    resampled = soxr.resample(samples, from_rate, to_rate, quality="HQ")
    return resampled.astype(np.int16).tobytes()


RESAMPLER_TAPS_PER_PHASE = 64
RESAMPLER_KAISER_BETA = 8.6
RESAMPLER_CUTOFF_RATIO = 0.9


def _lowpass_taps(taps: int, cutoff_cycles_per_sample: float, gain: float) -> np.ndarray:
    n = np.arange(taps) - (taps - 1) / 2
    kernel = (
        2
        * cutoff_cycles_per_sample
        * np.sinc(2 * cutoff_cycles_per_sample * n)
        * np.kaiser(taps, RESAMPLER_KAISER_BETA)
    )
    return kernel * (gain / kernel.sum())


class PcmResampler:
    def __init__(self, from_rate: int, to_rate: int) -> None:
        self.from_rate = from_rate
        self.to_rate = to_rate
        divisor = math.gcd(from_rate, to_rate)
        self.up = to_rate // divisor
        self.down = from_rate // divisor
        self.taps = RESAMPLER_TAPS_PER_PHASE * self.up
        cutoff_hz = min(from_rate, to_rate) / 2 * RESAMPLER_CUTOFF_RATIO
        self._kernel = _lowpass_taps(self.taps, cutoff_hz / (from_rate * self.up), float(self.up))
        self._tail = np.zeros(self.taps - 1, dtype=np.float64)
        self._next = 0
        self._pending = b""

    def push(self, pcm: bytes) -> bytes:
        pcm = self._pending + pcm
        complete = len(pcm) - len(pcm) % 2
        self._pending = pcm[complete:]
        pcm = pcm[:complete]
        if self.from_rate == self.to_rate or not pcm:
            return pcm
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float64)
        if self.up > 1:
            stuffed = np.zeros(len(samples) * self.up, dtype=np.float64)
            stuffed[:: self.up] = samples
        else:
            stuffed = samples
        block = np.concatenate((self._tail, stuffed))
        filtered = np.convolve(block, self._kernel, mode="valid")
        self._tail = block[-(self.taps - 1) :]
        out = filtered[self._next :: self.down]
        self._next = (self._next - len(filtered)) % self.down
        return np.clip(np.rint(out), -32768, 32767).astype(np.int16).tobytes()

    def reset(self) -> None:
        self._tail = np.zeros(self.taps - 1, dtype=np.float64)
        self._next = 0
        self._pending = b""

    def finish(self) -> None:
        if self._pending:
            raise ValueError("Incomplete PCM16 sample")


def pcm16_mix(a: bytes, b: bytes) -> bytes:
    sa = np.frombuffer(a, dtype=np.int16).astype(np.int32)
    sb = np.frombuffer(b, dtype=np.int16).astype(np.int32)
    return np.clip(sa + sb, -32768, 32767).astype(np.int16).tobytes()


def pcm16_rms(data: bytes | bytearray) -> float:
    samples = np.frombuffer(data, dtype=np.int16)
    if len(samples) == 0:
        return 0.0
    return float(np.sqrt(np.mean(samples.astype(np.int64) ** 2)))


def compute_peaks(pcm_data: bytes | bytearray, num_peaks: int) -> list[float]:
    samples = np.frombuffer(pcm_data, dtype=np.int16)
    n = len(samples)
    if n == 0:
        return []

    samples_per_bucket = max(1, n // num_peaks)
    actual_buckets = min(num_peaks, n)

    trimmed = samples[: actual_buckets * samples_per_bucket].astype(np.int64)
    buckets = trimmed.reshape(actual_buckets, samples_per_bucket)
    rms_vals = np.sqrt(np.mean(buckets**2, axis=1))

    max_val = rms_vals.max()
    if max_val > 0:
        rms_vals /= max_val

    return [round(float(v), 3) for v in rms_vals]
