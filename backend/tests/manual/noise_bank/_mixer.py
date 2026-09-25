import hashlib
import io
import json
import wave
import zipfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import numpy as np
import soxr

from src.handlers.call_helpers.pcm_audio import lin2ulaw, ulaw2lin

BACKEND_DIR = Path(__file__).resolve().parents[3]
DEMAND_DIR = BACKEND_DIR / "output/noise-soundscapes-20260921.vIAPmp"
READER_DIR = BACKEND_DIR / "output/noise-frontier-20260921.azZDAb"
CLIP_DIR = BACKEND_DIR / "output/answer-policy-20260921.5TpnV8/caller-clips"
DEMAND_ARCHIVES = {
    "PRESTO": "b98d2e6854eeebb397f29a8ad7457092",
    "STRAFFIC": "2efa87262f272bbf9ba578088e81939c",
    "PSTATION": "d7448009f6c2aeb6ba570375df1750a3",
    "TMETRO": "95daf4df678e13b120e14211e6d89571",
}
RATE = 24000
SOURCE_RATE = 16000
NARROW_RATE = 8000
FRAME_MS = 40
FRAME_SAMPLES = RATE * FRAME_MS // 1000
ACTIVE_THRESHOLD = 0.002
LINE_GAIN = 0.6
FADE_MS = 100
SILENCE_FLOOR = 1e-9


class CodecEnum(StrEnum):
    WIDEBAND = "wideband"
    G711 = "g711"


@dataclass(frozen=True)
class Condition:
    name: str
    scene: str | None
    snr_db: float | None
    codec: CodecEnum
    bystander_db: float | None


@dataclass(frozen=True)
class Utterance:
    samples: np.ndarray
    text: str
    source: str
    sha256: str


@dataclass
class Bed:
    samples: np.ndarray
    cursor: int

    def next_frame(self) -> np.ndarray:
        if len(self.samples) == 0:
            return np.zeros(FRAME_SAMPLES, dtype=np.float32)
        end = self.cursor + FRAME_SAMPLES
        if end <= len(self.samples):
            frame = self.samples[self.cursor : end]
            self.cursor = end % len(self.samples)
            return frame
        head = self.samples[self.cursor :]
        tail = self.samples[: end - len(self.samples)]
        self.cursor = end - len(self.samples)
        return np.concatenate((head, tail))


def pcm_to_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def float_to_pcm(samples: np.ndarray) -> bytes:
    return np.clip(np.rint(samples * 32768.0), -32768, 32767).astype("<i2").tobytes()


def active_rms(samples: np.ndarray) -> float:
    active = np.abs(samples) > ACTIVE_THRESHOLD
    if not active.any():
        return 0.0
    return float(np.sqrt(np.mean(samples[active].astype(np.float64) ** 2)))


def scaled(samples: np.ndarray, target_rms: float) -> np.ndarray:
    level = active_rms(samples)
    if level <= SILENCE_FLOOR:
        return samples.astype(np.float32)
    return (samples * (target_rms / level)).astype(np.float32)


def resample(samples: np.ndarray, from_rate: int, to_rate: int) -> np.ndarray:
    if from_rate == to_rate:
        return samples.astype(np.float32)
    return soxr.resample(samples.astype(np.float32), from_rate, to_rate, quality="HQ").astype(np.float32)


def fit_length(samples: np.ndarray, length: int) -> np.ndarray:
    if len(samples) >= length:
        return samples[:length]
    return np.pad(samples, (0, length - len(samples)))


def g711_round_trip(samples: np.ndarray) -> np.ndarray:
    narrow = float_to_pcm(resample(samples, RATE, NARROW_RATE))
    decoded = pcm_to_float(ulaw2lin(lin2ulaw(narrow)))
    return fit_length(resample(decoded, NARROW_RATE, RATE), len(samples))


def through_codec(samples: np.ndarray, codec: CodecEnum) -> np.ndarray:
    if codec is CodecEnum.G711:
        return g711_round_trip(samples)
    return samples.astype(np.float32)


def deterministic_offset(key: str, span: int) -> int:
    if span <= 0:
        return 0
    return int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) % span


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_wav(raw: bytes) -> tuple[np.ndarray, int]:
    with wave.open(io.BytesIO(raw), "rb") as stream:
        if stream.getnchannels() != 1 or stream.getsampwidth() != 2:
            raise ValueError("expected mono PCM16")
        return pcm_to_float(stream.readframes(stream.getnframes())), stream.getframerate()


def load_scene(directory: Path, scene: str) -> np.ndarray:
    archive = directory / f"{scene}_16k.zip"
    digest = hashlib.md5(archive.read_bytes()).hexdigest()
    if digest != DEMAND_ARCHIVES[scene]:
        raise ValueError(f"{archive.name} md5 {digest} differs from the published {DEMAND_ARCHIVES[scene]}")
    with zipfile.ZipFile(archive) as zipped:
        raw = zipped.read(f"{scene}/ch01.wav")
    samples, rate = read_wav(raw)
    return resample(samples, rate, RATE)


def load_reader(directory: Path, reader: str, index: int) -> Utterance:
    selection = json.loads((directory / "human-selection.json").read_text())
    speaker = next(row for row in selection["speakers"] if str(row["speaker"]) == reader)
    path = directory / f"human-{reader}-{index}.wav"
    samples, rate = read_wav(path.read_bytes())
    return Utterance(resample(samples, rate, RATE), speaker["clips"][index]["text"], str(path), sha256_of(path))


def load_caller_clip(directory: Path, text: str) -> Utterance:
    path = directory / f"{hashlib.sha256(text.encode()).hexdigest()}.pcm"
    return Utterance(pcm_to_float(path.read_bytes()), text, str(path), sha256_of(path))


def trimmed(samples: np.ndarray, max_seconds: float) -> np.ndarray:
    limit = int(max_seconds * RATE)
    if len(samples) <= limit:
        return samples.astype(np.float32)
    fade = min(int(FADE_MS * RATE / 1000), limit)
    out = samples[:limit].astype(np.float32).copy()
    out[limit - fade :] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
    return out


def speech_end_seconds(samples: np.ndarray) -> float:
    active = np.flatnonzero(np.abs(samples) > ACTIVE_THRESHOLD)
    if len(active) == 0:
        return 0.0
    return float(active[-1] + 1) / RATE


def prepare_utterance(samples: np.ndarray, caller_rms: float, level_db: float, codec: CodecEnum) -> np.ndarray:
    return through_codec(scaled(samples, caller_rms * 10 ** (level_db / 20)), codec)


def build_bed(scene: np.ndarray, caller_rms: float, snr_db: float, seconds: float, key: str, codec: CodecEnum) -> Bed:
    length = int(seconds * RATE)
    offset = deterministic_offset(key, max(len(scene) - length, 0))
    crop = scene[offset : offset + length]
    if 0 < len(crop) < length:
        crop = fit_length(np.tile(crop, -(-length // len(crop))), length)
    level = caller_rms / 10 ** (snr_db / 20)
    background = crop.astype(np.float32) * (
        level / max(float(np.sqrt(np.mean(crop.astype(np.float64) ** 2))), SILENCE_FLOOR)
    )
    return Bed(through_codec(background, codec), 0)


def silent_bed() -> Bed:
    return Bed(np.zeros(0, dtype=np.float32), 0)
