from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from src.enums.assistant import EndpointReasonEnum
from src.handlers.call_helpers.constants import (
    CALL_VAD_SILENCE_MS,
    MANUAL_ENDPOINT_SILENCE_MS,
    MANUAL_MIC_BUFFER_FRAMES,
    MANUAL_MISSED_ENDPOINT_RESCORE_MS,
    MANUAL_REASK_AFTER_MS,
    MANUAL_RESUME_AFTER_COMMIT_MS,
    MANUAL_SPECULATIVE_SILENCE_MS,
    eou_rung_thresholds,
)

EOU_WINDOW_SECONDS = 8.0
CLOCK_EPSILON_SECONDS = 1e-6  # Remains representable over long monotonic uptimes.


class CallerTurnState(StrEnum):
    LISTENING = "listening"
    SPEAKING = "speaking"
    ENDPOINTING = "endpointing"
    AWAITING_REPLY = "awaiting_reply"
    SELF_SPEAKING = "self_speaking"


class ReplyKindEnum(StrEnum):
    TURN = "turn"
    REASK = "reask"


@dataclass(frozen=True)
class ForwardCallerAudio:
    frames: tuple[bytes, ...]
    rate: int


@dataclass(frozen=True)
class ScoreEndpoint:
    score_id: int
    rung: int
    frames: tuple[bytes, ...]
    rate: int
    threshold: float


@dataclass(frozen=True)
class CommitCallerTurn:
    reason: EndpointReasonEnum
    probability: float
    vad_closed_at: float
    rescores: int


@dataclass(frozen=True)
class RequestReply:
    kind: ReplyKindEnum


@dataclass(frozen=True)
class MarkSpeechStopped:
    at: float
    silence_window_ms: int


@dataclass(frozen=True)
class NotifyCallerSpeaking:
    speaking: bool


@dataclass(frozen=True)
class CallerResumedAfterCommit:
    reason: EndpointReasonEnum
    after_ms: float
    rung: int | None


CallerIntent = (
    ForwardCallerAudio
    | ScoreEndpoint
    | CommitCallerTurn
    | RequestReply
    | MarkSpeechStopped
    | NotifyCallerSpeaking
    | CallerResumedAfterCommit
)

HOLDING_STATES = frozenset({CallerTurnState.AWAITING_REPLY, CallerTurnState.SELF_SPEAKING})


