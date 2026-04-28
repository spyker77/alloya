import asyncio
import statistics
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from src.ai.models import get_realtime_pricing
from src.handlers.call_helpers.constants import LIMITS
from src.handlers.call_helpers.messages import MessageInput


class HangupMode(StrEnum):
    IMMEDIATE = "immediate"  # hang up immediately (silence timeout, max duration, errors)
    GRACEFUL = "graceful"  # wait for trailing speech (end_call tool)


@dataclass
class TurnLatency:
    """Full pipeline latency for a single conversational turn.

    Measures three segments of the server-side pipeline:
    - vad_ms:      last_media_received → speech_stopped (OpenAI VAD detection overhead)
    - inference_ms: speech_stopped → first audio_delta received (OpenAI LLM + TTS)
    - pipeline_ms:  last_media_received → first audio_delta sent to Twilio (full server pipeline)
    """

    turn_index: int
    last_media_at: float  # monotonic: last Twilio media frame before speech_stopped
    speech_stopped_at: float  # monotonic: OpenAI fires speech_stopped
    first_audio_at: float  # monotonic: first audio_delta received & sent to Twilio
    vad_ms: float  # last_media → speech_stopped
    inference_ms: float  # speech_stopped → first audio_delta
    pipeline_ms: float  # last_media → first audio_delta (full server-side)


@dataclass
class TurnLatencyTracker:
    turns: list[TurnLatency] = field(default_factory=list)
    tool_timings: dict[int, dict] = field(default_factory=dict)  # keyed by turn index
    _pending_speech_stop: float | None = None  # monotonic ts of last speech_stopped
    _pending_last_media: float | None = None  # monotonic ts of last media frame before speech_stopped
    _last_media_monotonic: float | None = None  # continuously updated on every media frame

    def mark_media_received(self, mono_now: float) -> None:
        self._last_media_monotonic = mono_now

    def mark_speech_stopped(self, mono_now: float) -> None:
        self._pending_speech_stop = mono_now
        self._pending_last_media = self._last_media_monotonic  # snapshot the last media frame

    def mark_first_audio_delta(self, mono_now: float) -> TurnLatency | None:
        """Record latency for a conversational turn.

        Two modes: OpenAI (pending_speech_stop set by server VAD) measures VAD +
        inference separately; Gemini (no speech-stop signal) anchors to last media,
        with VAD and inference both set to the pipeline value.
        """
        if self._pending_speech_stop is not None and self._pending_last_media is not None:
            speech_stop: float = self._pending_speech_stop
            last_media: float = self._pending_last_media
            has_speech_stop = True
        elif self._last_media_monotonic is not None:
            speech_stop = mono_now
            last_media = self._last_media_monotonic
            has_speech_stop = False
        else:
            # Need at least one media frame to anchor the measurement.
            return None

        pipeline_ms = (mono_now - last_media) * 1000.0
        vad_ms = (speech_stop - last_media) * 1000.0 if has_speech_stop else 0.0
        inference_ms = (mono_now - speech_stop) * 1000.0 if has_speech_stop else pipeline_ms

        turn = TurnLatency(
            turn_index=len(self.turns),
            last_media_at=last_media,
            speech_stopped_at=speech_stop,
            first_audio_at=mono_now,
            vad_ms=round(vad_ms, 1),
            inference_ms=round(inference_ms, 1),
            pipeline_ms=round(pipeline_ms, 1),
        )
        self.turns.append(turn)
        self._pending_speech_stop = None
        self._pending_last_media = None
        return turn

    def record_tool_timing(self, timing: dict) -> None:
        turn_index = len(self.turns)  # in-flight turn (not yet appended)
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
        # Consistent shape regardless of turn count.
        base: dict = {
            "turn_count": 0,
            "inference": self._empty_stats(),
            "pipeline": self._empty_stats(),
            "vad": self._empty_stats(),
        }
        if self.turns:
            base = {
                "turn_count": len(self.turns),
                "inference": self._stats([t.inference_ms for t in self.turns]),
                "pipeline": self._stats([t.pipeline_ms for t in self.turns]),
                "vad": self._stats([t.vad_ms for t in self.turns]),
            }
        if self.tool_timings:
            base["tool_timings"] = self.tool_timings
        return base


@dataclass
class SpeechState:
    user_speaking: bool = False
    last_speech_start_monotonic: float = 0.0
    last_speech_start_offset_ms: int | None = None
    last_speech_end_monotonic: float = 0.0
    last_transcript_monotonic: float = 0.0
    last_activity_monotonic: float = 0.0


