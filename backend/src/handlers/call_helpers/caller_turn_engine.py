from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from src.enums.assistant import EndpointReasonEnum
from src.handlers.call_helpers.constants import (
    CALL_VAD_SILENCE_EXTENSION_MS,
    CALL_VAD_SILENCE_MS,
    MANUAL_BARGE_IN_MIN_VOICE_MS,
    MANUAL_ENDPOINT_SILENCE_MS,
    MANUAL_MIC_BUFFER_FRAMES,
    MANUAL_MISSED_ENDPOINT_RESCORE_MS,
    MANUAL_PROVISIONAL_WAIT_MS,
    MANUAL_REASK_AFTER_MS,
    MANUAL_RESUME_AFTER_COMMIT_MS,
    MANUAL_SPECULATIVE_SILENCE_MS,
    MANUAL_SPEECH_LOOKBACK_MS,
    MANUAL_SPEECH_ONSET_MS,
    eou_rung_thresholds,
)

EOU_WINDOW_SECONDS = 8.0
CLOCK_EPSILON_SECONDS = 1e-6
QUIET_LISTENING_PREFIX_MS = 2000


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
    speech_frames: int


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
    provisional: bool
    started_at: float | None


@dataclass(frozen=True)
class ConfirmCallerTurn:
    reason: EndpointReasonEnum
    probability: float
    rescores: int
    spoke_at: float


@dataclass(frozen=True)
class RequestReply:
    kind: ReplyKindEnum
    endpoint_uncertain: bool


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


@dataclass(frozen=True)
class StopSelfSpeech:
    pass


@dataclass(frozen=True)
class YieldOwnSpeech:
    pass


@dataclass(frozen=True)
class ResetCallerVoiceSource:
    pass


@dataclass(frozen=True)
class ProvisionalTurnLapsed:
    pass


CallerIntent = (
    ForwardCallerAudio
    | ScoreEndpoint
    | CommitCallerTurn
    | ConfirmCallerTurn
    | RequestReply
    | MarkSpeechStopped
    | NotifyCallerSpeaking
    | CallerResumedAfterCommit
    | StopSelfSpeech
    | YieldOwnSpeech
    | ResetCallerVoiceSource
    | ProvisionalTurnLapsed
)

HOLDING_STATES = frozenset({CallerTurnState.AWAITING_REPLY, CallerTurnState.SELF_SPEAKING})


