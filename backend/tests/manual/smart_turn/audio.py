import subprocess

import numpy as np

_RNG = np.random.default_rng(1234)


def _ffmpeg(pcm_s16le: bytes, in_rate: int, out_rate: int) -> bytes:
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "quiet",
        "-f",
        "s16le",
        "-ar",
        str(in_rate),
        "-ac",
        "1",
        "-i",
        "pipe:0",
        "-ar",
        str(out_rate),
        "-f",
        "s16le",
        "pipe:1",
    ]
    return subprocess.run(cmd, input=pcm_s16le, stdout=subprocess.PIPE, check=True).stdout


def decode_to_16k(audio_bytes: bytes) -> np.ndarray:
    """Decode ANY container ffmpeg understands (flac/wav/mp3/...) to mono 16kHz float32 in [-1, 1]."""
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "quiet",
        "-i",
        "pipe:0",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "s16le",
        "pipe:1",
    ]
    pcm = subprocess.run(cmd, input=audio_bytes, stdout=subprocess.PIPE, check=True).stdout
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def _s16(a: np.ndarray) -> bytes:
    return (np.clip(a, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()


def degrade_via_8k(a16k: np.ndarray) -> np.ndarray:
    """Real telephony band-limiting: 16k -> 8k -> 16k."""
    p16 = _ffmpeg(_ffmpeg(_s16(a16k), 16000, 8000), 8000, 16000)
    return np.frombuffer(p16, dtype=np.int16).astype(np.float32) / 32768.0


def add_noise(a16k: np.ndarray, snr_db: float) -> np.ndarray:
    """Add telephony-band (300-3400Hz) gaussian noise at a target SNR."""
    sig_pow = float(np.mean(a16k**2)) + 1e-12
    noise = _RNG.standard_normal(len(a16k)).astype(np.float32)
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "quiet",
        "-f",
        "s16le",
        "-ar",
        "16000",
        "-ac",
        "1",
        "-i",
        "pipe:0",
        "-af",
        "highpass=f=300,lowpass=f=3400",
        "-f",
        "s16le",
        "pipe:1",
    ]
    filtered = subprocess.run(
        cmd,
        input=_s16(noise / (np.abs(noise).max() + 1e-9)),
        stdout=subprocess.PIPE,
        check=True,
    ).stdout
    noise = np.frombuffer(filtered, dtype=np.int16).astype(np.float32) / 32768.0
    noise = noise[: len(a16k)] if len(noise) >= len(a16k) else np.pad(noise, (0, len(a16k) - len(noise)))
    noise_pow = float(np.mean(noise**2)) + 1e-12
    return a16k + np.sqrt(sig_pow / (noise_pow * 10 ** (snr_db / 10.0))) * noise