@dataclass
class CallState:
    latest_media_timestamp: int = 0  # most recent telephony media timestamp
    last_assistant_item: str | None = None  # item ID of last assistant response
    mark_queue: deque[str] = field(default_factory=deque)  # marks for tracking audio playback
    response_start_timestamp: int | None = None  # when assistant response started (media ts, for truncation)
    response_start_offset_ms: int | None = None  # recording offset when assistant started speaking
    call_start_time: datetime | None = None
    call_end_time: datetime | None = None
    finalized: bool = False
    messages: list[MessageInput] = field(default_factory=list)  # conversation history
    waiting_for_initial_greeting: bool = False
    speech: SpeechState = field(default_factory=SpeechState)
    turn_latency: TurnLatencyTracker = field(default_factory=TurnLatencyTracker)
    response_in_progress: bool = False  # true when waiting for response.done
    pending_response_event: asyncio.Event = field(default_factory=asyncio.Event)  # signaled when response.done arrives


@dataclass
class HangupState:
    requested: bool = False
    request_time_monotonic: float = 0.0
    attempts: int = 0
    max_attempts: int = LIMITS.MAX_HANGUP_ATTEMPTS
    last_audio_out_monotonic: float = 0.0
    silence_timeout: bool = False  # True if hangup was triggered by silence timeout

    def increment_attempts(self) -> None:
        self.attempts += 1

    def can_retry(self) -> bool:
        return self.attempts < self.max_attempts

    def reset_for_retry(self) -> None:
        self.requested = False


@dataclass
class TaskState:
    master_failsafe: asyncio.Task | None = None
    call_timeout: asyncio.Task | None = None
    greeting_playback: asyncio.Task | None = None
    hangup_playback: asyncio.Task | None = None
    session_heartbeat: asyncio.Task | None = None
    silence_monitor: asyncio.Task | None = None
    whisper_listener: asyncio.Task | None = None

    def cancel_all(self) -> None:
        for task in [
            self.master_failsafe,
            self.call_timeout,
            self.greeting_playback,
            self.hangup_playback,
            self.session_heartbeat,
            self.silence_monitor,
            self.whisper_listener,
        ]:
            if task and not task.done():
                task.cancel()


@dataclass
class TokenUsage:
    input_text: int = 0
    input_audio: int = 0
    cached_input_text: int = 0
    cached_input_audio: int = 0
    output_text: int = 0
    output_audio: int = 0

    def update_from_openai(self, usage: dict) -> None:
        if not usage:
            return
        input_details = usage.get("input_token_details", {})
        output_details = usage.get("output_token_details", {})
        cached_details = input_details.get("cached_tokens_details", {})

        self.input_text += int(input_details.get("text_tokens", 0))
        self.input_audio += int(input_details.get("audio_tokens", 0))
        self.cached_input_text += int(cached_details.get("text_tokens", 0))
        self.cached_input_audio += int(cached_details.get("audio_tokens", 0))
        self.output_text += int(output_details.get("text_tokens", 0))
        self.output_audio += int(output_details.get("audio_tokens", 0))

    def update_from_gemini(self, usage: dict) -> None:
        # Gemini sends usageMetadata per audio chunk, not per turn, and does not
        # report cached tokens separately.
        if not usage:
            return
        for detail in usage.get("responseTokensDetails", []):
            count = int(detail.get("tokenCount", 0))
            if detail.get("modality") == "AUDIO":
                self.output_audio += count
            else:
                self.output_text += count
        for detail in usage.get("promptTokensDetails", []):
            count = int(detail.get("tokenCount", 0))
            if detail.get("modality") == "AUDIO":
                self.input_audio += count
            else:
                self.input_text += count

    def calculate_cost(self, model_name: str) -> tuple[float, float, float]:
        """Returns (text_cost_usd, audio_cost_usd, total_cost_usd).

        OpenAI reports input_token_details.text_tokens as the TOTAL input text
        tokens (including cached); cached_tokens_details.text_tokens is the
        cached subset. Non-cached tokens are charged at the full rate; cached
        at the discounted rate.
        """
        pricing = get_realtime_pricing(model_name)
        non_cached_text = self.input_text - self.cached_input_text
        non_cached_audio = self.input_audio - self.cached_input_audio

        price_text_usd = (
            (non_cached_text * pricing.INPUT_TEXT_PER_M)
            + (self.cached_input_text * pricing.CACHED_INPUT_TEXT_PER_M)
            + (self.output_text * pricing.OUTPUT_TEXT_PER_M)
        ) / 1_000_000.0

        price_audio_usd = (
            (non_cached_audio * pricing.INPUT_AUDIO_PER_M)
            + (self.cached_input_audio * pricing.CACHED_INPUT_AUDIO_PER_M)
            + (self.output_audio * pricing.OUTPUT_AUDIO_PER_M)
        ) / 1_000_000.0

        return price_text_usd, price_audio_usd, price_text_usd + price_audio_usd

    def to_dict(self) -> dict:
        return {
            "input_text": self.input_text,
            "input_audio": self.input_audio,
            "cached_input_text": self.cached_input_text,
            "cached_input_audio": self.cached_input_audio,
            "output_text": self.output_text,
            "output_audio": self.output_audio,
        }
