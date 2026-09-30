import logging
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from src.ai.tool_call_parsing import RealtimeLeakGuard
from src.handlers.call_helpers.turn_patience import unfinished_caller_turn

logger = logging.getLogger(__name__)

PCM16_BYTES_PER_SAMPLE = 2
PATIENCE_HOLD_MS = 1200
PATIENCE_RELEASE_SLACK_SECONDS = 0.05
RECENT_PROVIDER_EVENTS = 12


@dataclass(frozen=True)
class ForwardAudio:
    delta: str


@dataclass(frozen=True)
class TruncateResponse:
    item_id: str
    audio_end_ms: int


@dataclass(frozen=True)
class CommitText:
    text: str
    citations: list | None
    interrupted: bool = False


Intent = ForwardAudio | TruncateResponse | CommitText


def truncate_command(intent: TruncateResponse) -> dict:
    return {
        "type": "conversation.item.truncate",
        "item_id": intent.item_id,
        "content_index": 0,
        "audio_end_ms": intent.audio_end_ms,
    }


async def send_truncate(
    ws: Any,
    intent: TruncateResponse,
    label: str,
    send: Callable[[Any, dict], Awaitable[None]],
) -> bool:
    if ws is None:
        return False
    try:
        await send(ws, truncate_command(intent))
    except Exception:
        logger.warning(f"{label} - could not cut the provider's audio at {intent.audio_end_ms}ms", exc_info=True)
        return False
    return True