@dataclass
class CallerTurnEngine:
    clock: Callable[[], float]
    state: CallerTurnState = CallerTurnState.LISTENING
    rate: int = 0
    rescores: int = 0
    vad_closed_at: float = 0.0
    speculative_verdict: tuple[bool, float] | None = None
    committed_at: float | None = None
    committed_reason: EndpointReasonEnum | None = None
    _score_id: int = 0
    score_in_flight: int | None = None
    _next_score_at: float | None = None
    _silence_started_at: float | None = None
    _cap_at: float = 0.0
    _reask_at: float = 0.0
    _reasked: bool = False
    _window: deque[bytes] = field(default_factory=deque, repr=False)
    _held: deque[bytes] = field(default_factory=lambda: deque(maxlen=MANUAL_MIC_BUFFER_FRAMES), repr=False)

    def caller_audio(self, pcm: bytes, rate: int) -> list[CallerIntent]:
        self.rate = rate
        if self.state in HOLDING_STATES:
            self._held.append(pcm)
            return self.tick()
        self._remember(pcm, rate)
        frames = (*self._take_held(), pcm)
        return [ForwardCallerAudio(frames, rate), *self.tick()]

    def tick(self) -> list[CallerIntent]:
        now = self.clock()
        if self.state is CallerTurnState.ENDPOINTING:
            return self._advance_endpointing(now)
        if self.state is CallerTurnState.AWAITING_REPLY:
            return self._advance_awaiting_reply(now)
        return []

    def _advance_endpointing(self, now: float) -> list[CallerIntent]:
        if now + CLOCK_EPSILON_SECONDS >= self._cap_at:
            return self._commit(EndpointReasonEnum.CAP, 0.0)
        if (
            self.score_in_flight is not None
            or self._next_score_at is None
            or now + CLOCK_EPSILON_SECONDS < self._next_score_at
        ):
            return []
        if self.rescores >= len(eou_rung_thresholds()):
            return []
        return [self._request_score()]

    def _request_score(self) -> ScoreEndpoint:
        self._score_id += 1
        self.score_in_flight = self._score_id
        self._next_score_at = self.clock() + MANUAL_MISSED_ENDPOINT_RESCORE_MS / 1000
        schedule = eou_rung_thresholds()
        return ScoreEndpoint(
            self._score_id,
            self.rescores,
            tuple(self._window),
            self.rate,
            schedule[self.rescores],
        )

    def _advance_awaiting_reply(self, now: float) -> list[CallerIntent]:
        if self._reasked or now < self._reask_at:
            return []
        self._reasked = True
        return [RequestReply(ReplyKindEnum.REASK)]

    def _reset_endpointing(self) -> None:
        self.score_in_flight = None
        self.speculative_verdict = None
        self.rescores = 0
        self._next_score_at = None
        self._silence_started_at = None

    def _invalidate_endpointing(self) -> None:
        self._score_id += 1
        self._reset_endpointing()

    def voice_started(self) -> list[CallerIntent]:
        if self.state is CallerTurnState.SPEAKING:
            self._invalidate_endpointing()
            return []
        if self.state is CallerTurnState.SELF_SPEAKING:
            return []
        resumed = self._note_resume()
        self.state = CallerTurnState.SPEAKING
        self._reset_endpointing()
        return [NotifyCallerSpeaking(True), *resumed]

    def _note_resume(self) -> list[CallerIntent]:
        if self.committed_at is None or self.committed_reason is None:
            return []
        after_ms = (self.clock() - self.committed_at) * 1000
        reason, self.committed_reason, self.committed_at = self.committed_reason, None, None
        if after_ms > MANUAL_RESUME_AFTER_COMMIT_MS:
            return []
        rung = self.rescores if reason is not EndpointReasonEnum.CAP else None
        return [CallerResumedAfterCommit(reason, after_ms, rung)]

    def voice_ended(self) -> list[CallerIntent]:
        if self.state is not CallerTurnState.SPEAKING:
            return []
        now = self.clock()
        self.state = CallerTurnState.ENDPOINTING
        self.vad_closed_at = now
        self.rescores = 0
        if self._next_score_at is None:  # a leg may report SPEECH_ENDED without the speculative-silence event
            self._next_score_at = now
        silence_started_at = self._silence_started_at
        if silence_started_at is None:
            silence_started_at = now - MANUAL_ENDPOINT_SILENCE_MS / 1000
        self._cap_at = silence_started_at + CALL_VAD_SILENCE_MS / 1000
        settled = self._settle_speculative()
        return [NotifyCallerSpeaking(False), *(settled if settled else self._advance_endpointing(now))]

    def silence_began(self) -> list[CallerIntent]:
        if self.state is not CallerTurnState.SPEAKING:
            return []
        self._silence_started_at = self.clock() - MANUAL_SPECULATIVE_SILENCE_MS / 1000
        self.speculative_verdict = None
        if self.score_in_flight is not None:
            return []
        return [self._request_score()]

    def _settle_speculative(self) -> list[CallerIntent]:
        verdict, self.speculative_verdict = self.speculative_verdict, None
        if verdict is None:
            return []
        complete, probability = verdict
        if not complete:
            self.rescores += 1
            return []
        return self._commit(EndpointReasonEnum.MODEL, probability)

    def score_failed(self, score_id: int) -> list[CallerIntent]:
        if score_id != self.score_in_flight:
            return []
        self.score_in_flight = None
        return self.tick()

    def endpoint_scored(self, score_id: int, complete: bool, probability: float) -> list[CallerIntent]:
        if score_id != self.score_in_flight:
            return []
        if self.state is CallerTurnState.SPEAKING:
            self.score_in_flight = None
            self.speculative_verdict = (complete, probability)
            return []
        if self.state is not CallerTurnState.ENDPOINTING:
            return []
        self.score_in_flight = None
        if not complete:
            self.rescores += 1
            return []
        reason = EndpointReasonEnum.MODEL if self.rescores == 0 else EndpointReasonEnum.RESCORE
        return self._commit(reason, probability)

    def _commit(self, reason: EndpointReasonEnum, probability: float) -> list[CallerIntent]:
        now = self.clock()
        self.state = CallerTurnState.AWAITING_REPLY
        self.score_in_flight = None
        self._next_score_at = None
        self._silence_started_at = None
        self.committed_at = now
        self.committed_reason = reason
        self._reask_at = now + MANUAL_REASK_AFTER_MS / 1000
        self._reasked = False
        self._window.clear()
        return [
            MarkSpeechStopped(self.vad_closed_at, MANUAL_ENDPOINT_SILENCE_MS),
            CommitCallerTurn(reason, probability, self.vad_closed_at, self.rescores),
            RequestReply(ReplyKindEnum.TURN),
        ]

    def reply_started(self) -> None:
        if self.state is CallerTurnState.LISTENING:
            self.state = CallerTurnState.AWAITING_REPLY
        self._reasked = True

    def reply_finished(self) -> list[CallerIntent]:
        if self.state is not CallerTurnState.AWAITING_REPLY:
            return []
        self.state = CallerTurnState.LISTENING
        self._reasked = True
        return []

    def self_speech_started(self) -> None:
        self.state = CallerTurnState.SELF_SPEAKING
        self._window.clear()
        self._held.clear()
        self._silence_started_at = None

    def self_speech_finished(self) -> list[CallerIntent]:
        if self.state is not CallerTurnState.SELF_SPEAKING:
            return []
        self.state = CallerTurnState.LISTENING
        self._held.clear()
        self._invalidate_endpointing()
        return []

    def _take_held(self) -> tuple[bytes, ...]:
        frames = tuple(self._held)
        self._held.clear()
        return frames

    def _remember(self, pcm: bytes, rate: int) -> None:
        self._window.append(pcm)
        frame_seconds = len(pcm) / 2 / rate
        if frame_seconds <= 0:
            return
        while len(self._window) * frame_seconds > EOU_WINDOW_SECONDS:
            self._window.popleft()