@dataclass
class CallerTurnEngine:
    clock: Callable[[], float]
    echo_free_input: bool
    reasks_unanswered_requests: bool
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
    _last_probability: float | None = None
    _reask_at: float = 0.0
    _reasked: bool = False
    _window: deque[bytes] = field(default_factory=deque, repr=False)
    _held: deque[tuple[float, bytes, bool]] = field(
        default_factory=lambda: deque(maxlen=MANUAL_MIC_BUFFER_FRAMES), repr=False
    )
    _barge_started_at: float | None = None
    _barge: deque[bytes] = field(default_factory=lambda: deque(maxlen=MANUAL_MIC_BUFFER_FRAMES), repr=False)
    _clip_playing: bool = False
    _playout_active: bool = False
    _began_through_clip: bool = False
    _provisional: tuple[EndpointReasonEnum, float, int, float, float] | None = None
    _provisional_until: float = 0.0
    _speaking_since: float | None = None
    _pending_continuation: bool = False

    @property
    def own_speech_open(self) -> bool:
        return self._clip_playing or self._playout_active

    @property
    def listening_through_own_speech(self) -> bool:
        return self.own_speech_open and not self.echo_free_input

    @property
    def provisional_pending(self) -> bool:
        return self._provisional is not None

    @property
    def voice_active(self) -> bool:
        return self.state in (CallerTurnState.SPEAKING, CallerTurnState.ENDPOINTING)

    @property
    def voice_through_own_speech(self) -> bool:
        return self.voice_active and self._began_through_clip

    def caller_audio(self, pcm: bytes, rate: int) -> list[CallerIntent]:
        self.rate = rate
        if self._barge_started_at is not None:
            self._barge.append(pcm)
            if self.clock() + CLOCK_EPSILON_SECONDS < self._barge_started_at + MANUAL_BARGE_IN_MIN_VOICE_MS / 1000:
                return []
            return [StopSelfSpeech(), *self._release_pending_speech(rate)]
        if not self.voice_active:
            quiet = (
                self.state is CallerTurnState.LISTENING and not self.own_speech_open and not self.provisional_pending
            )
            self._held.append((self.clock(), pcm, quiet))
            return self.tick()
        speech_frames = len(self._onset_frames()) + 1 if self.state is CallerTurnState.SPEAKING else 0
        frames = (*self._take_held(), pcm)
        for frame in frames:
            self._remember(frame, rate)
        return [ForwardCallerAudio(frames, rate, speech_frames), *self.tick()]

    def _release_pending_speech(self, rate: int) -> list[CallerIntent]:
        frames = tuple(self._barge)
        started_at = self.clock() if self._barge_started_at is None else self._barge_started_at
        if self._speaking_since is None:
            self._speaking_since = started_at
        self._clear_barge()
        self._held.clear()
        resumed = self._note_resume(started_at)
        self.state = CallerTurnState.SPEAKING
        self._reset_endpointing()
        self._window.clear()
        for frame in frames:
            self._remember(frame, rate)
        return [
            *([] if self._began_through_clip else [NotifyCallerSpeaking(True)]),
            *([ForwardCallerAudio(frames, rate, len(frames))] if frames else []),
            *resumed,
        ]

    def _open_barge(self) -> None:
        self._barge_started_at = self.clock()
        self._barge.clear()
        self._barge.extend(self._onset_frames())

    def _onset_frames(self) -> list[bytes]:
        if self.rate <= 0:
            return []
        frames: list[bytes] = []
        remaining = self.rate * MANUAL_SPEECH_LOOKBACK_MS // 1000 * 2
        for _, frame, _ in reversed(self._held):
            if not remaining:
                break
            kept = frame[-remaining:]
            frames.append(kept)
            remaining -= len(kept)
        frames.reverse()
        return frames

    def _clear_barge(self) -> None:
        self._barge_started_at = None
        self._barge.clear()

    def tick(self) -> list[CallerIntent]:
        now = self.clock()
        if self._provisional is not None and now + CLOCK_EPSILON_SECONDS >= self._provisional_until:
            return [*self.void_provisional_turn(), ProvisionalTurnLapsed()]
        if self.state is CallerTurnState.ENDPOINTING:
            return self._advance_endpointing(now)
        if self.state is CallerTurnState.AWAITING_REPLY:
            return self._advance_awaiting_reply(now)
        return []

    @property
    def cap_at(self) -> float:
        if self._began_through_clip:
            return self._cap_at
        if self._last_probability is not None and self._last_probability < eou_rung_thresholds()[-1]:
            return self._cap_at + CALL_VAD_SILENCE_EXTENSION_MS / 1000
        return self._cap_at

    def _advance_endpointing(self, now: float) -> list[CallerIntent]:
        if self.provisional_pending:
            return []
        if now + CLOCK_EPSILON_SECONDS >= self.cap_at:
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
        if not self.reasks_unanswered_requests or self._reasked or now < self._reask_at:
            return []
        self._reasked = True
        return [RequestReply(ReplyKindEnum.REASK, False)]

    def _reset_endpointing(self) -> None:
        self.score_in_flight = None
        self.speculative_verdict = None
        self._last_probability = None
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
        if self.echo_free_input:
            if self.state is CallerTurnState.SELF_SPEAKING:
                self._open_barge()
                return []
        elif self.own_speech_open and (self.state is CallerTurnState.SELF_SPEAKING or not self.voice_active):
            self.state = CallerTurnState.SPEAKING
            self._began_through_clip = True
            if self._speaking_since is None:
                self._speaking_since = self.clock()
            self._reset_endpointing()
            onset = self._onset_frames()
            self._held.clear()
            self._held.extend((self.clock(), frame, False) for frame in onset)
            return []
        now = self.clock()
        if self._began_through_clip and not self.own_speech_open:
            self._began_through_clip = False
            self._invalidate_endpointing()
        pending = self._release_held_continuation()
        resumed = self._note_resume(now)
        self.state = CallerTurnState.SPEAKING
        if self._speaking_since is None:
            self._speaking_since = now
        self._reset_endpointing()
        return resumed if self._began_through_clip else [NotifyCallerSpeaking(True), *resumed, *pending]

    def _release_held_continuation(self) -> list[CallerIntent]:
        eligible, self._pending_continuation = self._pending_continuation, False
        quiet = self.state is CallerTurnState.LISTENING and not self.provisional_pending
        if (
            not (quiet or (eligible and self.state is CallerTurnState.AWAITING_REPLY))
            or self.own_speech_open
            or not self._held
        ):
            return []
        onset = tuple(self._onset_frames())
        onset_bytes = sum(map(len, onset))
        remaining = sum(len(frame) for _, frame, _ in self._held) - onset_bytes
        prefix = []
        for at, frame, fresh_quiet in self._held:
            if remaining <= 0:
                break
            kept = frame[:remaining]
            remaining -= len(kept)
            if not quiet or (
                fresh_quiet and at + QUIET_LISTENING_PREFIX_MS / 1000 + CLOCK_EPSILON_SECONDS >= self.clock()
            ):
                prefix.append(kept)
        if quiet:
            bounded = []
            remaining = self.rate * QUIET_LISTENING_PREFIX_MS // 1000 * 2 - onset_bytes
            for frame in reversed(prefix):
                if remaining <= 0:
                    break
                kept = frame[-remaining:]
                bounded.append(kept)
                remaining -= len(kept)
            prefix = list(reversed(bounded))
            if not prefix:
                return []
        frames = (*prefix, *onset)
        self._held.clear()
        for frame in frames:
            self._remember(frame, self.rate)
        return [ForwardCallerAudio(frames, self.rate, len(onset))]

    def _note_resume(self, at: float) -> list[CallerIntent]:
        if self.committed_at is None or self.committed_reason is None:
            return []
        after_ms = (at - self.committed_at) * 1000
        reason, self.committed_reason, self.committed_at = self.committed_reason, None, None
        window_ms = CALL_VAD_SILENCE_EXTENSION_MS if reason is EndpointReasonEnum.CAP else MANUAL_RESUME_AFTER_COMMIT_MS
        if after_ms > window_ms:
            return []
        rung = self.rescores if reason is not EndpointReasonEnum.CAP else None
        return [CallerResumedAfterCommit(reason, after_ms, rung)]

    def voice_ended(self) -> list[CallerIntent]:
        if self.state is CallerTurnState.SELF_SPEAKING:
            if self._barge_started_at is not None:
                self._began_through_clip = True
                self._speaking_since = self._barge_started_at
                return [*self._release_pending_speech(self.rate), *self.voice_ended()]
            self._clear_barge()
            self._held.clear()
            return []
        if self.state is not CallerTurnState.SPEAKING:
            return []
        now = self.clock()
        self.state = CallerTurnState.ENDPOINTING
        self.vad_closed_at = now
        self.rescores = 0
        if self._next_score_at is None:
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
        if self.score_in_flight is not None or self.provisional_pending:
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
        if self.score_in_flight is None or score_id != self.score_in_flight:
            return []
        self.score_in_flight = None
        return self.tick()

    def endpoint_scored(self, score_id: int, complete: bool, probability: float) -> list[CallerIntent]:
        if self.score_in_flight is None or score_id != self.score_in_flight:
            return []
        if self.state is CallerTurnState.SPEAKING:
            self.score_in_flight = None
            self.speculative_verdict = (complete, probability)
            self._last_probability = probability
            return []
        if self.state is not CallerTurnState.ENDPOINTING:
            return []
        self.score_in_flight = None
        self._last_probability = probability
        if not complete:
            self.rescores += 1
            return []
        reason = EndpointReasonEnum.MODEL if self.rescores == 0 else EndpointReasonEnum.RESCORE
        return self._commit(reason, probability)

    def _commit(self, reason: EndpointReasonEnum, probability: float) -> list[CallerIntent]:
        now = self.clock()
        started_at = self._speaking_since
        spoke_at = self.vad_closed_at if started_at is None else started_at
        if started_at is not None:
            started_at -= MANUAL_SPEECH_ONSET_MS / 1000
        self._speaking_since = None
        provisional = self._began_through_clip
        self._pending_continuation = not provisional
        self._began_through_clip = False
        self.state = CallerTurnState.SELF_SPEAKING if provisional else CallerTurnState.AWAITING_REPLY
        self.score_in_flight = None
        self._next_score_at = None
        self._silence_started_at = None
        self.committed_at = now
        self.committed_reason = reason
        self._reask_at = now + MANUAL_REASK_AFTER_MS / 1000
        self._reasked = False
        self._window.clear()
        request = RequestReply(ReplyKindEnum.TURN, reason is EndpointReasonEnum.CAP)
        if provisional:
            self._provisional = (reason, probability, self.rescores, self.vad_closed_at, spoke_at)
            self._provisional_until = now + MANUAL_PROVISIONAL_WAIT_MS / 1000
            return [CommitCallerTurn(reason, probability, self.vad_closed_at, self.rescores, True, started_at), request]
        return [
            MarkSpeechStopped(self.vad_closed_at, MANUAL_ENDPOINT_SILENCE_MS),
            CommitCallerTurn(reason, probability, self.vad_closed_at, self.rescores, False, started_at),
            request,
        ]

    def confirm_provisional_turn(self) -> list[CallerIntent]:
        if self._provisional is None:
            return []
        reason, probability, rescores, vad_closed_at, spoke_at = self._provisional
        self._provisional = None
        confirmed = ConfirmCallerTurn(reason, probability, rescores, spoke_at)
        if self.voice_active:
            return [
                NotifyCallerSpeaking(True),
                *([NotifyCallerSpeaking(False)] if self.state is CallerTurnState.ENDPOINTING else []),
                confirmed,
            ]
        if not self.own_speech_open:
            if self.state is CallerTurnState.SELF_SPEAKING:
                self.state = CallerTurnState.AWAITING_REPLY
            return [MarkSpeechStopped(vad_closed_at, MANUAL_ENDPOINT_SILENCE_MS), confirmed]
        return [YieldOwnSpeech(), MarkSpeechStopped(vad_closed_at, MANUAL_ENDPOINT_SILENCE_MS), confirmed]

    def void_provisional_turn(self) -> list[CallerIntent]:
        if self._provisional is None:
            return []
        self._provisional = None
        self.committed_at = None
        self.committed_reason = None
        if self.state in HOLDING_STATES:
            self._window.clear()
            self.state = CallerTurnState.SELF_SPEAKING if self.own_speech_open else CallerTurnState.LISTENING
        return []

    def session_replaced(self) -> None:
        self._pending_continuation = False
        self._held.clear()
        now = self.clock()
        self._reasked = True
        if self.score_in_flight is not None:
            self.score_in_flight = None
            self._next_score_at = now
        if self._provisional is not None:
            self._provisional_until = now + MANUAL_PROVISIONAL_WAIT_MS / 1000
        if self.state is CallerTurnState.AWAITING_REPLY:
            self.state = CallerTurnState.LISTENING

    def reply_requested(self) -> None:
        if not self._reasked:
            self._reask_at = self.clock() + MANUAL_REASK_AFTER_MS / 1000

    def reply_started(self) -> None:
        if self.state is CallerTurnState.LISTENING:
            self._pending_continuation = False
            self.state = CallerTurnState.AWAITING_REPLY
        self._reasked = True

    def reply_finished(self) -> list[CallerIntent]:
        self._pending_continuation = False
        if self.state is not CallerTurnState.AWAITING_REPLY:
            return []
        self.state = CallerTurnState.LISTENING
        self._reasked = True
        return []

    def self_speech_started(self) -> None:
        self._pending_continuation = False
        self._clip_playing = True
        if self.state is CallerTurnState.SELF_SPEAKING:
            return
        if self.state in (CallerTurnState.SPEAKING, CallerTurnState.ENDPOINTING) and not self.echo_free_input:
            return
        self.state = CallerTurnState.SELF_SPEAKING
        self._window.clear()
        self._held.clear()
        self._clear_barge()
        self._silence_started_at = None

    def playout_started(self) -> None:
        self._pending_continuation = False
        self._playout_active = True
        if self.state in (CallerTurnState.SPEAKING, CallerTurnState.ENDPOINTING):
            return
        if self.state is CallerTurnState.SELF_SPEAKING:
            return
        self.state = CallerTurnState.SELF_SPEAKING
        self._window.clear()
        self._held.clear()
        self._clear_barge()
        self._silence_started_at = None

    def playout_finished(self) -> list[CallerIntent]:
        self._playout_active = False
        return self._own_speech_finished()

    def self_speech_finished(self) -> list[CallerIntent]:
        self._clip_playing = False
        return self._own_speech_finished()

    def _own_speech_finished(self) -> list[CallerIntent]:
        if self.own_speech_open or self.state is not CallerTurnState.SELF_SPEAKING:
            return []
        if self._barge_started_at is not None:
            return self._release_pending_speech(self.rate)
        self._began_through_clip = False
        self.state = CallerTurnState.LISTENING
        onset = self._onset_frames()
        self._held.clear()
        self._held.extend((self.clock(), frame, False) for frame in onset)
        self._invalidate_endpointing()
        return [] if self.echo_free_input else [ResetCallerVoiceSource()]

    def _take_held(self) -> tuple[bytes, ...]:
        frames = tuple(self._onset_frames())
        self._held.clear()
        return frames

    def _remember(self, pcm: bytes, rate: int) -> None:
        self._window.append(pcm)
        excess = sum(map(len, self._window)) - int(EOU_WINDOW_SECONDS * rate * 2)
        while excess > 0:
            frame = self._window.popleft()
            if len(frame) > excess:
                self._window.appendleft(frame[excess:])
            excess -= len(frame)