class TurnEngine:
    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self.leak_guard = RealtimeLeakGuard()
        self.caller_speaking = False
        self.last_assistant_item: str | None = None
        self.discarded_item_id: str | None = None
        self.response_start_monotonic: float | None = None
        self.response_audio_bytes = 0
        self.playback_until = 0.0
        self.audio_forwarded = False
        self.last_audio_out_monotonic = 0.0
        self.last_provider_event_monotonic = 0.0
        self.last_provider_event_kind = ""
        self.last_response_request_monotonic = 0.0
        self.reply_requests_outstanding = 0
        self.response_in_flight = False
        self.heard_ms: int | None = None
        self.patience_deadline: float | None = None
        self.routing_pending = False
        self.held_item: str | None = None
        self.held_deltas: list[str] = []
        self.held_response_done = False
        self.held_commit: CommitText | None = None
        self.releasing_audio: list[Intent] | None = None
        self.release_failed = False
        self.condemn_response = False
        self.denial_suppressed = False
        self.awaiting_words = False
        self.awaiting_verdict = False
        self.recent_provider_events: deque[tuple[str, float]] = deque(maxlen=RECENT_PROVIDER_EVENTS)

    def on_text_delta(self, delta: str, tool_names: frozenset[str]) -> list[Intent]:
        self.leak_guard.feed_text_delta(delta, tool_names)
        if self.leak_guard.suppress_audio:
            self.suppress_audio()
        return []

    def on_response_started(self) -> None:
        self.leak_guard.reset()
        self.audio_forwarded = False
        self.heard_ms = None
        self.denial_suppressed = False
        self.condemn_response = False
        self.held_item = None
        self.held_deltas = []
        self.held_commit = None
        self.held_response_done = False
        self.releasing_audio = None
        self.release_failed = False
        self.awaiting_words = False

    def streamed_text(self) -> str:
        return self.leak_guard.buffer

    def suppress_audio(self) -> None:
        self.leak_guard.suppress_audio = True
        self.held_deltas = []
        self.held_commit = None

    def suppress_as_denial(self) -> None:
        self.suppress_audio()
        self.denial_suppressed = True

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
        if (
            self.held_item != item
            and self.releasing_audio is None
            and not self.audio_forwarded
            and not self.still_reaching_the_caller()
        ):
            self.last_assistant_item = None
            return None
        self.discarded_item_id = item
        self.last_assistant_item = None
        return item

    def on_caller_transcript(self, text: str) -> bool:
        if self.audio_forwarded or self.patience_deadline is not None:
            return False
        if not unfinished_caller_turn(text):
            return False
        self.patience_deadline = self._now() + PATIENCE_HOLD_MS / 1000
        return True

    def patience_active(self) -> bool:
        return self.patience_deadline is not None and self._now() < self.patience_deadline

    def gate_audio(self, item_id: str | None, delta: str) -> list[Intent] | None:
        if self.condemn_response:
            if item_id and item_id != self.discarded_item_id:
                self.condemn_response = False
                self.discarded_item_id = item_id
                return [TruncateResponse(item_id, 0)]
            return []
        if self.releasing_audio is not None:
            self.releasing_audio.append(ForwardAudio(delta))
            return []
        if (
            not self.patience_active()
            and not self.routing_pending
            and not self.awaiting_words
            and not self.awaiting_verdict
        ):
            return None
        return self.hold_audio(item_id, delta)

    def hold_audio(self, item_id: str | None, delta: str) -> list[Intent]:
        if item_id and item_id != self.held_item:
            self.held_item = item_id
            self.held_deltas = []
            self.last_assistant_item = item_id
            self.discarded_item_id = None
            self.response_start_monotonic = None
            self.response_audio_bytes = 0
            self.playback_until = 0.0
        self.held_deltas.append(delta)
        return []

    def hold_commit(self, text: str, citations: list | None, interrupted: bool) -> bool:
        if self.releasing_audio is not None:
            self.releasing_audio.append(CommitText(text, citations, interrupted))
            return True
        if not self.held_deltas:
            return False
        self.held_commit = CommitText(text, citations, interrupted)
        return True

    def release_due(self) -> list[Intent]:
        if (
            self.releasing_audio is not None
            or self.routing_pending
            or self.patience_active()
            or self.awaiting_words
            or self.awaiting_verdict
        ):
            return []
        if self.patience_deadline is None and not self.held_deltas:
            return []
        self.patience_deadline = None
        deltas, item = self.held_deltas, self.held_item
        self.held_deltas, self.held_item = [], None
        self.held_response_done = False
        commit = self.held_commit
        self.held_commit = None
        out: list[Intent] = []
        if deltas and not self.is_audio_dropped(item):
            self.last_assistant_item = item
            self.caller_speaking = False
            self.heard_ms = None
            self.response_start_monotonic = self._now()
            self.response_audio_bytes = 0
            self.playback_until = 0.0
            for delta in deltas:
                self.response_audio_bytes += _decoded_len(delta)
                out.append(ForwardAudio(delta))
            self.mark_audio_out()
            if commit is not None:
                out.append(commit)
        return out

    def on_audio_delta(self, item_id: str | None, delta: str) -> list[Intent]:
        if self.is_audio_dropped(item_id):
            return []
        gated = self.gate_audio(item_id, delta)
        if gated is not None:
            return gated
        self.account_audio_out(item_id, delta)
        return [ForwardAudio(delta)]

    def account_audio_out(self, item_id: str | None, delta: str) -> bool:
        started = self.begin_response(item_id)
        if started:
            self.caller_speaking = False
            self.response_start_monotonic = self._now()
            self.response_audio_bytes = 0
            self.heard_ms = None
            self.playback_until = 0.0
        self.response_audio_bytes += _decoded_len(delta)
        self.mark_audio_out()
        return started

    def mark_provider_event(self, kind: str) -> None:
        self.last_provider_event_monotonic = self._now()
        self.last_provider_event_kind = kind
        self.recent_provider_events.append((kind, self.last_provider_event_monotonic))
        if kind == "response.created":
            self.response_in_flight = True

    def mark_response_requested(self) -> None:
        self.last_response_request_monotonic = self._now()
        self.reply_requests_outstanding += 1

    def take_reply_request(self) -> bool:
        if not self.reply_requests_outstanding:
            return False
        self.reply_requests_outstanding -= 1
        return True

    def mark_audio_out(self) -> None:
        self.audio_forwarded = True
        self.last_audio_out_monotonic = self._now()

    def audio_reaches_caller(self) -> bool:
        return not self.release_failed and (
            self.audio_forwarded or bool(self.held_deltas) or self.releasing_audio is not None
        )

    def on_speech_started(self) -> list[TruncateResponse]:
        self.caller_speaking = True
        return self.discard_reply()

    def discard_reply(self) -> list[TruncateResponse]:
        routing_pending, self.routing_pending = self.routing_pending, False
        if (
            self.patience_deadline is not None
            or routing_pending
            or self.held_deltas
            or self.awaiting_words
            or self.awaiting_verdict
        ):
            self.patience_deadline = None
            self.awaiting_words = False
            self.awaiting_verdict = False
            self.held_commit = None
            held = self.held_item
            self.held_item = None
            self.held_deltas = []
            deferred_done = self.held_response_done
            self.held_response_done = False
            if held is not None:
                self.discarded_item_id = held
                self.last_assistant_item = None
                if deferred_done:
                    self.leak_guard.reset()
                    self.audio_forwarded = False
                return [TruncateResponse(held, 0)]
            if self.response_in_flight:
                self.condemn_response = True
            return []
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
        self.condemn_response = False
        if self.held_deltas or self.releasing_audio is not None:
            self.held_response_done = True
            if self.releasing_audio is None:
                self.leak_guard.reset()
            self.response_in_flight = False
            return
        self.leak_guard.reset()
        self.audio_forwarded = False
        self.heard_ms = None
        self.denial_suppressed = False
        if not self.still_reaching_the_caller():
            self.last_assistant_item = None
        self.response_in_flight = False

    def was_interrupted(self) -> bool:
        return self.heard_ms is not None

    def _now(self) -> float:
        return self._clock()

    def played_ms(self) -> int:
        if self.response_start_monotonic is None:
            return 0
        elapsed = self._now() - self.response_start_monotonic
        if self.playback_until > self.response_start_monotonic:
            elapsed = min(elapsed, self.playback_until - self.response_start_monotonic)
        return max(0, int(elapsed * 1000))

    def on_playback_position(self, item_id: str | None, played_ms: int) -> None:
        if not item_id or item_id != self.last_assistant_item or self.response_start_monotonic is None:
            return
        reported_until = self.response_start_monotonic + max(0, played_ms) / 1000.0
        if reported_until < self.playback_until:
            self.playback_until = reported_until

    def hold_playback_until(self, deadline: float) -> None:
        self.playback_until = max(self.playback_until, deadline)

    def still_reaching_the_caller(self) -> bool:
        return self._now() < self.playback_until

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
