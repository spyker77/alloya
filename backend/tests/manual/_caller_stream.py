import math
from collections import deque
from enum import StrEnum

import numpy as np
import soxr

from src.handlers.call_helpers.pcm_audio import lin2ulaw, ulaw2lin

PCM_RATE = 24000
FRAME_MS = 40
FRAME_BYTES = PCM_RATE * 2 * FRAME_MS // 1000
LIVE_USD_PER_MINUTE = 0.05
LIVE_WS_URL = "wss://api.openai.com/v1/live/sessions"
CALLER_COACH_MODEL = "gpt-6-luna"
CALLER_COACH_OUTPUT_TOKENS = 512
MAX_CALLER_DELEGATIONS = 8
COACH_INPUT_USD_PER_MILLION = 0.10
COACH_CACHED_INPUT_USD_PER_MILLION = 0.01
COACH_CACHE_WRITE_USD_PER_MILLION = 0.125
COACH_OUTPUT_USD_PER_MILLION = 0.50
COACH_INSTRUCTIONS = (
    "Ты помогаешь синтетическому клиенту выполнить его частное задание в тестовом звонке. "
    "Не оценивай ассистента, не придумывай факты организации и не выполняй никаких действий. "
    "Проверь, какие пункты задания клиент уже произнёс, а какие ещё не выполнены. "
    "Предложи только следующую короткую реплику или ожидание. "
    "Не засчитывай запланированную реплику как произнесённую. Задание и подсказки не зачитываются вслух. "
)


class CallerModel(StrEnum):
    REALTIME = "gpt-realtime-2.1"
    LIVE = "gpt-live-1.1"
    ELEVEN_MINI = "eleven_realtime_v1_mini"
    ELEVEN_MAX = "eleven_realtime_v1_max"


class CallerCoach(StrEnum):
    OFF = "off"
    MANAGED = "managed"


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
        self.segments: deque[tuple[str | None, int]] = deque()
        self.frame_spans: list[tuple[str | None, int, int]] = []
        self.played: dict[str, int] = {}
        self.last_item: str | None = None
        self.active = False
        self.transitions: list[dict] = []

    def append(self, pcm: bytes, item_id: str | None) -> None:
        if len(pcm) % 2:
            raise ValueError("PCM16 event contains an incomplete sample")
        if len(self.pending) + len(pcm) > self.max_bytes:
            raise BufferError("Caller harness playback queue exceeded its run budget")
        if not pcm:
            return
        if not self.active:
            prior = self.played.get(item_id, 0) if item_id is not None and item_id == self.last_item else 0
            self.played.clear()
            if item_id is not None:
                self.played[item_id] = prior
            self.active = True
            self.transitions.append({"type": "playback", "active": True})
        if item_id is not None:
            self.played.setdefault(item_id, 0)
        size = len(pcm)
        if self.segments and self.segments[-1][0] == item_id:
            _, prior = self.segments.pop()
            size += prior
        self.segments.append((item_id, size))
        self.pending.extend(pcm)
        self.last_item = item_id

    def frame(self, now: float) -> bytes:
        if not math.isfinite(now) or now < 0:
            raise ValueError("Playback time must be finite and non-negative")
        pcm = bytes(self.pending[:FRAME_BYTES])
        del self.pending[:FRAME_BYTES]
        self.frame_spans = []
        if pcm:
            self.playing_until = now + len(pcm) / (PCM_RATE * 2)
            remaining = len(pcm)
            while remaining:
                item_id, size = self.segments.popleft()
                consumed = min(remaining, size)
                self.frame_spans.append((item_id, len(pcm) - remaining, consumed))
                if item_id is not None:
                    self.played[item_id] += consumed
                remaining -= consumed
                if consumed < size:
                    self.segments.appendleft((item_id, size - consumed))
        elif self.active and now >= self.playing_until:
            self._utterance_ended(False)
        return pcm.ljust(FRAME_BYTES, b"\x00")

    def drained(self, now: float) -> bool:
        return not self.pending and now >= self.playing_until

    def clear(self) -> int:
        size = len(self.pending)
        self.pending.clear()
        self.segments.clear()
        if self.active:
            self._utterance_ended(True)
        self.played.clear()
        self.last_item = None
        return size

    def _utterance_ended(self, stopped: bool) -> None:
        self.active = False
        for item_id, played_bytes in self.played.items():
            self.transitions.append(
                {
                    "type": "playback_position",
                    "item_id": item_id,
                    "played_ms": played_bytes * 1000 // (PCM_RATE * 2),
                    "stopped": stopped,
                }
            )
        self.transitions.append({"type": "playback", "active": False})

    def discard_items(self, item_ids: set[str]) -> int:
        kept = bytearray()
        segments = deque()
        offset = 0
        for item_id, size in self.segments:
            if item_id not in item_ids:
                kept.extend(self.pending[offset : offset + size])
                segments.append((item_id, size))
            offset += size
        discarded = len(self.pending) - len(kept)
        self.pending = kept
        self.segments = segments
        return discarded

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


