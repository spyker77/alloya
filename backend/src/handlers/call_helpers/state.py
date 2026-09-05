import asyncio
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from src.ai.models import Unit
from src.config import CONFIG
from src.handlers.call_helpers.constants import CALL_VAD_SILENCE_MS, LIMITS
from src.handlers.call_helpers.messages import MessageInput


@dataclass
class TurnLatency:
    turn_index: int
    speech_stopped_at: float
    first_audio_at: float
    inference_ms: float
    felt_ms: float


@dataclass
class TurnLatencyTracker:
    turns: list[TurnLatency] = field(default_factory=list)
    tool_timings: dict[int, dict] = field(default_factory=dict)
    vad_window_ms: float = float(CALL_VAD_SILENCE_MS)
    _pending_speech_stop: float | None = None

    def mark_speech_stopped(self, mono_now: float) -> None:
        self._pending_speech_stop = mono_now

    def mark_first_audio_delta(self, mono_now: float) -> TurnLatency | None:
        if self._pending_speech_stop is None:
            return None
        speech_stop = self._pending_speech_stop
        self._pending_speech_stop = None

        inference_ms = (mono_now - speech_stop) * 1000.0
        turn = TurnLatency(
            turn_index=len(self.turns),
            speech_stopped_at=speech_stop,
            first_audio_at=mono_now,
            inference_ms=round(inference_ms, 1),
            felt_ms=round(inference_ms + self.vad_window_ms, 1),
        )
        self.turns.append(turn)
        return turn

    def record_tool_timing(self, timing: dict) -> None:
        turn_index = len(self.turns)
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
        base: dict = {"turn_count": 0, "inference": self._empty_stats()}
        if self.turns:
            base = {
                "turn_count": len(self.turns),
                "inference": self._stats([t.inference_ms for t in self.turns]),
                "felt": self._stats([t.felt_ms for t in self.turns]),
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
    waiting_for_initial_greeting: bool = False
    finalized: bool = False
    last_response_heard: bool = False
    monitoring: bool = False
    turn_latency: TurnLatencyTracker = field(default_factory=TurnLatencyTracker)
    caller_turn_reasons: Counter[str] = field(default_factory=Counter)
    caller_turn_rungs: Counter[str] = field(default_factory=Counter)
    caller_eou_score_rungs: Counter[str] = field(default_factory=Counter)
    caller_resumed_after_commit: Counter[str] = field(default_factory=Counter)
    backchannels: int = 0

    def turn_summary(self) -> dict[str, object]:
        return {
            "turn_latency": self.turn_latency.to_summary(),
            "caller_turns": dict(self.caller_turn_reasons),
            "caller_turn_rungs": dict(self.caller_turn_rungs),
            "caller_eou_scores": dict(self.caller_eou_score_rungs),
            "caller_resumed_after_commit": dict(self.caller_resumed_after_commit),
            "backchannels": self.backchannels,
            "eou_rung_thresholds": list(CONFIG.EOU_RUNG_THRESHOLDS),
        }


@dataclass(slots=True)
class CallState(ConversationState):
    latest_media_timestamp: int = 0
    marks_pending: int = 0
    response_start_timestamp: int | None = None
    response_start_offset_ms: int | None = None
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
