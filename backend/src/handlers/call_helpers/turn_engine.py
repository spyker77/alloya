import time
from collections.abc import Callable
from dataclasses import dataclass

from src.ai.tool_call_parsing import RealtimeLeakGuard

PCM16_BYTES_PER_SAMPLE = 2


@dataclass(frozen=True)
class ForwardAudio:
    delta: str


@dataclass(frozen=True)
class TruncateResponse:
    item_id: str
    audio_end_ms: int


Intent = ForwardAudio | TruncateResponse


def truncate_command(intent: TruncateResponse) -> dict:
    return {
        "type": "conversation.item.truncate",
        "item_id": intent.item_id,
        "content_index": 0,
        "audio_end_ms": intent.audio_end_ms,
    }


class TurnEngine:
    """Pure turn-state machine for the realtime audio loop, shared by every transport.

    Consumes normalized provider events, mutates only its own turn state, and returns intents the host
    executes. Owns the barge-in / playback-clock / leaked-audio gating that was duplicated — and
    divergently buggy — across the telephony and browser handlers. No I/O, so it is exhaustively
    unit-testable; the clock is injected so timing is deterministic in tests.
    """

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        # clock=None → resolve time.monotonic() live at call time (so tests can monkeypatch it).
        self._clock = clock
        self.leak_guard = RealtimeLeakGuard()
        self.caller_speaking = False
        self.last_assistant_item: str | None = None
        self.discarded_item_id: str | None = None
        self.response_start_monotonic: float | None = None
        self.response_audio_bytes = 0
        self.audio_forwarded = False
        self.last_audio_out_monotonic = 0.0
        self.last_provider_event_monotonic = 0.0
        self.last_provider_event_kind = ""
        self.response_in_flight = False
        self.heard_ms: int | None = None

    def on_text_delta(self, delta: str, tool_names: frozenset[str]) -> list[Intent]:
        self.leak_guard.feed_text_delta(delta, tool_names)
        return []

    def is_audio_dropped(self, item_id: str | None) -> bool:
        return self.leak_guard.suppress_audio or (item_id is not None and item_id == self.discarded_item_id)

    def begin_response(self, item_id: str | None) -> bool:
        if item_id and item_id != self.last_assistant_item:
            self.last_assistant_item = item_id
            self.discarded_item_id = None
            return True
        return False

    def discard_active(self) -> str | None:
        item = self.last_assistant_item
        if item is None:
            return None
        self.discarded_item_id = item
        self.last_assistant_item = None
        return item

    def on_audio_delta(self, item_id: str | None, delta: str) -> list[Intent]:
        if self.is_audio_dropped(item_id):
            return []
        self.account_audio_out(item_id, delta)
        return [ForwardAudio(delta)]

    def account_audio_out(self, item_id: str | None, delta: str) -> bool:
        started = self.begin_response(item_id)
        if started:
            self.caller_speaking = False
            self.response_start_monotonic = self._now()
            self.response_audio_bytes = 0
        self.response_audio_bytes += _decoded_len(delta)
        self.mark_audio_out()
        return started

    def mark_provider_event(self, kind: str) -> None:
        self.last_provider_event_monotonic = self._now()
        self.last_provider_event_kind = kind
        if kind == "response.created":
            self.response_in_flight = True

    def mark_audio_out(self) -> None:
        self.audio_forwarded = True
        self.last_audio_out_monotonic = self._now()

    def on_speech_started(self) -> list[Intent]:
        self.caller_speaking = True
        item = self.discard_active()
        if item is None:
            return []
        self.heard_ms = self.played_ms()
        intent = TruncateResponse(item, self.heard_ms)
        self.response_start_monotonic = None
        return [intent]

    def on_speech_stopped(self) -> list[Intent]:
        self.caller_speaking = False
        return []

    def on_response_done(self) -> None:
        self.leak_guard.reset()
        self.audio_forwarded = False
        self.heard_ms = None
        self.last_assistant_item = None
        self.response_in_flight = False

    def was_interrupted(self) -> bool:
        return self.heard_ms is not None

    def _now(self) -> float:
        return self._clock() if self._clock is not None else time.monotonic()

    def played_ms(self) -> int:
        if self.response_start_monotonic is None:
            return 0
        return max(0, int((self._now() - self.response_start_monotonic) * 1000))

    def remaining_playback_ms(self, bytes_per_ms: float) -> int:
        if self.response_start_monotonic is None or self.response_audio_bytes <= 0:
            return 0
        total_ms = self.response_audio_bytes / bytes_per_ms
        return max(0, int(total_ms - self.played_ms()))

    def playback_end_monotonic(self, bytes_per_ms: float) -> float:
        if self.response_start_monotonic is None or self.response_audio_bytes <= 0:
            return 0.0
        return self.response_start_monotonic + (self.response_audio_bytes / bytes_per_ms) / 1000


def _decoded_len(b64: str) -> int:
    return len(b64) // 4 * 3 - b64[-2:].count("=")
