import math
import struct

import numpy as np

from src.handlers.call_helpers import audio_denoise
from src.handlers.call_helpers.audio_denoise import NoiseSuppressor, build_noise_suppressor
from src.handlers.call_helpers.constants import AUDIO, NoiseSuppressionConstants

RATE8 = 8000
FRAME_SAMPLES = 160  # 20 ms @8k
FRAME_BYTES = FRAME_SAMPLES * 2


def _frames(sig16: np.ndarray) -> list[bytes]:
    return [sig16[i : i + FRAME_SAMPLES].tobytes() for i in range(0, len(sig16) - FRAME_SAMPLES + 1, FRAME_SAMPLES)]


def _bandpass(n: int, lo: int, hi: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    w = rng.normal(0, 1, n)
    spec = np.fft.rfft(w)
    f = np.fft.rfftfreq(n, 1 / RATE8)
    spec[(f < lo) | (f > hi)] = 0
    return np.fft.irfft(spec, n)


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(x.astype(np.float64) ** 2) + 1e-9))


def _dbfs(x: np.ndarray) -> float:
    return 20 * np.log10(_rms(x) / 32768.0 + 1e-12)


def _noisy_speech(speech_dbfs: float, noise_dbfs: float, seed: int = 7) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = RATE8 * 3
    t = np.arange(n) / RATE8
    sp = _bandpass(n, 300, 3400, seed)
    env = np.zeros(n)
    seg = (t >= 1.0) & (t < 2.0)
    env[seg] = (0.5 * (1 + np.sin(2 * np.pi * 4 * t[seg]))) * 0.8 + 0.2  # 4 Hz syllabic modulation
    sp *= env
    sp *= (32768.0 * 10 ** (speech_dbfs / 20)) / (_rms(sp) + 1e-9)
    noise = np.random.default_rng(seed + 1).normal(0, 1, n)
    noise *= (32768.0 * 10 ** (noise_dbfs / 20)) / (_rms(noise) + 1e-9)
    mix = np.clip(sp + noise, -32768, 32767).astype(np.int16)
    return t, mix


def _run(sup: NoiseSuppressor, sig16: np.ndarray) -> np.ndarray:
    out = b"".join(sup.process(fr) for fr in _frames(sig16))
    return np.frombuffer(out, dtype=np.int16)


def _snr(sig16: np.ndarray, t: np.ndarray) -> float:
    speech = (t >= 1.2) & (t < 1.8)
    silence = (t >= 2.2) & (t < 2.8)
    return _dbfs(sig16[speech]) - _dbfs(sig16[silence])


def test_process_preserves_frame_length_over_a_long_stream():
    sup = NoiseSuppressor(4, 0)
    rng = np.random.default_rng(3)
    total_in = total_out = 0
    for _ in range(500):
        frame = rng.integers(-8000, 8000, FRAME_SAMPLES, dtype=np.int16).tobytes()
        out = sup.process(frame)
        assert len(out) == FRAME_BYTES  # every frame is byte-for-byte the same size in as out
        total_in += len(frame)
        total_out += len(out)
    assert total_in == total_out  # no drift across the whole stream


def test_process_handles_silence_and_clipping_without_crashing():
    sup = NoiseSuppressor(4, 3)
    silence = (np.zeros(FRAME_SAMPLES, dtype=np.int16)).tobytes()
    clipping = (np.full(FRAME_SAMPLES, 32767, dtype=np.int16)).tobytes()
    assert len(sup.process(silence)) == FRAME_BYTES
    assert len(sup.process(clipping)) == FRAME_BYTES


def test_ns_gives_reproducible_quality_across_instances():
    t, mix = _noisy_speech(-16, -34)
    a = _snr(_run(NoiseSuppressor(4, 0), mix), t)
    b = _snr(_run(NoiseSuppressor(4, 0), mix), t)
    assert abs(a - b) < 0.5


