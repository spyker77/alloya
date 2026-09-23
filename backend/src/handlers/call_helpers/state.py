import asyncio
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from src.ai.models import Unit
from src.config import CONFIG
from src.handlers.call_helpers.constants import CALL_VAD_SILENCE_MS, LIMITS
from src.handlers.call_helpers.messages import MessageInput


class HeardSourceEnum(StrEnum):
    PROVIDER = "provider"
    OFF_BAND_ANSWER = "off_band_answer"
    FILLER = "filler"
    CHECK_IN = "check_in"
    REPEAT_REQUEST = "repeat_request"
    ROUTE_ANNOUNCEMENT = "route_announcement"
    NOTICE = "notice"


ANSWER_SOURCES = frozenset({HeardSourceEnum.PROVIDER, HeardSourceEnum.OFF_BAND_ANSWER})


@dataclass
class TurnLatency:
    turn_index: int
    speech_stopped_at: float
    first_audio_at: float | None = None
    first_audio_source: HeardSourceEnum | None = None
    first_audio_ms: float | None = None
    answer_at: float | None = None
    answer_source: HeardSourceEnum | None = None
    inference_ms: float | None = None
    felt_ms: float | None = None


@dataclass
class TurnLatencyTracker:
    turns: list[TurnLatency] = field(default_factory=list)
    tool_timings: dict[int, dict] = field(default_factory=dict)
    vad_window_ms: float = float(CALL_VAD_SILENCE_MS)
    _awaiting_answer: TurnLatency | None = None

    def mark_speech_stopped(self, mono_now: float) -> None:
        turn = TurnLatency(turn_index=len(self.turns), speech_stopped_at=mono_now)
        self.turns.append(turn)
        self._awaiting_answer = turn

    def mark_first_audio(self, mono_now: float, source: HeardSourceEnum) -> TurnLatency | None:
        turn = self._awaiting_answer
        if turn is None:
            return None
        if turn.first_audio_at is None:
            turn.first_audio_at = mono_now
            turn.first_audio_source = source
            turn.first_audio_ms = round((mono_now - turn.speech_stopped_at) * 1000.0, 1)
        if source not in ANSWER_SOURCES:
            return None
        self._awaiting_answer = None
        inference_ms = (mono_now - turn.speech_stopped_at) * 1000.0
        turn.answer_at = mono_now
        turn.answer_source = source
        turn.inference_ms = round(inference_ms, 1)
        turn.felt_ms = round(inference_ms + self.vad_window_ms, 1)
        return turn

    def record_tool_timing(self, timing: dict) -> None:
        turn_index = self._awaiting_answer.turn_index if self._awaiting_answer is not None else len(self.turns)
        self.tool_timings[turn_index] = timing

    @staticmethod
    def _stats(values: list[float]) -> dict:
        return {
            "values_ms": values,
            "min": round(min(values), 1),
            "max": round(max(values), 1),
            "mean": round(statistics.mean(values), 1),
            "median": round(statistics.median(values), 1),
        }

    @staticmethod
    def _empty_stats() -> dict:
        return {"values_ms": [], "min": 0.0, "max": 0.0, "mean": 0.0, "median": 0.0}

    def to_summary(self) -> dict:
        answered = [t for t in self.turns if t.inference_ms is not None and t.felt_ms is not None]
        heard = [t for t in self.turns if t.first_audio_ms is not None]
        base: dict = {
            "turn_count": len(self.turns),
            "unanswered": len(self.turns) - len(answered),
            "inference": self._stats([t.inference_ms for t in answered]) if answered else self._empty_stats(),
            "felt": self._stats([t.felt_ms for t in answered]) if answered else self._empty_stats(),
            "first_audio": self._stats([t.first_audio_ms for t in heard]) if heard else self._empty_stats(),
            "sources": {
                "first_audio": dict(Counter(str(t.first_audio_source) for t in heard)),
                "answer": dict(Counter(str(t.answer_source) for t in answered)),
            },
            "turns": [
                {
                    "speech_stopped_at_ms": int(t.speech_stopped_at * 1000),
                    "first_audio_at_ms": int(t.first_audio_at * 1000) if t.first_audio_at is not None else None,
                    "first_audio_source": str(t.first_audio_source) if t.first_audio_source is not None else None,
                    "answer_at_ms": int(t.answer_at * 1000) if t.answer_at is not None else None,
                    "answer_source": str(t.answer_source) if t.answer_source is not None else None,
                }
                for t in self.turns
            ],
        }
        if self.tool_timings:
            base["tool_timings"] = self.tool_timings
        return base


@dataclass(frozen=True)
class Handover:
    to: str
    started_monotonic: float
    recording_offset_ms: int | None


@dataclass
class SpeechState:
    started_count: int = 0
    last_speech_start_offset_ms: int | None = None
    last_speech_end_monotonic: float = 0.0


