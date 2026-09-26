import math
import re
import subprocess

import numpy as np

from src.handlers.call_helpers.constants import AUDIO

CALLER_HZ = 440.0
OURS_HZ = 1000.0


def sine(seconds: float, hz: float, amplitude: int) -> bytes:
    t = np.arange(int(AUDIO.SAMPLE_RATE * seconds)) / AUDIO.SAMPLE_RATE
    return (amplitude * np.sin(2 * math.pi * hz * t)).astype(np.int16).tobytes()


def decode_channels(mp3: bytes) -> tuple[np.ndarray, np.ndarray]:
    decoded = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-f",
            "s16le",
            "-ar",
            str(AUDIO.SAMPLE_RATE),
            "-ac",
            "2",
            "pipe:1",
        ],
        input=mp3,
        capture_output=True,
        timeout=60,
        check=True,
    ).stdout
    frames = np.frombuffer(decoded, dtype=np.int16).reshape(-1, 2).astype(np.float64)
    return frames[:, 0], frames[:, 1]


def channel_count(mp3: bytes) -> int:
    described = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", "pipe:0", "-f", "null", "-"],
        input=mp3,
        capture_output=True,
        timeout=60,
        check=True,
    ).stderr.decode()
    layout = re.search(r"Audio: [^,]+, \d+ Hz, (mono|stereo)", described)
    return {"mono": 1, "stereo": 2}[layout.group(1)] if layout else 0


def tone_level(samples: np.ndarray, hz: float) -> float:
    if len(samples) == 0:
        return 0.0
    spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
    frequencies = np.fft.rfftfreq(len(samples), 1 / AUDIO.SAMPLE_RATE)
    return float(spectrum[np.abs(frequencies - hz) <= 20].max())


def rms(samples: np.ndarray) -> float:
    return float(np.sqrt(np.mean(samples**2))) if len(samples) else 0.0


def seconds(samples: np.ndarray, start: float, end: float) -> np.ndarray:
    return samples[int(start * AUDIO.SAMPLE_RATE) : int(end * AUDIO.SAMPLE_RATE)]