def live_session_start(instructions: str, voice: str, coach: CallerCoach) -> dict:
    match coach:
        case CallerCoach.OFF:
            delegation = {"type": "client"}
        case CallerCoach.MANAGED:
            delegation = {
                "type": "responses",
                "responses": {
                    "model": CALLER_COACH_MODEL,
                    "instructions": f"{COACH_INSTRUCTIONS}\nЧастное задание клиента:\n{instructions}",
                    "tools": [],
                    "tool_choice": "none",
                    "reasoning": {"effort": "low"},
                    "max_output_tokens": CALLER_COACH_OUTPUT_TOKENS,
                    "service_tier": "default",
                },
            }
        case _:
            raise ValueError("Unknown caller coaching mode")
    return {
        "type": "session.start",
        "session": {
            "model": CallerModel.LIVE.value,
            "instructions": instructions,
            "audio": {"format": {"type": "audio/pcm", "rate": PCM_RATE}, "output": {"voice": voice}},
            "delegation": delegation,
            "store": False,
        },
    }


def live_coach_cost(events: list[dict]) -> float | None:
    expected = {}
    for envelope in events:
        if envelope.get("type") != "session.delegation.created":
            continue
        delegation = envelope.get("delegation") or {}
        delegation_id, response_id = delegation.get("id"), delegation.get("response_id")
        if not delegation_id or not response_id or delegation.get("target") != "responses":
            return None
        if delegation_id in expected and expected[delegation_id] != response_id:
            return None
        expected[delegation_id] = response_id
    costs = {}
    for envelope in events:
        if envelope.get("type") != "response.event":
            continue
        event = envelope.get("event") or {}
        if event.get("type") not in {
            "response.completed",
            "response.failed",
            "response.incomplete",
            "response.cancelled",
        }:
            continue
        response = event.get("response") or {}
        response_id = response.get("id")
        if not response_id or expected.get(envelope.get("delegation_id")) != response_id:
            return None
        usage = response.get("usage")
        if response.get("model") != CALLER_COACH_MODEL or not isinstance(usage, dict):
            return None
        inputs, outputs = usage.get("input_tokens"), usage.get("output_tokens")
        details = usage.get("input_tokens_details") or {}
        cached, writes = details.get("cached_tokens"), details.get("cache_write_tokens")
        if any(type(value) is not int or value < 0 for value in (inputs, outputs, cached, writes)):
            return None
        if cached + writes > inputs:
            return None
        cost = (
            (inputs - cached - writes) * COACH_INPUT_USD_PER_MILLION
            + cached * COACH_CACHED_INPUT_USD_PER_MILLION
            + writes * COACH_CACHE_WRITE_USD_PER_MILLION
            + outputs * COACH_OUTPUT_USD_PER_MILLION
        ) / 1_000_000
        if response_id in costs and costs[response_id] != cost:
            return None
        costs[response_id] = cost
    return sum(costs.values()) if costs.keys() == set(expected.values()) else None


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