def test_max_ns_improves_snr_on_noisy_speech():
    t, mix = _noisy_speech(-16, -34)
    out = _run(NoiseSuppressor(4, 0), mix)
    gain = _snr(out, t) - _snr(mix, t)
    assert gain > 6.0, f"expected clear SNR improvement, got {gain:.1f} dB"


def test_max_ns_lowers_the_noise_floor_in_silence():
    t, mix = _noisy_speech(-16, -34)
    out = _run(NoiseSuppressor(4, 0), mix)
    silence = (t >= 2.2) & (t < 2.8)
    drop = _dbfs(mix[silence]) - _dbfs(out[silence])
    assert drop > 6.0, f"expected noise-floor reduction, got {drop:.1f} dB"


def test_ns_actually_modifies_the_audio():
    _, mix = _noisy_speech(-16, -34)
    out = _run(NoiseSuppressor(4, 0), mix)
    assert not np.array_equal(out, np.frombuffer(mix.tobytes(), dtype=np.int16))


def test_build_creates_suppressor(monkeypatch):
    monkeypatch.setattr(audio_denoise, "NOISE_SUPPRESSION", NoiseSuppressionConstants(LEVEL=4, AUTO_GAIN_DBFS=0))
    assert isinstance(build_noise_suppressor(), NoiseSuppressor)


def test_build_clamps_out_of_range_level_instead_of_crashing(monkeypatch):
    monkeypatch.setattr(audio_denoise, "NOISE_SUPPRESSION", NoiseSuppressionConstants(LEVEL=99, AUTO_GAIN_DBFS=-5))
    assert isinstance(build_noise_suppressor(), NoiseSuppressor)


def test_the_suppressor_reports_one_speech_verdict_per_apm_chunk():
    suppressor = build_noise_suppressor()

    frame_20ms = b"\x00\x00" * int(AUDIO.SAMPLE_RATE * 20 / 1000)
    out, voiced = suppressor.process_with_voice(frame_20ms)

    assert len(out) == len(frame_20ms)  # length-preserving: call.py's frame timing depends on it
    assert len(voiced) == 2
    assert all(isinstance(v, bool) for v in voiced)


def test_the_speech_verdict_carries_information_rather_than_a_constant():
    suppressor = build_noise_suppressor()
    speech = bytearray()
    for i in range(int(AUDIO.SAMPLE_RATE * 0.6)):
        t = i / AUDIO.SAMPLE_RATE
        envelope = 0.5 * (1 + math.sin(2 * math.pi * 5 * t))
        sample = 6000 * envelope * (math.sin(2 * math.pi * 120 * t) + 0.6 * math.sin(2 * math.pi * 700 * t)) / 2
        speech += struct.pack("<h", max(-32768, min(32767, int(sample))))

    frame_bytes = int(AUDIO.SAMPLE_RATE * 20 / 1000) * 2
    voiced_on_speech = []
    for start in range(0, len(speech) - frame_bytes + 1, frame_bytes):
        voiced_on_speech += suppressor.process_with_voice(bytes(speech[start : start + frame_bytes]))[1]

    silent = build_noise_suppressor()
    voiced_on_silence = []
    for _ in range(len(voiced_on_speech) // 2):
        voiced_on_silence += silent.process_with_voice(b"\x00\x00" * (frame_bytes // 2))[1]

    assert any(voiced_on_speech)
    assert not any(voiced_on_silence)


def test_process_is_the_voice_path_minus_its_verdicts(monkeypatch):
    suppressor = build_noise_suppressor()
    frame = b"\x11\x00" * int(AUDIO.SAMPLE_RATE * 20 / 1000)
    seen: list[bytes] = []

    def voice_path(pcm8k: bytes) -> tuple[bytes, list[bool]]:
        seen.append(pcm8k)
        return b"denoised", [True, False]

    monkeypatch.setattr(suppressor, "process_with_voice", voice_path)

    assert suppressor.process(frame) == b"denoised"
    assert seen == [frame]