@dataclass(slots=True, kw_only=True)
class ConversationState:
    messages: list[MessageInput] = field(default_factory=list)
    response_start_offset_ms: int | None = None
    waiting_for_initial_greeting: bool = False
    finalized: bool = False
    monitoring: bool = False
    turn_latency: TurnLatencyTracker = field(default_factory=TurnLatencyTracker)
    caller_turn_reasons: Counter[str] = field(default_factory=Counter)
    caller_turn_rungs: Counter[str] = field(default_factory=Counter)
    caller_eou_score_rungs: Counter[str] = field(default_factory=Counter)
    caller_resumed_after_commit: Counter[str] = field(default_factory=Counter)

    def turn_summary(self) -> dict[str, object]:
        return {
            "turn_latency": self.turn_latency.to_summary(),
            "caller_turns": dict(self.caller_turn_reasons),
            "caller_turn_rungs": dict(self.caller_turn_rungs),
            "caller_eou_scores": dict(self.caller_eou_score_rungs),
            "caller_resumed_after_commit": dict(self.caller_resumed_after_commit),
            "eou_rung_thresholds": list(CONFIG.EOU_RUNG_THRESHOLDS),
        }


@dataclass(slots=True)
class CallState(ConversationState):
    latest_media_timestamp: int = 0
    marks_pending: int = 0
    response_start_timestamp: int | None = None
    call_start_time: datetime | None = None
    call_end_time: datetime | None = None
    speech: SpeechState = field(default_factory=SpeechState)
    last_running_cost_monotonic: float = 0.0
    handover: Handover | None = None
    concurrency: dict[str, int] | None = None


@dataclass
class HangupState:
    requested: bool = False
    closing: bool = False
    request_time_monotonic: float = 0.0
    attempts: int = 0
    max_attempts: int = LIMITS.MAX_HANGUP_ATTEMPTS
    last_audio_out_monotonic: float = 0.0
    silence_timeout: bool = False
    provider_error: bool = False
    media_lost: bool = False
    own_teardown: bool = False


@dataclass
class TaskState:
    master_failsafe: asyncio.Task | None = None
    call_timeout: asyncio.Task | None = None
    hangup_playback: asyncio.Task | None = None
    session_heartbeat: asyncio.Task | None = None
    silence_monitor: asyncio.Task | None = None

    def cancel_all(self) -> None:
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None

        for task in [
            self.master_failsafe,
            self.call_timeout,
            self.hangup_playback,
            self.session_heartbeat,
            self.silence_monitor,
        ]:
            if task and task is not current and not task.done():
                task.cancel()


@dataclass
class TokenUsage:
    input_text: int = 0
    input_audio: int = 0
    cached_input_text: int = 0
    cached_input_audio: int = 0
    output_text: int = 0
    output_audio: int = 0
    input_audio_seconds: float = 0.0
    output_audio_seconds: float = 0.0

    def add_input_audio(self, num_bytes: int, sample_rate: int) -> None:
        self.input_audio_seconds += num_bytes / (sample_rate * 2)

    def add_output_audio(self, num_bytes: int, sample_rate: int) -> None:
        self.output_audio_seconds += num_bytes / (sample_rate * 2)

    def update_from_openai(self, usage: dict, cached_inclusive: bool = True) -> None:
        if not usage:
            return
        input_details = usage.get("input_token_details") or {}
        output_details = usage.get("output_token_details") or {}
        cached_details = input_details.get("cached_tokens_details") or {}

        text = int(input_details.get("text_tokens") or 0)
        audio = int(input_details.get("audio_tokens") or 0)
        cached_text = int(cached_details.get("text_tokens") or 0)
        cached_audio = int(cached_details.get("audio_tokens") or 0)
        if not cached_inclusive:
            text += cached_text
            audio += cached_audio

        self.input_text += text
        self.input_audio += audio
        self.cached_input_text += cached_text
        self.cached_input_audio += cached_audio
        self.output_text += int(output_details.get("text_tokens") or 0)
        self.output_audio += int(output_details.get("audio_tokens") or 0)

    def to_units(self) -> dict[Unit, float]:
        return {
            Unit.INPUT_TEXT_TOKEN: max(0, self.input_text - self.cached_input_text),
            Unit.CACHED_INPUT_TEXT_TOKEN: self.cached_input_text,
            Unit.OUTPUT_TEXT_TOKEN: self.output_text,
            Unit.INPUT_AUDIO_TOKEN: max(0, self.input_audio - self.cached_input_audio),
            Unit.CACHED_INPUT_AUDIO_TOKEN: self.cached_input_audio,
            Unit.OUTPUT_AUDIO_TOKEN: self.output_audio,
            Unit.INPUT_AUDIO_SECOND: round(self.input_audio_seconds, 2),
            Unit.OUTPUT_AUDIO_SECOND: round(self.output_audio_seconds, 2),
        }


def settled_result[T](task: asyncio.Future[T] | None) -> T | None:
    if task is None or not task.done() or task.cancelled() or task.exception() is not None:
        return None
    return task.result()
