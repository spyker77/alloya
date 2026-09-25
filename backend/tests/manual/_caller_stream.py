import math
from enum import StrEnum

import numpy as np
import soxr

from src.handlers.call_helpers.pcm_audio import lin2ulaw, ulaw2lin

PCM_RATE = 24000
FRAME_MS = 40
FRAME_BYTES = PCM_RATE * 2 * FRAME_MS // 1000
LIVE_USD_PER_MINUTE = 0.05
LIVE_WS_URL = "wss://api.openai.com/v1/live/sessions"


class CallerModel(StrEnum):
    REALTIME = "gpt-realtime-2.1"
    LIVE = "gpt-live-1"


class StreamingPhoneAudio:
    def __init__(self, snr_db: float | None, seed: int):
        if snr_db is not None and not math.isfinite(snr_db):
            raise ValueError("SNR must be finite")
        self.down = soxr.ResampleStream(PCM_RATE, 8000, 1, dtype="float32", quality="LQ")
        self.up = soxr.ResampleStream(8000, PCM_RATE, 1, dtype="float32", quality="LQ")
        self.snr_db = snr_db
        self.rng = np.random.default_rng(seed)

    def process(self, pcm: bytes, final: bool) -> bytes:
        samples = self.down.resample_chunk(np.frombuffer(pcm, dtype=np.int16).astype(np.float32), last=final)
        if len(samples) and self.snr_db is not None:
            level = np.sqrt(np.mean(samples.astype(np.float64) ** 2)) / 10 ** (self.snr_db / 20)
            samples = samples + self.rng.normal(0, level, len(samples))
        encoded = np.clip(np.rint(samples), -32768, 32767).astype(np.int16)
        samples = np.frombuffer(ulaw2lin(lin2ulaw(encoded.tobytes())), dtype=np.int16).astype(np.float32)
        return np.clip(np.rint(self.up.resample_chunk(samples, last=final)), -32768, 32767).astype(np.int16).tobytes()


class AudioBuffer:
    def __init__(self, max_seconds: float):
        if not math.isfinite(max_seconds) or max_seconds <= 0:
            raise ValueError("Playback budget must be finite and positive")
        self.max_bytes = int(PCM_RATE * 2 * max_seconds)
        self.pending = bytearray()
        self.playing_until = 0.0
        self.item_id: str | None = None
        self.played_bytes = 0
        self.active = False
        self.transitions: list[dict] = []

    def append(self, pcm: bytes, item_id: str | None) -> None:
        if len(pcm) % 2:
            raise ValueError("PCM16 event contains an incomplete sample")
        if len(self.pending) + len(pcm) > self.max_bytes:
            raise BufferError("Caller harness playback queue exceeded its run budget")
        if not self.active or (item_id is not None and item_id != self.item_id):
            self.item_id = item_id
            self.played_bytes = 0
        if not self.active:
            self.active = True
            self.transitions.append({"type": "playback", "active": True})
        self.pending.extend(pcm)

    def frame(self, now: float) -> bytes:
        if not math.isfinite(now) or now < 0:
            raise ValueError("Playback time must be finite and non-negative")
        pcm = bytes(self.pending[:FRAME_BYTES])
        del self.pending[:FRAME_BYTES]
        if pcm:
            self.playing_until = now + len(pcm) / (PCM_RATE * 2)
            self.played_bytes += len(pcm)
        elif self.active and now >= self.playing_until:
            self._utterance_ended()
        return pcm.ljust(FRAME_BYTES, b"\x00")

    def drained(self, now: float) -> bool:
        return not self.pending and now >= self.playing_until

    def clear(self) -> int:
        size = len(self.pending)
        self.pending.clear()
        if self.active:
            self._utterance_ended()
        return size

    def _utterance_ended(self) -> None:
        self.active = False
        if self.item_id is not None:
            self.transitions.append(
                {
                    "type": "playback_position",
                    "item_id": self.item_id,
                    "played_ms": self.played_bytes * 1000 // (PCM_RATE * 2),
                }
            )
        self.transitions.append({"type": "playback", "active": False})

    def take_transitions(self) -> list[dict]:
        transitions, self.transitions = self.transitions, []
        return transitions


def record_pcm(recording: bytearray, pcm: bytes, elapsed: float) -> int:
    if len(pcm) % 2 or not math.isfinite(elapsed) or elapsed < 0:
        raise ValueError("Invalid PCM16 recording frame or timestamp")
    offset = max(len(recording), round(elapsed * PCM_RATE) * 2)
    recording.extend(bytes(offset - len(recording)))
    recording.extend(pcm)
    return offset


def live_session_start(instructions: str, voice: str) -> dict:
    return {
        "type": "session.start",
        "session": {
            "model": CallerModel.LIVE.value,
            "instructions": instructions,
            "audio": {"format": {"type": "audio/pcm", "rate": PCM_RATE}, "output": {"voice": voice}},
            "delegation": {"type": "client"},
            "store": False,
        },
    }


def live_caller_cost(events: list[dict]) -> float | None:
    latest = 0.0
    final = None
    for event in events:
        if event.get("type") == "response.event":
            return None
        if event.get("type") not in {"session.usage.updated", "session.closed"}:
            continue
        usage = event.get("usage")
        if not isinstance(usage, dict):
            return None
        seconds = usage.get("seconds")
        if type(seconds) not in {int, float} or not math.isfinite(seconds) or seconds < latest:
            return None
        latest = seconds
        if event["type"] == "session.closed":
            final = seconds
    return None if final is None else final / 60 * LIVE_USD_PER_MINUTE


def live_transcript_events(events: list[dict]) -> list[dict]:
    rows = []
    for event in events:
        if event.get("type") != "session.output_transcript.delta":
            continue
        rows.append(
            {
                "type": "transcript",
                "speaker": "caller",
                "text": event["delta"],
                "at": event["at"],
                "start_ms": event["start_ms"],
                "end_ms": event["end_ms"],
                "fragment": True,
            }
        )
    return rows
