import asyncio
import contextlib
import logging
import re
import time
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Any
from zoneinfo import ZoneInfo

import orjson

from src.ai.agents.callback_extract_agent import CallbackDeps, ExtractedCallback, callback_extract_agent
from src.ai.agents.control_agent import ControlAction, SideActionEnum
from src.ai.agents.tool_intent_agent import ToolIntentDeps, read_tools_json, tool_intent_agent
from src.ai.control import ControlOutcome, decide_action
from src.ai.eou.detector import eou_available
from src.ai.models import (
    DEFAULT_AGENT_MODEL,
    REALTIME_TO_CHAT_MODEL,
    SYNTHESIS_MODEL,
    Unit,
    synthesis_requests,
)
from src.ai.prompt_assembler import (
    HANDOFF_ANNOUNCE_PATTERN,
    KB_CLARIFICATION_PATTERN,
    KB_FACT_DENIAL_PATTERN,
    RU_MONTHS,
    RU_WEEKDAYS_ACC,
    build_opening_directive,
    kb_synth_instructions,
)
from src.ai.tool_call_parsing import contains_spoken_json_object, contains_tool_result_tag, has_speakable_content
from src.config import CONFIG
from src.enums.assistant import EndpointReasonEnum, VadEngineEnum
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import CallDirectionEnum, SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers.caller_turn_engine import (
    CallerIntent,
    CallerResumedAfterCommit,
    CallerTurnEngine,
    CallerTurnState,
    CommitCallerTurn,
    ConfirmCallerTurn,
    ForwardCallerAudio,
    MarkSpeechStopped,
    NotifyCallerSpeaking,
    PlayBackchannel,
    ProvisionalTurnLapsed,
    ReplyKindEnum,
    RequestReply,
    ScoreEndpoint,
    StopSelfSpeech,
)
from src.handlers.call_helpers.caller_vad import VadEvent
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.compensation import CompensationEnum, record_compensation
from src.handlers.call_helpers.constants import (
    CONTROL_OUTAGE_THRESHOLD,
    LIMITS,
    MANUAL_PROVISIONAL_WAIT_MS,
    MAX_LENGTH_WARNING_LEAD,
    ORPHAN_TRANSCRIPT_WINDOW_MS,
    TIMEOUTS,
    manual_turns_enabled,
)
from src.handlers.call_helpers.cues import BACKCHANNEL_TEXT, DEAD_AIR_CUE_TEXT, backchannel_cue, dead_air_cue
from src.handlers.call_helpers.endpointer import score_caller_window
from src.handlers.call_helpers.lines import (
    CALLBACK_CANCEL_FAILED_LINE,
    CALLBACK_CONFIRM_DICTATED_PREFIX,
    CALLBACK_CONFIRM_PREFIX,
    CALLBACK_FILLER_LINE,
    CALLBACK_INELIGIBLE_LINE,
    CALLBACK_MOVED_DICTATED_PREFIX,
    CALLBACK_MOVED_PREFIX,
    CALLBACK_SOON_WORDING,
    CALLBACK_UNAVAILABLE_LINE,
    DTMF_SENT_NOTE,
    ESCALATE_LINE,
    ESCALATE_UNAVAILABLE_LINE,
    HOLD_REASSURE_LINE,
    IDLE_REENGAGE_LINE,
    PROVIDER_STALLED_LINE,
    RECONNECT_BRIDGE_LINE,
    RESTATE_AFTER_CUT_PREFIX,
    ROUTE_UNAVAILABLE_LINE,
    TOOL_FILLER_LINES,
    SpokenLineEnum,
    spoken_line,
)
from src.handlers.call_helpers.messages import (
    MessageInput,
    asked_to_hold,
    asked_to_repeat,
    caller_transcript_delta,
    caller_turn_placement,
    duplicates_last_caller,
    echoes_our_words,
    is_meaningful_transcript,
    is_self_echo,
    repeats_our_last_line,
    revises_transcript,
    worth_searching,
)
from src.handlers.call_helpers.metrics import record_caller_resumed, record_caller_turn, record_endpoint_score
from src.handlers.call_helpers.provider import (
    connect_realtime_ws,
    is_recoverable_provider_error,
    is_transient_server_error,
    recoverable_error_should_reprompt,
    trigger_response,
)
from src.handlers.call_helpers.readback import readback_whisper
from src.handlers.call_helpers.realtime_provider import RealtimeProvider
from src.handlers.call_helpers.response_output import (
    TurnVerdictEnum,
    dead_turn_recovery_command,
    fabricated_result_recovery_command,
    fragment_continuation_command,
    kb_dead_turn_recovery_command,
    kb_grounded_recovery_command,
    midstream_continue_command,
    process_response_output,
    rephrase_command,
    tool_grounded_recovery_command,
)
from src.handlers.call_helpers.state import ConversationState
from src.handlers.call_helpers.tool_runner import ToolCallRunner
from src.handlers.call_helpers.turn_engine import (
    PATIENCE_HOLD_MS,
    PATIENCE_RELEASE_SLACK_SECONDS,
    PCM16_BYTES_PER_SAMPLE,
    CommitText,
    Intent,
    TurnEngine,
)
from src.infrastructure.db import db_context
from src.infrastructure.speechkit import (
    TTS_ANSWER_TIMEOUT_SECONDS,
    TTS_INJECTED_TIMEOUT_SECONDS,
    synthesize_injected_line,
)
from src.schemas.call import AssistantConfig, TeammateRef, covered_zone
from src.services.billing import can_workspace_make_calls
from src.services.call import CallService
from src.services.cost_tracking import CostService
from src.services.do_not_call import OPT_OUT_REASON_CALLER_REQUEST, record_opt_out
from src.services.knowledge_backends import KbAnswer, get_knowledge_backend
from src.utils.phone import extracted_callback_number
from src.utils.time_utils import current_business_time, parse_local_future_iso

logger = logging.getLogger(__name__)

DTMF_DIGITS_PATTERN = re.compile(r"^[0-9*#]{1,16}$")
CALLBACK_SOON_LEAD_MINUTES = 15
CALLBACK_CANCELLED_WHISPER = (
    "перезвон отменён по просьбе собеседника — забудь про ранее назначенное время и больше не подтверждай его."
)
CALLBACK_DONE_WHISPER = (
    "обратный звонок уже оформлен ({when}), собеседнику это подтверждено вслух. НЕ спрашивай время и номер "
    "повторно и не обещай оформить ещё раз — просто продолжай разговор или попрощайся."
)


def callback_scheduled_line(when: datetime, now: datetime, dictated_number: bool, rescheduling: bool) -> str:
    if rescheduling:
        prefix = CALLBACK_MOVED_DICTATED_PREFIX if dictated_number else CALLBACK_MOVED_PREFIX
    else:
        prefix = CALLBACK_CONFIRM_DICTATED_PREFIX if dictated_number else CALLBACK_CONFIRM_PREFIX
    if timedelta(0) <= when - now <= timedelta(minutes=CALLBACK_SOON_LEAD_MINUTES):
        return f"{prefix}{CALLBACK_SOON_WORDING}"
    days_ahead = (when.date() - now.date()).days
    if days_ahead == 0:
        day = "сегодня"
    elif days_ahead == 1:
        day = "завтра"
    elif days_ahead < 7:
        day = f"в {RU_WEEKDAYS_ACC[when.weekday()]}, {when.day} {RU_MONTHS[when.month - 1]},"
    else:
        day = f"{when.day} {RU_MONTHS[when.month - 1]}"
    return f"{prefix}{day} в {when.hour}:{when:%M}."


CALLBACK_EXTRACT_DEADLINE = 6.0
KB_SEARCH_DEADLINE = 4.0
TOOL_SELECTION_DEADLINE = 6.0
CONTEXT_PREFIX = "[КОНТЕКСТ — не от собеседника]:"
WHISPER_PREFIX = "[УКАЗАНИЕ СУПЕРВАЙЗЕРА — не от собеседника, учти это в следующем ответе]:"
LOOKUP_BRIDGE_PATTERN = re.compile(
    r"^(?:(?:одну\s+)?секунд(?:у|очку)?|минут(?:у|ку)?)"
    r"(?:,\s*(?:пожалуйста|(?:сейчас\s+)?(?:уточн|провер|посмотр)\w*))?[.!?…]?$"
    r"|^сейчас\s+(?:уточн|провер|посмотр)\w*(?:,\s*секундочку)?[.!?…]?$",
    re.IGNORECASE,
)
SENTENCE_END_PATTERN = re.compile(r"^.*[.!?…]", re.DOTALL)
NO_REGREET_WHISPER = (
    "Приветствие уже прозвучало. Больше НЕ здоровайся и не представляйся в этом звонке — даже если собеседник "
    "скажет «привет» или «здравствуйте», отвечай сразу по делу, без «Здравствуйте!» в начале реплики."
)
OUTBOUND_REINTRO_WHISPER = (
    "Приветствие прозвучало, но звонок исходящий, и собеседник мог его не расслышать. Если он даёт понять, что "
    "не понял, кто звонит («алло?», «кто это?», «не расслышал»), — одной фразой снова скажи, кто ты, откуда и "
    "зачем звонишь, и удобно ли говорить, без повторного «Здравствуйте!» и без «чем могу помочь». В остальных "
    "случаях больше не здоровайся и не представляйся."
)
TTS_SHORT_LINE_MAX_CHARS = 200
SELF_ECHO_TAIL_SECONDS = TIMEOUTS.IDLE_ECHO_TAIL + MANUAL_PROVISIONAL_WAIT_MS / 1000
RECONNECT_SUMMARY_PREAMBLE = (
    "Связь с моделью на секунду прервалась и восстановлена. НЕ здоровайся заново, не представляйся и не упоминай "
    "сбой — просто продолжи разговор и ответь на ПОСЛЕДНЮЮ реплику собеседника. Краткая история разговора до сбоя:"
)


class ControlPlaneMixin(ABC):
    assistant_config: AssistantConfig
    provider_ws: Any
    state: ConversationState
    realtime: RealtimeProvider
    system_message: str
    turn: TurnEngine
    clock: ConversationClock
    tool_runner: ToolCallRunner
    transfer_count: int = 0
    _cp_label: str
    _cp_cost_call_id: Any
    _cp_audio_rate: int
    _cp_bytes_per_ms: float
    _cp_chunk_seconds: float
    _cp_playback_lead_seconds: float
    _control_task: asyncio.Task[Any] | None = None
    _patience_task: asyncio.Task[Any] | None = None
    _cp_filler_uses: int = 0
    _cp_tail_task: asyncio.Task[Any] | None = None
    _cp_tail_lock: asyncio.Lock | None = None
    _last_control_caller_msg: str | None = None
    _routed_this_utterance: bool = False
    _idle_reengaged: bool = False
    caller_turn: CallerTurnEngine | None = None
    _caller_side_tasks: set[asyncio.Task] | None = None
    _caller_turn_lock: asyncio.Lock | None = None
    _cp_session_ws: Any = None
    _cp_turn_detection_armed: bool = False
    _cp_armed_turn_detection: dict | None = None
    _cp_provider_vad_forced: bool = False
    _cp_self_speech: str | None = None
    _cp_echo_reference: tuple[str, float] | None = None
    _cp_reply_text: str = ""
    _cp_rephrased_turn: int = -1
    _cp_reply_reference: tuple[str, float] | None = None
    _cp_orphan_until: float = 0.0
    _cp_hold_until: float = 0.0
    _cp_hold_granted: bool = False
    _cp_aside_playing: bool = False
    _cp_playout_was_aside: bool = False
    _cp_speech_in_flight: int = 0
    _cp_cues_warmed: bool = False
    _cp_self_speech_aborted: bool = False
    _cp_greeting_vad_armed: bool = False
    _cp_caller_turns: int = 0
    _cp_answered_turn: int = -1
    _cp_off_band_turn: int = -1
    _cp_kb_prefetch_turn: int = -1
    _cp_kb_speculation_turn: int = -1
    _cp_callback_attempt_turn: int = -1
    _cp_playback_lock: asyncio.Lock | None = None
    _cp_playback_generation: int = 0
    _completed_side_actions: Mapping[SideActionEnum, str] = MappingProxyType({})
    _cp_callback_lock: asyncio.Lock | None = None
    _pending_post_swap_reply: bool = False
    _post_swap_fallback_task: asyncio.Task[Any] | None = None
    _cp_settled_tool_generation: int = 0
    _cp_resumed_after_cap: bool = False
    _cp_cap_cut_pending: bool = False
    _cp_cap_fragment: str = ""
    _cp_control_failures: int = 0
    _empty_text_streak: int = 0
    _reconnect_count: int = 0
    _reconnect_requested: bool = False
    _cp_owed_since: float = 0.0
    _cp_session_acked: asyncio.Event | None = None
    _cp_remedy_attempted: bool = False
    _cp_tool_prefetch: asyncio.Task[Any] | None = None
    _cp_continuation_expected: bool = False
    _cp_truncation_remedied: bool = False
    _cp_truncation_redelivered: bool = False
    _cp_truncated_answer: str = ""
    _cp_denial_checked: bool = False
    _cp_denial_task: asyncio.Task | None = None
    _cp_correction_pending: bool = False
    _cp_response_turn: int = 0
    _cp_compensations: Counter | None = None
    _cp_kb_prefetch: asyncio.Task | None = None
    _cp_kb_prefetch_query: str = ""
    _cp_kb_speculation: asyncio.Task | None = None
    _cp_kb_recovery_key: tuple[int, int] | None = None
    _cp_kb_answer_key: tuple[int, int] | None = None
    _cp_kb_answer_task: asyncio.Task[bool] | None = None
    _cp_supports_dtmf: bool = False

    def _cp_compensate(self, kind: CompensationEnum, why: str) -> None:
        if self._cp_compensations is None:
            self._cp_compensations = Counter()
        self._cp_compensations[kind.value] += 1
        record_compensation(self._cp_label, kind, why)

    def _cp_drain_compensations(self) -> dict[str, int]:
        counted = dict(self._cp_compensations or Counter())
        self._cp_compensations = None
        return counted

    def _cp_mark_turn_answered(self, turn_index: int) -> None:
        self._cp_answered_turn = turn_index
        if turn_index == self._cp_caller_turns:
            self._cp_owed_since = 0.0

    def _cp_observe_commit(self, text: str) -> None:
        if contains_tool_result_tag(text) or contains_spoken_json_object(text):
            self._cp_compensate(CompensationEnum.INVARIANT_MACHINERY_COMMITTED, f"tail={text[-60:]!r}")

    @property
    def _cp_caller_speaking(self) -> bool:
        if self.turn.caller_speaking:
            return True
        return (
            self._cp_owns_caller_turns
            and self.caller_turn.state in (CallerTurnState.SPEAKING, CallerTurnState.ENDPOINTING)
            and not self.caller_turn.listening_through_own_speech
        )

    @property
    def _cp_caller_voice_active(self) -> bool:
        if self.turn.caller_speaking:
            return True
        return self._cp_owns_caller_turns and self.caller_turn.voice_active

    @abstractmethod
    def _cp_tool_generation(self) -> int: ...

    @abstractmethod
    async def _cp_prewarm_tools(self, target_config: AssistantConfig) -> None: ...

    @abstractmethod
    def _cp_read_tool_defs(self) -> list[dict]: ...

    @abstractmethod
    async def _cp_dispatch_off_band_tool(self, tool_name: str, arguments: dict) -> Any: ...

    @property
    def _cp_swap_settling(self) -> bool:
        return self._cp_tool_generation() != self._cp_settled_tool_generation

    def _cp_session_ack_gate(self) -> asyncio.Event:
        if self._cp_session_acked is None:
            self._cp_session_acked = asyncio.Event()
        return self._cp_session_acked

    async def _cp_on_session_updated(self) -> None:
        self._cp_session_ack_gate().set()
        await self._cp_fire_pending_post_swap_reply()

    async def _cp_await_session_ack(self) -> None:
        try:
            await asyncio.wait_for(self._cp_session_ack_gate().wait(), TIMEOUTS.SESSION_UPDATED_ACK)
        except TimeoutError:
            self._cp_compensate(CompensationEnum.SESSION_ACK_FALLBACK, f"no_ack_in={TIMEOUTS.SESSION_UPDATED_ACK}s")

    def _cp_mark_activity(self) -> None:
        self.clock.mark_activity()

    def _cp_elapsed_silence(self) -> float:
        return self.clock.elapsed_silence()

    def _cp_hold_through_playback(self) -> None:
        deadline = self.turn.playback_end_monotonic(self._cp_bytes_per_ms)
        self.clock.hold_audible_until(deadline)
        self.turn.hold_playback_until(deadline)

    @abstractmethod
    async def _cp_swap(
        self,
        target_config: AssistantConfig,
        reason: str | None = None,
        confidence: float | None = None,
    ) -> None: ...

    @abstractmethod
    async def _cp_supersede_playback(self) -> None: ...

    @abstractmethod
    async def _cp_apply_end(self) -> None: ...

    @property
    @abstractmethod
    def _cp_call_over(self) -> bool: ...

    @abstractmethod
    async def _cp_end_for_silence(self, silence_timeout: int) -> None: ...

    @abstractmethod
    async def _cp_push_session_update(
        self,
        ws: Any,
        turn_detection: dict | None,
        system_message: str,
        arm_turn_detection: bool,
    ) -> None: ...

    async def _cp_push_session(self, ws: Any, turn_detection: dict | None, system_message: str) -> None:
        arm = (
            ws is not self._cp_session_ws
            or not self._cp_turn_detection_armed
            or turn_detection != self._cp_armed_turn_detection
        )
        self._cp_session_ws = ws
        if arm:
            self._cp_turn_detection_armed = True
            self._cp_armed_turn_detection = turn_detection
        else:
            logger.info(f"{self._cp_label} - session update without turn_detection: this value is already armed")
        await self._cp_push_session_update(ws, turn_detection, system_message, arm)

    @property
    @abstractmethod
    def _cp_tools(self) -> Any: ...

    @abstractmethod
    def _cp_spawn_tool_call(self, call: dict, generation: int) -> Any: ...

    @abstractmethod
    async def _cp_commit_assistant_turn(self, text: str, citations: list | None) -> None: ...

    @abstractmethod
    async def _cp_commit_injected_line(self, text: str) -> None: ...

    @abstractmethod
    async def _cp_commit_caller_turn(self, text: str, placement: TurnPlacementEnum) -> None: ...

    @abstractmethod
    async def _cp_discard_queued_playback(self) -> None: ...

    def _cp_note_cap_fragment(self, transcript: str) -> None:
        if self._cp_cap_cut_pending:
            self._cp_cap_cut_pending = False
            self._cp_cap_fragment = transcript

    def _cp_rejoin_a_cut_fragment(self, messages: list, transcript: str) -> str:
        fragment = self._cp_cap_fragment
        if not self._cp_resumed_after_cap or not fragment:
            return transcript
        if not messages or messages[-1].speaker is not SpeakerEnum.CALLER or messages[-1].content != fragment:
            return transcript
        self._cp_resumed_after_cap = False
        joined = transcript if transcript.startswith(fragment) else f"{fragment} {transcript}"
        self._cp_cap_fragment = joined
        logger.info(f"{self._cp_label} - rejoining the cap-cut fragment {fragment!r} with {transcript!r}")
        return joined

    async def _cp_ingest_caller_transcript(self, transcript: str) -> None:
        if not transcript:
            await self._cp_void_provisional_turn()
            return
        if self._cp_is_self_echo(transcript):
            await self._cp_void_provisional_turn()
            return
        messages = self.state.messages
        transcript = caller_transcript_delta(messages, transcript)
        if not is_meaningful_transcript(transcript):
            logger.info(f"{self._cp_label} - skipped junk transcript {transcript!r}")
            await self._cp_void_provisional_turn()
            return
        if messages and duplicates_last_caller(messages[-1], transcript):
            await self._cp_void_provisional_turn()
            return
        spoke_over_injected_line = self._idle_nudge_in_flight
        transcript = self._cp_rejoin_a_cut_fragment(messages, transcript)
        self._cp_note_cap_fragment(transcript)
        placement = caller_turn_placement(messages[-1] if messages else None, transcript)
        self._cp_on_caller_turn()
        if spoke_over_injected_line:
            await self._cp_discard_queued_playback()
        await self._cp_commit_caller_turn(transcript, placement)
        await self._cp_confirm_provisional_turn()
        await self._cp_answer_an_orphan_turn()
        self._cp_grant_hold(transcript)
        self._launch_control_decision(list(self.state.messages))
        self._cp_launch_kb_prefetch(transcript)
        self._cp_launch_kb_speculation(transcript)
        self._cp_launch_tool_prefetch()
        if self.turn.on_caller_transcript(transcript):
            self._launch_patience_release()

    @abstractmethod
    async def _cp_record_response_usage(self, response: dict) -> None: ...

    @abstractmethod
    async def _deliver_released_audio(self, released: list[Intent]) -> None: ...

    def _cp_next_filler_line(self) -> str:
        line = TOOL_FILLER_LINES[self._cp_filler_uses % len(TOOL_FILLER_LINES)]
        self._cp_filler_uses += 1
        return line

    async def _cp_bridge_the_wait(self, still_waiting: Callable[[], bool]) -> bool:
        if not CONFIG.DEAD_AIR_CUE:
            return await self._cp_play_reengagement(self._cp_next_filler_line())
        heard_cue = await self._cp_play_dead_air_cue()
        if not heard_cue:
            return False
        await self.clock.wait(TIMEOUTS.DEAD_AIR_BUDGET)
        if not still_waiting() or self._cp_caller_speaking:
            return True
        return await self._cp_play_reengagement(self._cp_next_filler_line())

    async def _cp_play_backchannel(self) -> None:
        if self._cp_self_speech is not None or self._cp_speech_in_flight or self.state.finalized:
            return
        key = (self.assistant_config.voice, self.assistant_config.amplua, self._cp_audio_rate)
        cue = await backchannel_cue(key, self._cp_audio_rate, self._cp_synthesize_reengagement)
        if cue is None:
            return
        self.state.backchannels += 1
        logger.info(f"{self._cp_label} - backchannel {BACKCHANNEL_TEXT!r} over the caller's turn")
        await self._cp_play_aside(cue, self._cp_audio_rate, BACKCHANNEL_TEXT)

    def _cp_warm_cues(self) -> None:
        if self._cp_cues_warmed or not (CONFIG.BACKCHANNELS or CONFIG.DEAD_AIR_CUE):
            return
        self._cp_cues_warmed = True
        task = asyncio.create_task(self._cp_synthesize_cues())
        self._caller_side_tasks.add(task)
        task.add_done_callback(self._caller_side_tasks.discard)

    async def _cp_synthesize_cues(self) -> None:
        key = (self.assistant_config.voice, self.assistant_config.amplua, self._cp_audio_rate)
        if CONFIG.BACKCHANNELS:
            await backchannel_cue(key, self._cp_audio_rate, self._cp_synthesize_line)
        if CONFIG.DEAD_AIR_CUE:
            await dead_air_cue(key, self._cp_audio_rate, self._cp_synthesize_line)

    async def _cp_play_aside(self, pcm: bytes, rate: int, text: str) -> None:
        self._cp_aside_playing = True
        try:
            await self._cp_play_aside_paced(pcm, rate, text)
        finally:
            self._cp_aside_playing = False

    async def _cp_play_aside_paced(self, pcm: bytes, rate: int, text: str) -> None:
        chunk = int(rate * PCM16_BYTES_PER_SAMPLE * self._cp_chunk_seconds)
        started = self.clock.now()
        sent_seconds = 0.0
        for start in range(0, len(pcm), chunk):
            if self.state.finalized or self._cp_ending:
                return
            piece = pcm[start : start + chunk]
            await self._cp_send_audio_chunk(piece, rate)
            sent_seconds += len(piece) / (rate * PCM16_BYTES_PER_SAMPLE)
            delay = started + sent_seconds - self._cp_playback_lead_seconds - self.clock.now()
            if delay > 0:
                await self.clock.wait(delay)
        self._cp_echo_reference = (text, self.clock.now() + SELF_ECHO_TAIL_SECONDS)

    async def _cp_play_dead_air_cue(self) -> bool:
        key = (self.assistant_config.voice, self.assistant_config.amplua, self._cp_audio_rate)
        cue = await dead_air_cue(key, self._cp_audio_rate, self._cp_synthesize_reengagement)
        if cue is None:
            return False
        self._cp_compensate(CompensationEnum.DEAD_AIR_CUE, "bridge")
        return await self._cp_play_pcm(cue, self._cp_audio_rate, DEAD_AIR_CUE_TEXT)

    def _launch_patience_release(self) -> None:
        if self._patience_task is not None and not self._patience_task.done():
            self._patience_task.cancel()
        self._patience_task = asyncio.create_task(self._patience_release())

    async def _patience_release(self) -> None:
        await asyncio.sleep(PATIENCE_HOLD_MS / 1000 + PATIENCE_RELEASE_SLACK_SECONDS)
        await self._cp_release_patience_now()

    async def _cp_release_patience_now(self) -> None:
        released = self.turn.release_due()
        if released and not self._cp_call_over:
            self._cp_mark_turn_answered(self._cp_caller_turns)
            await self._deliver_released_audio(released)
            for intent in released:
                if isinstance(intent, CommitText):
                    self._cp_observe_commit(intent.text)
                    self._cp_reply_text = intent.text
                    await self._cp_commit_assistant_turn(intent.text, intent.citations)

    async def _cp_arm_greeting_vad(self) -> None:
        if self._cp_greeting_vad_armed or not self.state.waiting_for_initial_greeting:
            return
        self._cp_greeting_vad_armed = True
        if self.provider_ws and not self.state.finalized:
            await self._cp_enable_caller_vad()

    async def _cp_finish_response(self, response: dict) -> None:
        is_greeting = self.state.waiting_for_initial_greeting
        produced = False
        kb_query: str | None = None
        verdict = TurnVerdictEnum.COMPLETE
        unverified_denial: str | None = None
        spoken_denial = ""
        response_text = ""
        try:
            output_items = response.get("response", {}).get("output", [])
            generation = self._cp_tool_generation()
            out = await process_response_output(
                output_items,
                self._cp_tools,
                lambda call: self._cp_spawn_tool_call(call, generation),
                response.get("response", {}).get("status"),
                log_id=self._cp_label,
            )
            kb_query = self._cp_kb_recovery_query(out.narrated_search)
            response_text = out.text
            heard = self.turn.audio_reaches_caller()
            if out.narrated_search:
                self._cp_compensate(CompensationEnum.KB_NATIVE_SEARCH_SKIPPED, "narrated_not_executed")
            verdict = out.verdict(heard, self.turn.was_interrupted())
            if verdict is TurnVerdictEnum.TRUNCATED:
                signal = "status" if out.status_incomplete else "text_shape"
                logger.info(f"{self._cp_label} - truncated response detected by {signal}")
            if out.answered_the_caller(self.turn.audio_forwarded):
                self._cp_mark_turn_answered(self._cp_response_turn)
            produced = out.produced_real_turn(heard)
            committable = out.committable_text(heard, self.turn.was_interrupted(), verdict is TurnVerdictEnum.TRUNCATED)
            self._cp_settle_correction(out, heard, committable)
            unverified_denial = self._cp_denial_to_verify(out, committable)
            spoken_denial = committable if unverified_denial else ""
            if self.turn.denial_suppressed:
                unverified_denial = None
                committable = ""
                if await self._cp_replace_suppressed_denial(out.text):
                    produced = True
                    self._cp_mark_turn_answered(self._cp_response_turn)
            elif self.turn.repeat_suppressed:
                unverified_denial = None
                committable = ""
                produced = True
                self._cp_continuation_expected = True
                await self._cp_send_provider(rephrase_command())
            if committable and not self.turn.hold_commit(committable, out.citations or None):
                self._cp_observe_commit(committable)
                self._cp_reply_text = committable
                await self._cp_commit_assistant_turn(committable, out.citations or None)
            await self._cp_record_response_usage(response)
        except Exception:
            logger.exception(f"{self._cp_label} - error handling response.done")
        finally:
            self.state.last_response_heard = self.turn.audio_reaches_caller()
            self.turn.on_response_done()
            await self._cp_caller_turns_reply_finished()
            if self.state.waiting_for_initial_greeting:
                await self._cp_arm_greeting_vad()
                self.state.waiting_for_initial_greeting = False
                await self._cp_inject_context(
                    self.provider_ws,
                    f"{WHISPER_PREFIX} {self._cp_greeting_follow_up_whisper()}",
                )
        self._cp_spawn_control_tail(is_greeting, produced, kb_query, verdict, response_text)
        if unverified_denial is not None:
            self._cp_denial_checked = True
            self._cp_spawn_denial_check(unverified_denial, spoken_denial)

    @abstractmethod
    def _cp_opening_line(self) -> str | None: ...

    @property
    def _cp_effective_vad_engine(self) -> VadEngineEnum:
        if not manual_turns_enabled():
            return CONFIG.VAD_ENGINE
        if self._cp_provider_vad_forced or not self.SUPPORTS_MANUAL_TURNS or not eou_available():
            return VadEngineEnum.SERVER_VAD
        return VadEngineEnum.MANUAL

    @property
    def _cp_owns_caller_turns(self) -> bool:
        return self._cp_effective_vad_engine is VadEngineEnum.MANUAL

    def _cp_spoken_line(self, kind: SpokenLineEnum) -> str:
        return spoken_line(kind, self._cp_call_direction, self.assistant_config.voice)

    def _cp_greeting_follow_up_whisper(self) -> str:
        if self._cp_call_direction is CallDirectionEnum.OUTGOING:
            return OUTBOUND_REINTRO_WHISPER
        return NO_REGREET_WHISPER

    def _cp_grant_hold(self, transcript: str) -> None:
        if self._cp_hold_granted or not asked_to_hold(transcript):
            return
        self._cp_hold_granted = True
        self._cp_hold_until = self.clock.now() + LIMITS.HOLD_SILENCE_TIMEOUT
        self._cp_compensate(CompensationEnum.HOLD_GRANTED, f"text={transcript[:40]!r}")

    @property
    def _cp_holding(self) -> bool:
        return self.clock.now() < self._cp_hold_until

    async def _cp_answer_an_orphan_turn(self) -> None:
        if not self._cp_owns_caller_turns or self.caller_turn.state is not CallerTurnState.LISTENING:
            return
        if self.clock.now() > self._cp_orphan_until:
            return
        self._cp_orphan_until = 0.0
        self.caller_turn.reply_started()
        await self._cp_run_caller_intents([RequestReply(ReplyKindEnum.TURN, False)])

    async def _cp_confirm_provisional_turn(self) -> None:
        if self._cp_owns_caller_turns:
            async with self._caller_turn_lock:
                await self._cp_run_caller_intents(self.caller_turn.confirm_provisional_turn())

    async def _cp_void_provisional_turn(self) -> None:
        if self._cp_owns_caller_turns:
            async with self._caller_turn_lock:
                if self.caller_turn.provisional_pending:
                    logger.info(f"{self._cp_label} - provisional caller turn was our own echo; dropped")
                    await self._cp_run_caller_intents(self.caller_turn.void_provisional_turn())

    def _cp_init_caller_turns(self) -> None:
        self.caller_turn = CallerTurnEngine(clock=self.clock.now, echo_free_input=self._cp_leg_echo_free_input)
        if self._caller_side_tasks is None:
            self._caller_side_tasks = set()
        if self._caller_turn_lock is None:
            self._caller_turn_lock = asyncio.Lock()

    def _cp_cancel_caller_turn_tasks(self) -> None:
        for task in self._caller_side_tasks or ():
            if not task.done():
                task.cancel()

    async def _cp_caller_turns_reply_started(self) -> None:
        if not self._cp_owns_caller_turns:
            return
        async with self._caller_turn_lock:
            if self.caller_turn.state is CallerTurnState.AWAITING_REPLY:
                logger.info(f"{self._cp_label} - reply started for caller turn {self._cp_caller_turns}")
            self.caller_turn.reply_started()

    async def _cp_caller_vad_event(self, event: VadEvent) -> None:
        if not self._cp_owns_caller_turns:
            return
        engine = self.caller_turn
        handler = {
            VadEvent.SPEECH_STARTED: engine.voice_started,
            VadEvent.SILENCE_STARTED: engine.silence_began,
            VadEvent.SPEECH_ENDED: engine.voice_ended,
        }[event]
        async with self._caller_turn_lock:
            await self._cp_run_caller_intents(handler())

    async def _cp_own_playout(self, active: bool) -> None:
        if not self._cp_owns_caller_turns:
            return
        if active and self._cp_aside_playing:
            self._cp_playout_was_aside = True
            return
        if not active and self._cp_playout_was_aside:
            self._cp_playout_was_aside = False
            return
        async with self._caller_turn_lock:
            engine = self.caller_turn
            if active:
                engine.playout_started()
                return
            parked = engine.state is CallerTurnState.SELF_SPEAKING
            intents = engine.playout_finished()
            self._cp_reply_reference = (self._cp_reply_text, self.clock.now() + SELF_ECHO_TAIL_SECONDS)
            if parked and engine.state is not CallerTurnState.SELF_SPEAKING:
                await self._cp_reset_caller_voice_source()
            await self._cp_run_caller_intents(intents)

    async def _cp_tick_caller_turns(self) -> None:
        if not self._cp_owns_caller_turns:
            return
        async with self._caller_turn_lock:
            await self._cp_run_caller_intents(self.caller_turn.tick())

    async def _cp_caller_turns_frame(self, pcm: bytes, rate: int) -> None:
        if not self._cp_owns_caller_turns:
            return
        async with self._caller_turn_lock:
            await self._cp_run_caller_intents(self.caller_turn.caller_audio(pcm, rate))

    async def _cp_caller_turns_reply_finished(self) -> None:
        if not self._cp_owns_caller_turns:
            return
        async with self._caller_turn_lock:
            await self._cp_run_caller_intents(self.caller_turn.reply_finished())

    async def _cp_caller_turns_self_speech(self, speaking: bool) -> None:
        if not self._cp_owns_caller_turns:
            return
        async with self._caller_turn_lock:
            if speaking:
                self.caller_turn.self_speech_started()
                return
            if self.caller_turn.state is CallerTurnState.SELF_SPEAKING:
                await self._cp_reset_caller_voice_source()
            await self._cp_run_caller_intents(self.caller_turn.self_speech_finished())

    @abstractmethod
    async def _cp_reset_caller_voice_source(self) -> None: ...

    async def _cp_run_caller_intents(self, intents: list[CallerIntent]) -> None:
        for intent in intents:
            await self._cp_run_caller_intent(intent)

    async def _cp_run_caller_intent(self, intent: CallerIntent) -> None:
        match intent:
            case ForwardCallerAudio():
                for frame in intent.frames:
                    await self._cp_leg_forward_caller_pcm(frame, intent.rate)
            case ScoreEndpoint():
                task = asyncio.create_task(self._cp_score_endpoint(self.caller_turn, intent))
                self._caller_side_tasks.add(task)
                task.add_done_callback(self._caller_side_tasks.discard)
            case MarkSpeechStopped():
                self.state.turn_latency.vad_window_ms = intent.silence_window_ms
                self.state.turn_latency.mark_speech_stopped(intent.at)
            case CommitCallerTurn():
                logger.info(
                    f"{self._cp_label} - caller turn {self._cp_caller_turns + 1} "
                    f"{'provisionally ' if intent.provisional else ''}committed: "
                    f"reason={intent.reason.value} rescores={intent.rescores}"
                )
                await self._cp_send_provider({"type": "input_audio_buffer.commit"})
                if not intent.provisional:
                    self._cp_count_caller_turn(intent.reason, intent.rescores)
                    self._cp_cap_cut_pending = intent.reason is EndpointReasonEnum.CAP
                    record_caller_turn(intent)
            case ConfirmCallerTurn():
                self._cp_count_caller_turn(intent.reason, intent.rescores)
                record_caller_turn(intent)
            case RequestReply():
                if intent.kind is ReplyKindEnum.TURN and intent.continues_a_cut_fragment:
                    self._cp_compensate(CompensationEnum.FRAGMENT_CONTINUATION, f"turn={self._cp_caller_turns}")
                    await self._cp_send_provider(fragment_continuation_command())
                else:
                    await self._cp_send_provider({"type": "response.create"})
                if intent.kind is ReplyKindEnum.REASK:
                    logger.info(f"{self._cp_label} - manual turn stalled, re-asked once")
            case NotifyCallerSpeaking():
                if intent.speaking:
                    self._cp_warm_cues()
                    await self._cp_leg_speech_started()
                else:
                    await self._cp_leg_speech_stopped()
            case StopSelfSpeech():
                if await self._cp_abort_self_speech():
                    self.clock.release_audible()
            case ProvisionalTurnLapsed():
                self._cp_orphan_until = self.clock.now() + ORPHAN_TRANSCRIPT_WINDOW_MS / 1000
            case PlayBackchannel():
                if CONFIG.BACKCHANNELS:
                    task = asyncio.create_task(self._cp_play_backchannel())
                    self._caller_side_tasks.add(task)
                    task.add_done_callback(self._caller_side_tasks.discard)
            case CallerResumedAfterCommit():
                self._cp_resumed_after_cap = intent.reason is EndpointReasonEnum.CAP
                rung = "cap" if intent.rung is None else str(intent.rung)
                bucket = f"{intent.reason.value}:r{rung}"
                self.state.caller_resumed_after_commit[bucket] += 1
                record_caller_resumed(intent)

    def _cp_count_caller_turn(self, reason: EndpointReasonEnum, rescores: int) -> None:
        self.state.caller_turn_reasons[reason.value] += 1
        rung = "cap" if reason is EndpointReasonEnum.CAP else str(rescores)
        self.state.caller_turn_rungs[f"{reason.value}:r{rung}"] += 1

    async def _cp_score_endpoint(self, engine: CallerTurnEngine, intent: ScoreEndpoint) -> None:
        try:
            decision = await asyncio.to_thread(score_caller_window, intent.frames, intent.rate, intent.threshold)
        except Exception:
            logger.exception(f"{self._cp_label} - endpoint score failed; the rescore ladder carries the turn")
            async with self._caller_turn_lock:
                failed = engine.score_failed(intent.score_id)
                if engine is self.caller_turn:
                    await self._cp_run_caller_intents(failed)
            return
        record_endpoint_score(decision, intent.rung, intent.threshold)
        async with self._caller_turn_lock:
            scored = engine.endpoint_scored(intent.score_id, decision.complete, decision.probability)
            if engine is self.caller_turn:
                self.state.caller_eou_score_rungs[str(intent.rung)] += 1
                await self._cp_run_caller_intents(scored)

    async def _cp_send_provider(self, payload: dict) -> None:
        ws = self.provider_ws
        if ws is None or ws.state.name != "OPEN":
            return
        await ws.send(orjson.dumps(payload).decode())

    async def _cp_negotiate_caller_voice_source(self, voice_events: bool, echo_free_input: bool) -> None:
        self.caller_turn.echo_free_input = echo_free_input
        if self._cp_owns_caller_turns and not voice_events:
            await self._cp_degrade_to_provider_vad()

    async def _cp_degrade_to_provider_vad(self) -> None:
        if self._cp_provider_vad_forced:
            return
        self._cp_provider_vad_forced = True
        logger.error(f"{self._cp_label} - media leg reports no caller-voice source; using provider endpointing")
        if self.provider_ws is not None and not self.state.finalized:
            await self._cp_push_session(
                self.provider_ws,
                self.realtime.turn_detection(VadEngineEnum.SERVER_VAD),
                self.system_message,
            )

    @abstractmethod
    async def _cp_leg_speech_started(self) -> None: ...

    @abstractmethod
    async def _cp_leg_echo_over_injected_line(self) -> None: ...

    @property
    @abstractmethod
    def _cp_call_direction(self) -> CallDirectionEnum: ...

    @property
    @abstractmethod
    def _cp_leg_echo_free_input(self) -> bool: ...

    async def _cp_provider_speech_started(self) -> None:
        if self._idle_nudge_in_flight:
            await self._cp_leg_echo_over_injected_line()
            return
        await self._cp_leg_speech_started()

    async def _cp_provider_speech_stopped(self) -> None:
        if not self._idle_nudge_in_flight:
            await self._cp_leg_speech_stopped()

    async def _cp_abort_self_speech(self) -> bool:
        stopped = self._cp_stop_self_speech()
        if stopped:
            logger.info(f"{self._cp_label} - caller spoke over {self._cp_self_speech!r:.40}")
        await self._cp_discard_queued_playback()
        return stopped

    @abstractmethod
    async def _cp_leg_speech_stopped(self) -> None: ...

    @abstractmethod
    async def _cp_leg_forward_caller_pcm(self, pcm: bytes, rate: int) -> None: ...

    def _cp_turn_detection(self) -> dict | None:
        engine = self._cp_effective_vad_engine
        if manual_turns_enabled() and engine is not VadEngineEnum.MANUAL:
            if not self.SUPPORTS_MANUAL_TURNS:
                logger.warning(
                    f"{self._cp_label} - manual turns have no caller-voice source on this leg — using {engine.value}"
                )
            elif not eou_available():
                logger.error(f"{self._cp_label} - no EOU model, so manual turns cannot endpoint — using {engine.value}")
        return self.realtime.turn_detection(engine)

    async def _cp_open_session(self, ws: Any) -> None:
        opening_line = self._cp_opening_line()
        prompt = self.system_message
        if opening_line:
            prompt = f"{prompt}\n\n{build_opening_directive(opening_line)}"
            self._cp_reply_text = opening_line
        await self._cp_push_session(ws, None if opening_line else self._cp_turn_detection(), prompt)
        await self._cp_inject_call_facts(ws)
        if opening_line:
            await self._cp_trigger_opening_line(ws, opening_line)

    async def _cp_trigger_opening_line(self, ws: Any, message: str) -> None:
        logger.info(f"{self._cp_label} - triggering opening line: {message[:100]}")
        await self._cp_await_session_ack()
        self.state.waiting_for_initial_greeting = True
        self._cp_owe_the_caller()
        await ws.send(orjson.dumps(trigger_response()).decode())

    async def _cp_enable_caller_vad(self) -> None:
        await self._cp_push_active_config()

    async def _cp_push_active_config(self) -> None:
        if self.provider_ws is not None:
            await self._cp_push_session(self.provider_ws, self._cp_turn_detection(), self.system_message)

    @abstractmethod
    async def _cp_apply_escalate(self) -> None: ...

    @abstractmethod
    async def _cp_send_audio_chunk(self, pcm: bytes, rate: int) -> None: ...

    @abstractmethod
    async def _cp_dispatch_provider_event(self, raw_message: str) -> None: ...

    @property
    @abstractmethod
    def _cp_vector_store_id(self) -> str | None: ...

    @abstractmethod
    async def _cp_create_callback(
        self,
        callback_dt: datetime,
        notes: str | None,
        target_number: str | None,
        rescheduling: bool,
    ) -> bool: ...

    @abstractmethod
    async def _cp_drop_callback(self) -> bool: ...

    @property
    def _cp_caller_number(self) -> str | None:
        return None

    @abstractmethod
    async def _cp_send_dtmf_tones(self, digits: str) -> bool: ...

    @property
    def _cp_ending(self) -> bool:
        return False

    @property
    def _cp_can_escalate(self) -> bool:
        return False

    @property
    def _reflex_session_live(self) -> bool:
        return not self.state.finalized and not self._cp_ending and self.provider_ws is not None

    async def _cp_on_receive_fatal(self) -> None:
        return

    async def _cp_pump_provider(self) -> None:
        while not self.state.finalized:
            ws = self.provider_ws
            if ws is None:
                break
            try:
                async for raw_message in ws:
                    await self._cp_dispatch_provider_event(raw_message)
                    if self.state.finalized:
                        return
                    if self._reconnect_requested:
                        break
            except Exception:
                logger.exception(f"{self._cp_label} - provider receive loop error")
                if not self._reconnect_requested:
                    await self._cp_on_receive_fatal()
                    return
            if not self._reconnect_requested:
                logger.info(
                    f"{self._cp_label} - provider socket closed "
                    f"(finalized={self.state.finalized} owed={bool(self._cp_owed_since)})"
                )
                break
            if not self.state.finalized:
                await self._cp_reconnect_session()

    async def _cp_reconnect_session(self) -> None:
        self._reconnect_requested = False
        self._reconnect_count += 1
        self._empty_text_streak = 0
        logger.warning(
            f"{self._cp_label} - reconnecting realtime session ({self._reconnect_count}/{LIMITS.MAX_CONSECUTIVE_RECONNECTS})"
        )

        pending = self._cp_pending_caller_text()
        augmented = self.reconnect_system_message(self.system_message)

        await self._cp_play_reengagement(RECONNECT_BRIDGE_LINE)

        old = self.provider_ws
        self.provider_ws = None
        if old is not None:
            with contextlib.suppress(Exception):
                await old.close()

        self.turn = TurnEngine(self.clock.now)
        self._cp_cancel_caller_turn_tasks()
        self._cp_init_caller_turns()
        self._cp_reset_pending_control()
        self.state.waiting_for_initial_greeting = False
        self._idle_reengaged = False
        self._cp_answered_turn = -1
        self._cp_owe_the_caller()

        try:
            ws_url, ws_headers = self.realtime.connection_params(CONFIG.REALTIME_MODEL)
            ws = await connect_realtime_ws(ws_url, ws_headers)
            await self._cp_send_reconnect_config(ws, augmented)
            await self._cp_inject_call_facts(ws)
            if pending:
                await self._cp_redrive_answer(ws, {"type": "response.create"}, pending)
            self.provider_ws = ws
        except Exception:
            logger.exception(f"{self._cp_label} - reconnect could not resume a fresh session → ending")
            await self._cp_on_reopen_failure()

    async def _cp_send_reconnect_config(self, ws: Any, system_message: str) -> None:
        await self._cp_push_session(ws, self._cp_turn_detection(), system_message)

    async def _cp_on_reopen_failure(self) -> None:
        self.state.finalized = True

    def _cp_stop_self_speech(self) -> bool:
        if self._cp_self_speech is None:
            return False
        self._cp_self_speech_aborted = True
        return True

    def _cp_note_response_started(self) -> None:
        if self._cp_owns_caller_turns and self._cp_caller_speaking:
            self.turn.condemn_response = True
        if (
            self._cp_answered_turn == self._cp_caller_turns
            and not self.state.waiting_for_initial_greeting
            and not self._pending_post_swap_reply
            and not self._cp_swap_settling
            and not self._cp_continuation_expected
        ):
            self.turn.condemn_response = True
        self._cp_continuation_expected = False
        self._cp_response_turn = self._cp_caller_turns

    def _cp_on_caller_turn(self) -> None:
        self._cp_caller_turns += 1
        if self._cp_stop_self_speech():
            self.clock.release_audible()
        self._cp_mark_activity()
        self._idle_reengaged = False
        self._cp_owe_the_caller()

    def _cp_on_caller_speech(self) -> None:
        self.clock.release_audible()
        self._cp_mark_activity()
        self._idle_reengaged = False

    async def _maybe_recover_dead_turn(
        self,
        is_greeting: bool,
        produced: bool,
        control_acted: bool,
        kb_query: str | None,
        verdict: TurnVerdictEnum,
        response_text: str,
        side_acted: bool = False,
    ) -> None:
        if (
            is_greeting
            or control_acted
            or self._cp_swap_settling
            or not self._reflex_session_live
            or self._cp_caller_speaking
        ):
            return
        if verdict is TurnVerdictEnum.TRUNCATED:
            await self._cp_finish_truncated_answer(response_text)
            return
        if produced or self._cp_answered_turn == self._cp_caller_turns:
            return
        if kb_query is not None:
            recovery_key = (self._cp_tool_generation(), self._cp_caller_turns)
            if self._cp_kb_recovery_key == recovery_key:
                return
            self._cp_kb_recovery_key = recovery_key
            self._cp_remedy_attempted = True
            self._cp_compensate(CompensationEnum.KB_DEAD_TURN, f"query={kb_query!r}")
            await self._cp_recover_narrated_search(self.provider_ws, kb_query)
            return
        if self._cp_remedy_attempted:
            return
        self._cp_remedy_attempted = True
        prefetched_tool = self._cp_prefetched_tool_result()
        if verdict is TurnVerdictEnum.FABRICATED or prefetched_tool is not None:
            pending = self._cp_pending_caller_text()
            if prefetched_tool is not None:
                tool_name, result_text = prefetched_tool
                self._cp_compensate(CompensationEnum.TOOL_OFF_BAND_RESULT, f"tool={tool_name} pending={pending!r}")
                command = tool_grounded_recovery_command(result_text, self._cp_spoken_this_turn())
            else:
                self._cp_compensate(CompensationEnum.TOOL_RESULT_FABRICATED, f"pending={pending!r}")
                command = fabricated_result_recovery_command()
            await self._cp_redrive_answer(self.provider_ws, command, pending)
            return
        if side_acted:
            return
        if self.turn.response_in_flight:
            self._cp_remedy_attempted = False
            return
        pending = self._cp_pending_caller_text()
        self._cp_compensate(CompensationEnum.DEAD_TURN_REPROMPT, f"turn_empty pending={pending!r}")
        await self._cp_redrive_answer(self.provider_ws, dead_turn_recovery_command(), pending)

    async def _cp_finish_truncated_answer(self, response_text: str) -> None:
        text = response_text.strip()
        if len(text) > len(self._cp_truncated_answer):
            self._cp_truncated_answer = text
        if self._cp_truncation_redelivered:
            return
        if self._cp_continuation_expected:
            self._cp_truncation_remedied = True
            return
        if not self._cp_truncation_remedied:
            self._cp_truncation_remedied = True
            self._cp_compensate(CompensationEnum.PROVIDER_TRUNCATED_DONE, f"tail={self._cp_spoken_this_turn()[-40:]!r}")
            self._cp_continuation_expected = True
            await self._cp_redrive_answer(
                self.provider_ws,
                midstream_continue_command(self._cp_spoken_this_turn()),
                None,
            )
            self._cp_owe_the_remedy()
            return
        query = self._cp_pending_caller_text() or self._cp_kb_prefetch_query or self._cp_last_caller_text() or ""
        turns_at_start = self._cp_caller_turns
        if query and await self._cp_answer_off_band(self.provider_ws, query, ""):
            self._cp_compensate(CompensationEnum.PROVIDER_TRUNCATION_REDELIVERY, f"arm=offband query={query!r}")
            self._cp_truncation_redelivered = True
            self._cp_mark_turn_answered(self._cp_response_turn)
            return
        if self._cp_caller_turns != turns_at_start:
            self._cp_compensate(CompensationEnum.PROVIDER_TRUNCATION_REDELIVERY, f"arm=none query={query!r}")
            return
        sentences = SENTENCE_END_PATTERN.match(self._cp_truncated_answer)
        if sentences and await self._cp_play_reengagement(f"{RESTATE_AFTER_CUT_PREFIX}{sentences.group(0)}"):
            self._cp_compensate(CompensationEnum.PROVIDER_TRUNCATION_REDELIVERY, "arm=restate")
            self._cp_truncation_redelivered = True
            self._cp_mark_turn_answered(self._cp_response_turn)
            return
        self._cp_compensate(CompensationEnum.PROVIDER_TRUNCATION_REDELIVERY, f"arm=none query={query!r}")

    async def _maybe_idle_reengage(self, elapsed_silence: float, silence_timeout: float) -> None:
        if self._idle_reengaged or not self._reflex_session_live or self._cp_caller_speaking:
            return
        holding = self._cp_holding
        nudge_at = TIMEOUTS.HOLD_REASSURE_AT if holding else silence_timeout - TIMEOUTS.IDLE_REENGAGE_LEAD
        if nudge_at < TIMEOUTS.IDLE_REENGAGE_MIN_SILENCE or elapsed_silence < nudge_at:
            return
        self._idle_reengaged = True
        self._cp_compensate(CompensationEnum.IDLE_REENGAGE, f"silent={elapsed_silence:.0f}s hold={holding}")
        logger.info(
            f"{self._cp_label} - caller idle {elapsed_silence:.0f}s → {'hold reassurance' if holding else 're-engagement check-in'}"
        )
        await self._cp_play_reengagement(HOLD_REASSURE_LINE if holding else IDLE_REENGAGE_LINE)

    async def _cp_silence_monitor_loop(self) -> None:
        silence_timeout = LIMITS.SILENCE_TIMEOUT
        self._cp_mark_activity()
        try:
            while not self._cp_call_over:
                await self.clock.wait(TIMEOUTS.SILENCE_CHECK_INTERVAL)
                if self._cp_call_over:
                    break
                await self._cp_tick_response_debt()
                if self._cp_caller_speaking:
                    continue
                elapsed_silence = self._cp_elapsed_silence()
                silence_timeout = LIMITS.HOLD_SILENCE_TIMEOUT if self._cp_holding else LIMITS.SILENCE_TIMEOUT
                if elapsed_silence >= silence_timeout:
                    await self._cp_speak_farewell()
                    await self._cp_end_for_silence(silence_timeout)
                    break
                await self._cp_tick_input_channels()
                await self._cp_tick_caller_turns()
                await self._maybe_idle_reengage(elapsed_silence, silence_timeout)
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception(f"{self._cp_label} - silence monitor failed")

    async def _cp_speak_farewell(self) -> None:
        if not self._reflex_session_live:
            return
        logger.info(f"{self._cp_label} - silence hangup → spoken goodbye")
        await self._cp_play_reengagement(self._cp_spoken_line(SpokenLineEnum.IDLE_FAREWELL))

    async def _cp_wait_out_the_call_length_cap(self, max_seconds: float) -> None:
        if max_seconds <= MAX_LENGTH_WARNING_LEAD:
            await self.clock.wait(max_seconds)
            return
        await self.clock.wait(max_seconds - MAX_LENGTH_WARNING_LEAD)
        cut_at = self.clock.now() + MAX_LENGTH_WARNING_LEAD
        while not self.state.finalized and not await self._cp_speak_max_length_warning():
            if self.clock.now() + TIMEOUTS.SILENCE_CHECK_INTERVAL >= cut_at:
                break
            await self.clock.wait(TIMEOUTS.SILENCE_CHECK_INTERVAL)
        await self.clock.wait(max(0.0, cut_at - self.clock.now()))

    async def _cp_speak_max_length_warning(self) -> bool:
        if not self._reflex_session_live:
            return True
        if self._cp_caller_voice_active or self.turn.response_in_flight or self._cp_speech_in_flight:
            return False
        logger.info(f"{self._cp_label} - call length cap approaching → heads-up")
        with contextlib.suppress(Exception):
            await self._cp_play_reengagement(self._cp_spoken_line(SpokenLineEnum.MAX_LENGTH_WARNING))
        return True

    async def _cp_speak_max_length_farewell(self) -> None:
        if not self._reflex_session_live:
            return
        logger.info(f"{self._cp_label} - max call length reached → spoken goodbye")
        await self._cp_supersede_playback()
        with contextlib.suppress(Exception):
            await self._cp_play_reengagement(self._cp_spoken_line(SpokenLineEnum.MAX_LENGTH_FAREWELL))

    @property
    def _idle_nudge_in_flight(self) -> bool:
        return self._cp_self_speech is not None

    def _cp_is_self_echo(self, transcript: str) -> bool:
        if is_self_echo(transcript, self._cp_self_speech or self._cp_recent_line()):
            return True
        if not self._cp_owns_caller_turns:
            return False
        if not (self.caller_turn.provisional_pending or self.clock.now() <= self._cp_orphan_until):
            return False
        return any(
            is_self_echo(transcript, spoken) or echoes_our_words(transcript, spoken)
            for spoken in self._cp_reply_references()
        )

    def _cp_reply_references(self) -> list[str]:
        spoken: list[str] = []
        if self._cp_reply_text and self._cp_owns_caller_turns and self.caller_turn.own_speech_open:
            spoken.append(self._cp_reply_text)
        reference = self._cp_reply_reference
        if reference is not None and self.clock.now() <= reference[1] and reference[0]:
            spoken.append(reference[0])
        return spoken

    def _cp_recent_line(self) -> str | None:
        reference = self._cp_echo_reference
        if reference is None or self.clock.now() > reference[1]:
            return None
        return reference[0]

    async def _cp_play_pcm(self, pcm: bytes, rate: int, text: str) -> bool:
        if self._cp_playback_lock is None:
            self._cp_playback_lock = asyncio.Lock()
        self._cp_playback_generation += 1
        generation = self._cp_playback_generation
        async with self._cp_playback_lock:
            if generation != self._cp_playback_generation:
                return False
            self._cp_self_speech = text
            await self._cp_caller_turns_self_speech(True)
            clip_seconds = len(pcm) / (rate * PCM16_BYTES_PER_SAMPLE)
            logger.info(f"{self._cp_label} - injected clip start: {clip_seconds:.1f}s, {text[:40]!r}")
            self.clock.hold_audible_for(clip_seconds + TIMEOUTS.IDLE_ECHO_TAIL)
            self._cp_self_speech_aborted = False
            chunk = int(rate * PCM16_BYTES_PER_SAMPLE * self._cp_chunk_seconds)
            completed = False
            try:
                started = self.clock.now()
                sent_seconds = 0.0
                for start in range(0, len(pcm), chunk):
                    if self._cp_playback_stopped or generation != self._cp_playback_generation:
                        break
                    piece = pcm[start : start + chunk]
                    await self._cp_send_audio_chunk(piece, rate)
                    sent_seconds += len(piece) / (rate * PCM16_BYTES_PER_SAMPLE)
                    delay = started + sent_seconds - self._cp_playback_lead_seconds - self.clock.now()
                    if delay > 0:
                        await self.clock.wait(delay)
                else:
                    completed = True
                if completed and generation == self._cp_playback_generation:
                    await self.clock.wait(TIMEOUTS.IDLE_ECHO_TAIL)
                return completed
            finally:
                if generation == self._cp_playback_generation:
                    self._cp_echo_reference = (text, self.clock.now() + SELF_ECHO_TAIL_SECONDS)
                    self._cp_self_speech = None
                    await self._cp_caller_turns_self_speech(False)

    @property
    def _cp_playback_stopped(self) -> bool:
        return self.state.finalized or self._cp_ending or self._cp_self_speech_aborted

    async def _cp_inject_context(self, ws: Any, text: str) -> None:
        if ws is None or ws.state.name != "OPEN":
            return
        item = {
            "type": "conversation.item.create",
            "item": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]},
        }
        with contextlib.suppress(Exception):
            await ws.send(orjson.dumps(item).decode())

    async def _cp_request_readback(self, tool_name: str, arguments: dict, missing: tuple[str, ...]) -> None:
        whisper = readback_whisper(tool_name, arguments, list(missing))
        await self._cp_inject_context(self.provider_ws, f"{WHISPER_PREFIX} {whisper}")

    async def _cp_redrive_answer(self, ws: Any, command: dict, pending: str | None) -> None:
        if self._cp_answered_turn == self._cp_caller_turns and not self._cp_continuation_expected:
            self._cp_compensate(CompensationEnum.INVARIANT_REMEDY_ON_ANSWERED, f"pending={pending!r}")
        if pending:
            await self._cp_inject_context(ws, f"{CONTEXT_PREFIX} собеседник ждёт ответа на свой вопрос: «{pending}»")
        with contextlib.suppress(Exception):
            await ws.send(orjson.dumps(command).decode())

    async def _cp_inject_call_facts(self, ws: Any) -> None:
        try:
            number = self._cp_caller_number
        except Exception:
            logger.exception(f"{self._cp_label} - caller-number lookup failed")
            return
        if number:
            await self._cp_inject_context(ws, f"{CONTEXT_PREFIX} обратный звонок будет сделан на номер {number}.")

    async def _cp_synthesize_reengagement(self, text: str) -> bytes | None:
        self._cp_speech_in_flight += 1
        try:
            return await self._cp_synthesize_line(text)
        finally:
            self._cp_speech_in_flight -= 1

    async def _cp_synthesize_line(self, text: str) -> bytes | None:
        if not has_speakable_content(text):
            logger.info(f"{self._cp_label} - nothing to say in {text!r}, not synthesized")
            return None
        timeout = TTS_ANSWER_TIMEOUT_SECONDS if len(text) > TTS_SHORT_LINE_MAX_CHARS else TTS_INJECTED_TIMEOUT_SECONDS
        try:
            pcm = await synthesize_injected_line(
                text,
                self.assistant_config.voice.value,
                self.assistant_config.amplua.value,
                sample_rate=self._cp_audio_rate,
                timeout=timeout,
            )
        except Exception:
            logger.exception(f"{self._cp_label} - injected-line synth failed")
            return None
        with contextlib.suppress(Exception):
            await CostService.record_cost(
                self.assistant_config.workspace_id,
                self._cp_cost_call_id,
                CostCategoryEnum.SPEECH_SYNTHESIS,
                SYNTHESIS_MODEL,
                {Unit.SYNTHESIS_REQUEST: synthesis_requests(text)},
            )
        return pcm

    async def _cp_play_reengagement(self, text: str) -> bool:
        turns_before = self._cp_caller_turns
        if self._cp_speech_in_flight:
            self._cp_compensate(CompensationEnum.INVARIANT_OVERLAPPING_INJECTION, f"text={text[:40]!r}")
        pcm = await self._cp_synthesize_reengagement(text)
        if pcm is None:
            return False
        return await self._cp_play_prepared_reengagement(text, pcm, turns_before)

    async def _cp_play_prepared_reengagement(self, text: str, pcm: bytes, turns_before: int) -> bool:
        if self._cp_caller_turns != turns_before:
            return False
        self._cp_speech_in_flight += 1
        try:
            await self._cp_commit_injected_line(text)
            return await self._cp_play_pcm(pcm, self._cp_audio_rate, text)
        finally:
            self._cp_speech_in_flight -= 1

    async def _cp_recover_narrated_search(self, ws: Any, query: str) -> None:
        if await self._cp_deliver_speculation(ws, query, "narrated_search"):
            return
        snippets = await self._cp_kb_snippets(query) if query else ""
        if not snippets:
            if query:
                logger.warning(
                    f"{self._cp_label} - KB recovery found NOTHING for {query!r} → asking the model to search"
                )
            else:
                logger.warning(
                    f"{self._cp_label} - narrated search with no pending question → asking the model to search"
                )
            await self._cp_redrive_answer(ws, kb_dead_turn_recovery_command(self._cp_can_escalate), query)
            return
        logger.info(f"{self._cp_label} - KB recovery retrieved {len(snippets)} chars for {query!r} → grounded re-drive")
        spoken = self._cp_spoken_this_turn()
        if not spoken.strip():
            if await self._cp_answer_while_bridging(ws, query, snippets):
                return
        elif LOOKUP_BRIDGE_PATTERN.fullmatch(spoken.strip()) and await self._cp_answer_off_band(
            ws,
            query,
            evidence=snippets,
        ):
            return
        with contextlib.suppress(Exception):
            await ws.send(orjson.dumps(kb_grounded_recovery_command(snippets, spoken)).decode())
        self._cp_owe_the_remedy()

    async def _cp_replace_suppressed_denial(self, denied_text: str) -> bool:
        query = self._cp_pending_caller_text() or self._cp_response_prefetch_query()
        self._cp_compensate(CompensationEnum.KB_DENIAL_SUPPRESSED, f"query={query!r}")
        turns_at_start = self._cp_caller_turns
        snippets = await self._cp_kb_snippets(query) if query else ""
        if query and await self._cp_answer_while_bridging(self.provider_ws, query, snippets):
            return True
        if denied_text.strip() and self._cp_caller_turns == turns_at_start:
            return await self._cp_play_reengagement(denied_text.strip())
        return False

    def _cp_drop_tool_prefetch(self) -> None:
        if self._cp_tool_prefetch is not None and not self._cp_tool_prefetch.done():
            self._cp_tool_prefetch.cancel()
        self._cp_tool_prefetch = None

    def _cp_launch_tool_prefetch(self) -> None:
        self._cp_drop_tool_prefetch()
        tool_defs = self._cp_read_tool_defs()
        if not tool_defs:
            return
        self._cp_tool_prefetch = asyncio.create_task(self._cp_select_and_run_read_tool(tool_defs))

    async def _cp_select_and_run_read_tool(self, tool_defs: list[dict]) -> tuple[str, str] | None:
        try:
            async with asyncio.timeout(TOOL_SELECTION_DEADLINE):
                result = await tool_intent_agent.run(
                    f"Разговор:\n\n{self._build_transcript_tail()}",
                    deps=ToolIntentDeps(current_time=current_business_time(), tools_json=read_tools_json(tool_defs)),
                )
        except Exception:
            logger.exception(f"{self._cp_label} - tool intent selection failed")
            return None
        if result.usage is not None:
            with contextlib.suppress(Exception):
                await CostService.record_chat_completion(
                    self.assistant_config.workspace_id,
                    self._cp_cost_call_id,
                    CostCategoryEnum.TOOL_SELECTION,
                    DEFAULT_AGENT_MODEL,
                    result.usage.input_tokens or 0,
                    result.usage.output_tokens or 0,
                    cached_tokens=result.usage.cache_read_tokens or 0,
                )
        intent = result.output
        offered = {tool.get("name") for tool in tool_defs}
        if not intent.tool_name or intent.tool_name not in offered:
            return None
        outcome = await self._cp_dispatch_off_band_tool(intent.tool_name, dict(intent.arguments))
        if outcome is None or outcome.action_blocked or outcome.readback_missing or outcome.failed:
            return None
        return intent.tool_name, outcome.text

    def _cp_prefetched_tool_result(self) -> tuple[str, str] | None:
        task = self._cp_tool_prefetch
        if task is None or not task.done() or task.cancelled():
            return None
        try:
            return task.result()
        except Exception:
            return None

    def _cp_drop_kb_prefetch(self) -> None:
        if self._cp_kb_prefetch is not None and not self._cp_kb_prefetch.done():
            self._cp_kb_prefetch.cancel()
        self._cp_kb_prefetch = None

    def _cp_launch_kb_prefetch(self, transcript: str) -> None:
        store_id = self._cp_vector_store_id
        self._cp_drop_kb_prefetch()
        if not store_id:
            return
        self._cp_kb_prefetch_query = transcript
        self._cp_kb_prefetch_turn = self._cp_caller_turns
        self._cp_kb_prefetch = asyncio.create_task(self._cp_search_with_cost(store_id, transcript))

    async def _cp_search_with_cost(self, store_id: str, query: str) -> str:
        found = await get_knowledge_backend().search(store_id, query)
        await self._cp_record_kb_search_cost()
        return found

    async def _cp_record_kb_search_cost(self) -> None:
        with contextlib.suppress(Exception):
            await CostService.record_chat_completion(
                self.assistant_config.workspace_id,
                self._cp_cost_call_id,
                CostCategoryEnum.KB_RETRIEVAL,
                REALTIME_TO_CHAT_MODEL[CONFIG.REALTIME_MODEL],
                0,
                file_search_requests=1,
            )

    def _cp_drop_kb_speculation(self) -> None:
        if self._cp_kb_speculation is not None and not self._cp_kb_speculation.done():
            self._cp_kb_speculation.cancel()
        self._cp_kb_speculation = None
        self._cp_kb_speculation_turn = -1

    def _cp_launch_kb_speculation(self, query: str) -> None:
        self._cp_drop_kb_speculation()
        if not self._cp_vector_store_id or not query:
            return
        turn = self._cp_caller_turns
        self._cp_kb_speculation_turn = turn
        self._cp_kb_speculation = asyncio.create_task(self._cp_speculate_kb_answer(turn, query, self.clock.now()))

    def _cp_turn_still_owed(self, turn: int, since: float) -> bool:
        if self._cp_caller_turns != turn or self._cp_answered_turn == turn or self.state.finalized:
            return False
        return self.turn.last_audio_out_monotonic < since

    async def _cp_speculate_kb_answer(
        self,
        turn: int,
        query: str,
        armed_at: float,
    ) -> tuple[tuple[KbAnswer, int, int], bytes] | None:
        snippets = await self._cp_kb_snippets(query)
        if not snippets or not self._cp_turn_still_owed(turn, armed_at):
            return None
        generated = await self._cp_generate_off_band_answer(query, turn, snippets)
        if generated is None or not generated[0].text:
            return None
        if not self._cp_turn_still_owed(turn, armed_at):
            self._cp_compensate(
                CompensationEnum.KB_SPECULATIVE_ANSWER,
                f"outcome=native_won generation_ms={generated[1]}",
            )
            return None
        pcm = await self._cp_synthesize_line(generated[0].text)
        return None if pcm is None else (generated, pcm)

    async def _cp_deliver_speculation(self, ws: Any, query: str, trigger: str) -> bool:
        task = self._cp_kb_speculation
        turn = self._cp_caller_turns
        if task is None or self._cp_kb_speculation_turn != turn or ws is None or not query:
            return False
        try:
            async with asyncio.timeout(TIMEOUTS.KB_SPECULATION_WAIT):
                prepared = await asyncio.shield(task)
        except TimeoutError:
            self._cp_compensate(CompensationEnum.KB_SPECULATIVE_ANSWER, f"outcome=not_ready trigger={trigger}")
            self._cp_drop_kb_speculation()
            return False
        except asyncio.CancelledError:
            if task.cancelled():
                return False
            raise
        except Exception:
            logger.exception(f"{self._cp_label} - speculative KB answer failed")
            return False
        if self._cp_caller_turns != turn:
            return False
        if self._cp_answered_turn == turn:
            return True
        if prepared is None:
            return False
        if not self._cp_owed_since or not self._cp_response_debt_open(self._cp_owed_since):
            self._cp_compensate(CompensationEnum.KB_SPECULATIVE_ANSWER, f"outcome=native_won trigger={trigger}")
            self._cp_drop_kb_speculation()
            return False
        self._cp_drop_kb_speculation()
        if self.turn.response_in_flight:
            self.turn.condemn_response = True
        return await self._cp_deliver_off_band_answer(ws, query, *prepared, f"speculative:{trigger}")

    def _cp_prefetched_snippets(self) -> str | None:
        task = self._cp_kb_prefetch
        if task is None or not task.done() or task.cancelled():
            return None
        try:
            return task.result()
        except Exception:
            return None

    def _cp_kb_has_an_answer(self) -> bool:
        return bool(self._cp_prefetched_snippets())

    async def _cp_kb_snippets(self, query: str) -> str:
        if query == self._cp_kb_prefetch_query:
            task = self._cp_kb_prefetch
            if task is not None:
                try:
                    async with asyncio.timeout(KB_SEARCH_DEADLINE):
                        return await asyncio.shield(task)
                except asyncio.CancelledError:
                    if task.cancelled():
                        return ""
                    raise
                except TimeoutError:
                    logger.warning(f"{self._cp_label} - timed out waiting for prefetched KB search")
                    return ""
                except Exception:
                    logger.exception(f"{self._cp_label} - prefetched KB search failed")
                    return ""
        store_id = self._cp_vector_store_id
        if not store_id or not query:
            return ""
        try:
            async with asyncio.timeout(KB_SEARCH_DEADLINE):
                return await self._cp_search_with_cost(store_id, query)
        except Exception:
            logger.exception(f"{self._cp_label} - off-band KB search failed")
            return ""

    def _cp_on_text_delta(self, delta: str, tool_names: frozenset[str]) -> None:
        self.turn.on_text_delta(delta, tool_names)
        if self.turn.leak_guard.suppress_audio:
            return
        if self._cp_answered_turn == self._cp_caller_turns:
            return
        streamed = self.turn.streamed_text()
        if self._cp_vector_store_id and (
            KB_FACT_DENIAL_PATTERN.search(streamed)
            or (
                KB_CLARIFICATION_PATTERN.search(streamed)
                and (worth_searching(self._cp_pending_caller_text() or "") or self._cp_kb_has_an_answer())
            )
        ):
            self.turn.suppress_as_denial()
        elif (
            self._cp_rephrased_turn != self._cp_caller_turns
            and not asked_to_repeat(self._cp_last_caller_text())
            and repeats_our_last_line(streamed, self._cp_last_assistant_text())
        ):
            self._cp_rephrased_turn = self._cp_caller_turns
            self._cp_compensate(CompensationEnum.REPEAT_SUPPRESSED, f"turn={self._cp_caller_turns}")
            self.turn.suppress_as_repeat()

    async def _cp_generate_off_band_answer(
        self,
        query: str,
        turns_at_start: int,
        evidence: str,
    ) -> tuple[KbAnswer, int, int] | None:
        store_id = self._cp_vector_store_id
        if not store_id:
            return None
        generation_started = time.monotonic()
        try:
            answer = await get_knowledge_backend().answer(
                store_id,
                query,
                self._build_transcript_tail(),
                CONFIG.REALTIME_MODEL,
                kb_synth_instructions(
                    self.assistant_config.name,
                    self.assistant_config.specialty,
                    self.assistant_config.voice,
                    evidence,
                ),
            )
        except Exception:
            logger.exception(f"{self._cp_label} - off-band KB answer failed")
            return None
        generation_ms = int((time.monotonic() - generation_started) * 1000)
        with contextlib.suppress(Exception):
            await CostService.record_chat_completion(
                self.assistant_config.workspace_id,
                self._cp_cost_call_id,
                CostCategoryEnum.KB_RETRIEVAL,
                REALTIME_TO_CHAT_MODEL[CONFIG.REALTIME_MODEL],
                answer.input_tokens,
                answer.output_tokens,
                file_search_requests=1,
            )
        return answer, generation_ms, turns_at_start

    async def _cp_answer_while_bridging(self, ws: Any, query: str, evidence: str) -> bool:
        key = (self._cp_tool_generation(), self._cp_caller_turns)
        task = self._cp_kb_answer_task
        if self._cp_kb_answer_key == key and task is not None:
            return await asyncio.shield(task)
        self._cp_kb_answer_key = key
        task = asyncio.create_task(self._cp_answer_while_bridging_once(ws, query, evidence))
        self._cp_kb_answer_task = task
        return await asyncio.shield(task)

    async def _cp_answer_while_bridging_once(self, ws: Any, query: str, evidence: str) -> bool:
        turn = self._cp_caller_turns
        answer_task = asyncio.create_task(self._cp_generate_off_band_answer(query, turn, evidence))
        bridge_task = asyncio.create_task(self._cp_bridge_the_wait(lambda: not answer_task.done()))
        pcm_task: asyncio.Task[bytes | None] | None = None
        try:
            generated = await answer_task
            if generated is not None and generated[0].text and self._cp_caller_turns == turn:
                pcm_task = asyncio.create_task(self._cp_synthesize_reengagement(generated[0].text))
            if not await bridge_task:
                if self._cp_caller_speaking:
                    self._cp_compensate(CompensationEnum.KB_OFF_BAND_ANSWER, f"stale=barged_filler query={query!r}")
                    return True
                return False
            pcm = await pcm_task if pcm_task is not None else None
            if generated is None or not generated[0].text:
                return False
            return await self._cp_deliver_off_band_answer(ws, query, generated, pcm, "recovered")
        finally:
            for task in (bridge_task, answer_task, pcm_task):
                if task is None:
                    continue
                if not task.done():
                    task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    async def _cp_answer_off_band(self, ws: Any, query: str, evidence: str) -> bool:
        turn = self._cp_caller_turns
        generated = await self._cp_generate_off_band_answer(query, turn, evidence)
        if generated is None or not generated[0].text:
            return False
        pcm = await self._cp_synthesize_reengagement(generated[0].text) if self._cp_caller_turns == turn else None
        return await self._cp_deliver_off_band_answer(ws, query, generated, pcm, "recovered")

    async def _cp_deliver_off_band_answer(
        self,
        ws: Any,
        query: str,
        generated: tuple[KbAnswer, int, int],
        pcm: bytes | None,
        source: str,
    ) -> bool:
        answer, generation_ms, turns_at_start = generated
        if self._cp_off_band_turn == turns_at_start:
            self._cp_compensate(CompensationEnum.KB_OFF_BAND_ANSWER, f"stale=already_answered source={source}")
            return True
        if self._cp_caller_turns != turns_at_start or self._cp_caller_voice_active:
            self._cp_compensate(CompensationEnum.KB_OFF_BAND_ANSWER, f"stale=turn_moved_on source={source}")
            await self._cp_inject_context(
                ws,
                f"{CONTEXT_PREFIX} на предыдущий вопрос («{query}») ответ нашёлся: {answer.text}",
            )
            return True
        if pcm is None:
            return False
        owed_since = self._cp_owed_since
        speak_started = time.monotonic()
        self._cp_off_band_turn = turns_at_start
        self._cp_mark_turn_answered(turns_at_start)
        heard_whole = await self._cp_play_prepared_reengagement(answer.text, pcm, turns_at_start)
        speak_ms = int((time.monotonic() - speak_started) * 1000)
        lead_ms = int((speak_started - owed_since) * 1000) if owed_since else -1
        self._cp_compensate(
            CompensationEnum.KB_OFF_BAND_ANSWER,
            f"source={source} query={query!r} chars={len(answer.text)} generation_ms={generation_ms} "
            f"lead_ms={lead_ms} speak_ms={speak_ms} barged={not heard_whole}",
        )
        await self._cp_inject_context(ws, f"{CONTEXT_PREFIX} собеседник уже услышал этот ответ: {answer.text}")
        return True

    async def _cp_verify_denial(self, ws: Any, question: str, already_heard: str) -> None:
        if not self._reflex_session_live or self._cp_caller_speaking:
            return
        snippets = await self._cp_kb_snippets(question)
        if not snippets:
            logger.info(f"{self._cp_label} - denial verified: the KB really has nothing for {question!r}")
            return
        if not self._reflex_session_live or self._cp_caller_speaking:
            logger.info(f"{self._cp_label} - denial correction dropped: the turn moved on while we searched")
            return
        self._cp_compensate(CompensationEnum.KB_UNSEARCHED_DENIAL, f"question={question!r}")
        if await self._cp_answer_off_band(ws, question, evidence=snippets):
            return
        logger.warning(
            f"{self._cp_label} - the model denied the KB but it holds {len(snippets)} chars for {question!r} "
            f"(heard={already_heard[:60]!r}) — no off-band answer either, so the denial stands"
        )

    def _cp_denial_to_verify(self, out: Any, committable: str) -> str | None:
        if out.narrated_search or self._cp_denial_checked:
            return None
        if not committable or not out.denied_the_knowledge_base():
            return None
        if not self._cp_vector_store_id:
            return None
        return self._cp_pending_caller_text() or None

    def _cp_kb_recovery_query(self, attempted_file_search: bool) -> str | None:
        if not attempted_file_search or not self._cp_vector_store_id:
            return None
        return self._cp_pending_caller_text() or self._cp_response_prefetch_query()

    def _cp_response_prefetch_query(self) -> str:
        if self._cp_kb_prefetch_turn != self._cp_response_turn:
            return ""
        return self._cp_kb_prefetch_query

    async def _cp_schedule_callback(self) -> bool:
        if self._cp_callback_attempt_turn == self._cp_caller_turns:
            return False
        transcript = self._build_transcript_tail()
        if not transcript:
            return False
        self._cp_callback_attempt_turn = self._cp_caller_turns
        async with db_context() as db:
            allowed, reason = await can_workspace_make_calls(db, self.assistant_config.workspace_id)
        if not allowed:
            logger.warning(f"{self._cp_label} - callback refused, workspace cannot place calls: {reason}")
            return await self._cp_play_reengagement(CALLBACK_INELIGIBLE_LINE)
        extract_task = asyncio.create_task(self._cp_extract_callback_time(transcript))
        if not await self._cp_settled_within_dead_air(extract_task):
            await self._cp_play_reengagement(CALLBACK_FILLER_LINE)
        extracted = await extract_task
        if extracted is not None and not extracted.requested:
            logger.info(
                f"{self._cp_label} - schedule_callback without a live request in the transcript; nothing to book"
            )
            return False
        callback_dt = parse_local_future_iso(extracted.datetime_iso, CONFIG.TIMEZONE) if extracted is not None else None
        if callback_dt is None:
            return await self._cp_play_reengagement(CALLBACK_UNAVAILABLE_LINE)
        callback_dt = callback_dt.replace(second=0, microsecond=0)
        target_number = extracted_callback_number(extracted.phone)
        if target_number is None and (extracted.phone or extracted.phone_mentioned):
            repeat_line = self._cp_spoken_line(
                SpokenLineEnum.CALLBACK_NUMBER_REPEAT_DTMF
                if self._cp_supports_dtmf
                else SpokenLineEnum.CALLBACK_NUMBER_REPEAT
            )
            return await self._cp_play_reengagement(repeat_line)
        committed_key = f"{callback_dt.isoformat()}|{target_number or ''}"
        if self._cp_callback_lock is None:
            self._cp_callback_lock = asyncio.Lock()
        async with self._cp_callback_lock:
            if self._side_action_committed(SideActionEnum.SCHEDULE_CALLBACK, committed_key):
                return False
            rescheduling = self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is not None
            if not await self._cp_create_callback(callback_dt, extracted.notes, target_number, rescheduling):
                return await self._cp_play_reengagement(CALLBACK_UNAVAILABLE_LINE)
            self._mark_side_action_committed(SideActionEnum.SCHEDULE_CALLBACK, committed_key)
        local_dt = callback_dt.astimezone(ZoneInfo(CONFIG.TIMEZONE))
        spoken = await self._cp_play_reengagement(
            callback_scheduled_line(local_dt, datetime.now(local_dt.tzinfo), target_number is not None, rescheduling)
        )
        if self.provider_ws is not None:
            when = f"{local_dt:%d.%m в %H:%M}" + (f", номер {target_number}" if target_number else "")
            await self._cp_inject_context(
                self.provider_ws,
                f"{WHISPER_PREFIX} {CALLBACK_DONE_WHISPER.format(when=when)}",
            )
        return spoken

    async def _cp_settled_within_dead_air(self, task: asyncio.Task) -> bool:
        budget = asyncio.create_task(self.clock.wait(TIMEOUTS.DEAD_AIR_BUDGET))
        done, _ = await asyncio.wait({task, budget}, return_when=asyncio.FIRST_COMPLETED)
        budget.cancel()
        return task in done

    def _side_action_committed(self, action: SideActionEnum, value: str) -> bool:
        return self._completed_side_actions.get(action) == value

    def _side_action_value(self, action: SideActionEnum) -> str | None:
        return self._completed_side_actions.get(action)

    def _forget_side_action(self, action: SideActionEnum) -> None:
        self._completed_side_actions = {k: v for k, v in self._completed_side_actions.items() if k is not action}

    def _mark_side_action_committed(self, action: SideActionEnum, value: str) -> None:
        self._completed_side_actions = {**self._completed_side_actions, action: value}

    async def _cp_extract_callback_time(self, transcript: str) -> ExtractedCallback | None:
        try:
            async with asyncio.timeout(CALLBACK_EXTRACT_DEADLINE):
                result = await callback_extract_agent.run(
                    f"Расшифровка звонка:\n\n{transcript}",
                    deps=CallbackDeps(current_time=current_business_time()),
                )
        except Exception:
            logger.exception(f"{self._cp_label} - callback time extraction failed")
            return None
        if result.usage is not None:
            with contextlib.suppress(Exception):
                await CostService.record_chat_completion(
                    self.assistant_config.workspace_id,
                    self._cp_cost_call_id,
                    CostCategoryEnum.TIME_PARSING,
                    DEFAULT_AGENT_MODEL,
                    result.usage.input_tokens or 0,
                    result.usage.output_tokens or 0,
                    cached_tokens=result.usage.cache_read_tokens or 0,
                )
        return result.output

    async def _recover_if_recoverable_error(self, error: Any) -> bool:
        if not is_recoverable_provider_error(error):
            if is_transient_server_error(error):
                return await self._escalate_transient_provider_error(error)
            return False
        if recoverable_error_should_reprompt(error):
            attempted_file_search = self.turn.leak_guard.file_search_narrated
            self.turn.leak_guard.reset()
            kb_query = self._cp_kb_recovery_query(attempted_file_search)
            logger.warning(
                f"{self._cp_label} - unusable provider response (narrated_search={attempted_file_search} "
                f"kb_query={kb_query!r} turns={self._cp_caller_turns}): {error}"
            )
            if kb_query is None:
                self._empty_text_streak += 1
                if self._empty_text_streak >= LIMITS.EMPTY_TEXT_RECONNECT_THRESHOLD:
                    return await self._escalate_empty_text_loop(error)
                self._cp_compensate(CompensationEnum.EMPTY_TEXT_REPROMPT, f"streak={self._empty_text_streak}")
            await self._cp_apply_control_tail(
                self.state.waiting_for_initial_greeting,
                produced=False,
                kb_query=kb_query,
                verdict=TurnVerdictEnum.EMPTY,
                response_text="",
            )
            return True
        self._cp_compensate(CompensationEnum.PROVIDER_ERROR_SWALLOWED, f"error={str(error)[:200]!r}")
        return True

    async def _escalate_empty_text_loop(self, error: Any) -> bool:
        if not self._reconnect_budget_left(error, "empty-text loop"):
            return False
        self._cp_compensate(CompensationEnum.EMPTY_TEXT_RECONNECT, f"streak={self._empty_text_streak}")
        await self._request_reconnect()
        return True

    async def _escalate_transient_provider_error(self, error: Any) -> bool:
        if not self._reconnect_budget_left(error, "provider 5xx"):
            return False
        self._cp_compensate(CompensationEnum.PROVIDER_TRANSIENT_RECONNECT, f"error={str(error)[:120]!r}")
        await self._request_reconnect()
        return True

    def _reconnect_budget_left(self, error: Any, what: str) -> bool:
        if self._reconnect_count < LIMITS.MAX_CONSECUTIVE_RECONNECTS:
            return True
        logger.error(f"{self._cp_label} - {what} persists (reconnects={self._reconnect_count}) → ending: {error}")
        return False

    async def _request_reconnect(self) -> None:
        await self._cp_drain_side_actions()
        self._reconnect_requested = True

    def _cp_spoken_this_turn(self) -> str:
        for msg in reversed(self.state.messages):
            if msg.speaker == SpeakerEnum.ASSISTANT:
                return msg.content
            if msg.speaker == SpeakerEnum.CALLER:
                return ""
        return ""

    def _cp_pending_caller_text(self) -> str | None:
        for msg in reversed(self.state.messages):
            if msg.speaker == SpeakerEnum.CALLER:
                return msg.content
            if msg.speaker == SpeakerEnum.ASSISTANT:
                return None
        return None

    def _cp_last_caller_text(self) -> str | None:
        for msg in reversed(self.state.messages):
            if msg.speaker == SpeakerEnum.CALLER:
                return msg.content
        return None

    def _cp_last_assistant_text(self) -> str | None:
        for msg in reversed(self.state.messages):
            if msg.speaker == SpeakerEnum.ASSISTANT:
                return msg.content
        return None

    def _build_transcript_tail(self) -> str:
        tail = [m for m in self.state.messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]
        return "\n".join(
            f"{'Клиент' if m.speaker == SpeakerEnum.CALLER else 'Ассистент'}: {m.content}"
            for m in tail[-LIMITS.RECONNECT_SUMMARY_TURNS :]
        )

    def _build_reconnect_summary(self) -> str:
        return self._build_transcript_tail()

    def reconnect_system_message(self, base_system_message: str) -> str:
        summary = self._build_reconnect_summary()
        block = f"{RECONNECT_SUMMARY_PREAMBLE}\n{summary}" if summary else RECONNECT_SUMMARY_PREAMBLE
        return f"{base_system_message}\n\n{block}"

    def _launch_control_decision(self, messages: list[MessageInput]) -> None:
        last_caller = next((m.content for m in reversed(messages) if m.speaker == SpeakerEnum.CALLER), None)
        if last_caller is None:
            return
        prev = self._last_control_caller_msg
        new_utterance = not (prev and revises_transcript(prev, last_caller))
        self._last_control_caller_msg = last_caller
        if new_utterance:
            self._routed_this_utterance = False
        elif self._routed_this_utterance:
            logger.info(f"{self._cp_label} - skip control decision (already routed this utterance)")
            return
        if self._control_task is not None and not self._control_task.done():
            self._control_task.cancel()
        self._control_task = asyncio.create_task(self._run_control(messages, announced_handoff=False))

    async def _run_control(self, messages: list[MessageInput], announced_handoff: bool) -> ControlOutcome:
        outcome = await decide_action(
            messages,
            self.assistant_config.teammates,
            self.assistant_config.name,
            covered_zone(self.assistant_config.specialty, self.assistant_config.description),
            announced_handoff,
        )
        if outcome.usage is not None:
            with contextlib.suppress(Exception):
                await CostService.record_chat_completion(
                    self.assistant_config.workspace_id,
                    self._cp_cost_call_id,
                    CostCategoryEnum.CONTROL_PLANE,
                    DEFAULT_AGENT_MODEL,
                    outcome.usage.input_tokens or 0,
                    outcome.usage.output_tokens or 0,
                    cached_tokens=outcome.usage.cache_read_tokens or 0,
                )
        self._cp_note_control_health(outcome)
        return outcome

    def _cp_note_control_health(self, outcome: ControlOutcome) -> None:
        if not outcome.failed:
            self._cp_control_failures = 0
            return
        self._cp_control_failures += 1
        if self._cp_control_failures == CONTROL_OUTAGE_THRESHOLD:
            self._cp_compensate(CompensationEnum.CONTROL_PLANE_OUTAGE, f"consecutive={self._cp_control_failures}")
            logger.error(
                f"{self._cp_label} - control plane has failed {self._cp_control_failures} turns running: "
                "this call can no longer route, escalate or end by classifier"
            )

    async def _resolve_pending_control(self) -> ControlOutcome | None:
        if self._control_task is None:
            return None
        task, self._control_task = self._control_task, None
        outcome: ControlOutcome | None = None
        with contextlib.suppress(asyncio.CancelledError):
            outcome = await task
        return outcome

    def _cancel_pending_control(self) -> None:
        if self._control_task is not None and not self._control_task.done():
            self._control_task.cancel()
        self._control_task = None

    def _cancel_post_swap_fallback(self) -> None:
        if self._post_swap_fallback_task is not None and not self._post_swap_fallback_task.done():
            self._post_swap_fallback_task.cancel()

    def _cp_reset_pending_control(self) -> None:
        self._cancel_pending_control()
        self._cancel_post_swap_fallback()
        self._post_swap_fallback_task = None
        self._pending_post_swap_reply = False
        self._cp_settled_tool_generation = self._cp_tool_generation()
        self._last_control_caller_msg = None
        self._routed_this_utterance = False

    def _cp_spawn_control_tail(
        self,
        is_greeting: bool,
        produced: bool,
        kb_query: str | None,
        verdict: TurnVerdictEnum,
        response_text: str,
    ) -> None:
        if self._cp_tail_lock is None:
            self._cp_tail_lock = asyncio.Lock()
        self._cp_tail_task = asyncio.create_task(
            self._cp_run_control_tail(
                is_greeting,
                produced,
                kb_query,
                verdict,
                response_text,
            )
        )

    def _cp_spawn_denial_check(self, question: str, already_heard: str) -> None:
        if self._cp_tail_lock is None:
            self._cp_tail_lock = asyncio.Lock()
        self._cp_denial_task = asyncio.create_task(self._cp_run_denial_check(question, already_heard))

    async def _cp_run_denial_check(self, question: str, already_heard: str) -> None:
        async with self._cp_tail_lock:
            try:
                await self._cp_verify_denial(self.provider_ws, question, already_heard)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(f"{self._cp_label} - denial verification failed")

    async def _cp_run_control_tail(
        self,
        is_greeting: bool,
        produced: bool,
        kb_query: str | None,
        verdict: TurnVerdictEnum,
        response_text: str,
    ) -> None:
        async with self._cp_tail_lock:
            try:
                await self._cp_apply_control_tail(is_greeting, produced, kb_query, verdict, response_text)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(f"{self._cp_label} - control tail failed")

    async def _cp_await_tail(self) -> None:
        task = self._cp_tail_task
        if task is not None and not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def _cancel_control_tail(self) -> None:
        if self._cp_tail_task is not None and not self._cp_tail_task.done():
            self._cp_tail_task.cancel()
        self._cp_tail_task = None
        if self._cp_denial_task is not None and not self._cp_denial_task.done():
            self._cp_denial_task.cancel()
        self._cp_denial_task = None
        if self._cp_kb_answer_task is not None and not self._cp_kb_answer_task.done():
            self._cp_kb_answer_task.cancel()
        self._cp_kb_answer_task = None
        self._cp_kb_answer_key = None
        self._cp_drop_kb_speculation()

    def _cp_owe_the_remedy(self) -> None:
        self._cp_owed_since = self.clock.now()
        self._cp_remedy_attempted = False
        self._cp_correction_pending = True

    def _cp_settle_correction(self, out: Any, heard: bool, committable: str) -> None:
        if not self._cp_correction_pending:
            return
        self._cp_correction_pending = False
        self._cp_compensate(
            CompensationEnum.KB_CORRECTION_OUTCOME,
            f"heard={heard} narrated={out.narrated_search} denied={out.denied_the_knowledge_base()} "
            f"said={committable[:120]!r}",
        )

    def _cp_owe_the_caller(self) -> None:
        self._cp_owed_since = self.clock.now()
        self._cp_remedy_attempted = False
        self._cp_denial_checked = False
        self._cp_truncation_remedied = False
        self._cp_truncation_redelivered = False
        self._cp_truncated_answer = ""

    def _cp_response_debt_open(self, armed_at: float) -> bool:
        if self.turn.last_audio_out_monotonic > armed_at or self._cp_self_speech is not None:
            return False
        if self._cp_speech_in_flight:
            return False
        return not (self.state.finalized or self._cp_caller_speaking or self._cp_ending or self._cp_swap_settling)

    async def _cp_tick_input_channels(self) -> None:
        return None

    async def _cp_tick_response_debt(self) -> None:
        try:
            await self._cp_settle_response_debt()
            await self._cp_rescue_midstream_stall()
        except Exception:
            logger.exception(f"{self._cp_label} - response-debt tick failed")

    async def _cp_rescue_midstream_stall(self) -> None:
        turn = self.turn
        if not turn.response_in_flight or self._cp_owed_since or not turn.audio_forwarded:
            return
        if self._cp_caller_speaking or self._cp_ending or self._cp_swap_settling or self._cp_speech_in_flight:
            return
        if self.tool_runner.has_in_flight or self.state.finalized or self.provider_ws is None:
            return
        stalled_for = self.clock.now() - turn.last_provider_event_monotonic
        if stalled_for < TIMEOUTS.MIDSTREAM_STALL_DEADLINE:
            return
        spoken = self._cp_spoken_this_turn()
        self._cp_compensate(
            CompensationEnum.PROVIDER_MIDSTREAM_STALL,
            f"stalled_ms={int(stalled_for * 1000)} spoken_chars={len(spoken)}",
        )
        self._cp_continuation_expected = True
        turn.response_in_flight = False
        await self._cp_redrive_answer(self.provider_ws, midstream_continue_command(spoken), None)
        self._cp_owe_the_remedy()

    def _cp_debt_state(self, now: float, owed_since: float, quiet_since: float) -> str:
        fields = {
            "quiet_ms": int((now - quiet_since) * 1000),
            "owed_ms": int((now - owed_since) * 1000),
            "after": self.turn.last_provider_event_kind or "none",
            "in_flight": self.turn.response_in_flight,
            "greeting": self.state.waiting_for_initial_greeting,
            "tool": self.tool_runner.has_in_flight,
            "remedy_attempted": self._cp_remedy_attempted,
            "answered_turn": self._cp_answered_turn,
            "empty_streak": self._empty_text_streak,
            "reconnects": self._reconnect_count,
        }
        return " ".join(f"{key}={value}" for key, value in fields.items())

    async def _cp_settle_response_debt(self) -> None:
        owed_since = self._cp_owed_since
        if not owed_since:
            return
        ws = self.provider_ws
        if self.turn.last_audio_out_monotonic >= owed_since or self._cp_self_speech is not None:
            self._cp_owed_since = 0.0
            return
        if ws is None or self.state.finalized:
            self._cp_owed_since = 0.0
            return
        if self._cp_caller_speaking or self._cp_ending or self._cp_swap_settling or self._cp_speech_in_flight:
            return
        now = self.clock.now()
        if now - owed_since >= TIMEOUTS.DEAD_AIR_BUDGET and await self._cp_bridge_dead_air(ws):
            return
        quiet_since = max(owed_since, self.turn.last_provider_event_monotonic)
        if now - quiet_since < TIMEOUTS.PROVIDER_QUIET_DEADLINE:
            return
        logger.warning(f"{self._cp_label} - provider quiet: {self._cp_debt_state(now, owed_since, quiet_since)}")
        if self.state.waiting_for_initial_greeting:
            self._cp_compensate(CompensationEnum.GREETING_VAD_RESCUE, "greeting_owed_provider_quiet")
            await self._cp_arm_greeting_vad()
            self.state.waiting_for_initial_greeting = False
            return
        if self.tool_runner.has_in_flight:
            self._cp_compensate(CompensationEnum.RESPONSE_OWED, "tool_in_flight")
            self._cp_owed_since = 0.0
            await self._cp_bridge_the_wait(lambda: self.tool_runner.has_in_flight)
            return
        if not self._cp_remedy_attempted:
            self._cp_remedy_attempted = True
            if await self._cp_deliver_speculation(ws, self._cp_kb_prefetch_query, "provider_quiet"):
                return
            self._cp_compensate(CompensationEnum.RESPONSE_OWED, "first_remedy")
            await self._cp_redrive_answer(ws, dead_turn_recovery_command(), self._cp_pending_caller_text())
            return
        self._cp_owed_since = 0.0
        await self._cp_escalate_unresponsive_session()

    async def _cp_bridge_dead_air(self, ws: Any) -> bool:
        task = self._cp_kb_speculation
        if task is None or self._cp_kb_speculation_turn != self._cp_caller_turns or not task.done():
            return False
        return await self._cp_deliver_speculation(ws, self._cp_kb_prefetch_query, "dead_air")

    async def _cp_escalate_unresponsive_session(self) -> None:
        if self._reconnect_count < LIMITS.MAX_CONSECUTIVE_RECONNECTS:
            self._cp_compensate(CompensationEnum.RESPONSE_OWED_RECONNECT, "remedy_spent_still_owed")
            self._reconnect_requested = True
            with contextlib.suppress(Exception):
                await self.provider_ws.close()
            return
        logger.error(
            f"{self._cp_label} - session owes audio and will not answer "
            f"(reconnects={self._reconnect_count}) → apologise and end"
        )
        await self._cp_play_reengagement(PROVIDER_STALLED_LINE)
        await self._cp_apply_end()

    async def _cp_apply_control_tail(
        self,
        is_greeting: bool,
        produced: bool,
        kb_query: str | None,
        verdict: TurnVerdictEnum,
        response_text: str,
    ) -> None:
        if self.state.monitoring:
            return
        if produced:
            self._empty_text_streak = 0
            self._reconnect_count = 0
        decision = await self._resolve_pending_control()
        control_acted = decision is not None and decision.acted
        acted_side = False
        for action in decision.actions if decision is not None else []:
            if not self.state.finalized:
                acted_side = await self._cp_dispatch_side_action(action, decision) or acted_side
        if decision is not None and not self.state.finalized and not self._cp_ending:
            await self._apply_control_decision(decision)
        control_acted = await self._cp_recheck_announced_handoff(control_acted)
        await self._maybe_recover_dead_turn(
            is_greeting,
            produced,
            control_acted,
            kb_query,
            verdict,
            response_text,
            side_acted=acted_side,
        )

    async def _cp_recheck_announced_handoff(self, control_acted: bool) -> bool:
        if control_acted or self._routed_this_utterance or not self.assistant_config.teammates:
            return control_acted
        if self.state.finalized or self._cp_ending or self.state.monitoring:
            return control_acted
        spoken = self._cp_spoken_this_turn().strip()
        if not spoken or not HANDOFF_ANNOUNCE_PATTERN.search(spoken):
            return control_acted
        messages = list(self.state.messages)
        if not messages or messages[-1].content != spoken:
            messages.append(MessageInput(speaker=SpeakerEnum.ASSISTANT, content=spoken))
        recheck = await self._run_control(messages, announced_handoff=True)
        self._cp_compensate(CompensationEnum.ROUTE_ANNOUNCE_RECHECK, f"action={recheck.action}")
        if not recheck.acted:
            self._cp_compensate(CompensationEnum.ROUTE_ANNOUNCED_NOT_EXECUTED, f"spoken={spoken[:60]!r}")
            return control_acted
        if not self.state.finalized and not self._cp_ending:
            await self._apply_control_decision(recheck)
            return True
        return control_acted

    async def _cp_drain_side_actions(self) -> None:
        decision = await self._resolve_pending_control()
        for action in decision.actions if decision is not None else []:
            if not self.state.finalized:
                await self._cp_dispatch_side_action(action, decision)

    async def _cp_dispatch_side_action(self, action: SideActionEnum, decision: ControlOutcome) -> bool:
        if action is SideActionEnum.SCHEDULE_CALLBACK:
            return await self._cp_schedule_callback()
        if action is SideActionEnum.SEND_DTMF:
            return await self._cp_execute_send_dtmf(decision.dtmf_digits)
        if action is SideActionEnum.CANCEL_CALLBACK:
            return await self._cp_cancel_callback()
        if action is SideActionEnum.OPT_OUT:
            return await self._cp_opt_out()
        return False

    async def _cp_cancel_callback(self) -> bool:
        if self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is None:
            logger.info(f"{self._cp_label} - cancel_callback with nothing booked; not confirming an imaginary cancel")
            return False
        if not await self._cp_drop_callback():
            return await self._cp_play_reengagement(CALLBACK_CANCEL_FAILED_LINE)
        self._forget_side_action(SideActionEnum.SCHEDULE_CALLBACK)
        self._cp_compensate(CompensationEnum.CALLBACK_CANCELLED, f"turn={self._cp_caller_turns}")
        logger.info(f"{self._cp_label} - caller cancelled the callback → row dropped")
        spoken = await self._cp_play_reengagement(self._cp_spoken_line(SpokenLineEnum.CALLBACK_CANCELLED))
        if self.provider_ws is not None:
            await self._cp_inject_context(self.provider_ws, f"{WHISPER_PREFIX} {CALLBACK_CANCELLED_WHISPER}")
        return spoken

    async def _cp_opt_out(self) -> bool:
        number = self._cp_caller_number
        key = number or "web"
        if self._side_action_committed(SideActionEnum.OPT_OUT, key):
            return False
        if number:
            await record_opt_out(
                self.assistant_config.workspace_id,
                number,
                self._cp_cost_call_id,
                OPT_OUT_REASON_CALLER_REQUEST,
            )
        if self._side_action_committed(SideActionEnum.OPT_OUT, key):
            return False
        self._mark_side_action_committed(SideActionEnum.OPT_OUT, key)
        self._cp_compensate(CompensationEnum.OPT_OUT, f"number={'known' if number else 'unknown'}")
        logger.info(f"{self._cp_label} - caller opted out of further calls → confirm + end")
        spoken = SpokenLineEnum.OPT_OUT_CONFIRM if number else SpokenLineEnum.OPT_OUT_ACKNOWLEDGED
        await self._cp_play_reengagement(self._cp_spoken_line(spoken))
        await self._cp_apply_end()
        return True

    async def _cp_execute_send_dtmf(self, digits: str) -> bool:
        if not DTMF_DIGITS_PATTERN.fullmatch(digits):
            logger.warning(f"{self._cp_label} - send_dtmf rejected digits {digits!r}")
            return False
        if not await self._cp_send_dtmf_tones(digits):
            return False
        await self._cp_commit_injected_line(DTMF_SENT_NOTE.format(digits=digits))
        return True

    async def _apply_control_decision(self, decision: ControlOutcome) -> None:
        if decision.action == ControlAction.ROUTE and decision.target is not None:
            await self._apply_route(decision.target, decision.reason, decision.confidence)
        elif decision.action == ControlAction.END:
            await self._apply_end_decision()
        elif decision.action == ControlAction.ESCALATE:
            await self._apply_escalate_decision()

    async def _cp_line_survived(self, text: str) -> bool:
        turns_before = self._cp_caller_turns
        lapsed_before = self._cp_orphan_until
        played = await self._cp_play_reengagement(text)
        return await self._cp_floor_stayed_ours(turns_before, lapsed_before, played)

    async def _cp_nothing_followed_our_goodbye(self) -> bool:
        return await self._cp_floor_stayed_ours(self._cp_caller_turns, self._cp_orphan_until, True)

    async def _cp_floor_stayed_ours(self, turns_before: int, lapsed_before: float, played: bool) -> bool:
        deadline = self.clock.now() + TIMEOUTS.ACTION_GRACE
        while True:
            if self._cp_caller_turns != turns_before:
                return False
            spoke_over_this_line = self._cp_owns_caller_turns and (
                self.caller_turn.provisional_pending or self._cp_orphan_until > lapsed_before
            )
            unresolved = self._cp_caller_voice_active or spoke_over_this_line
            if not played:
                return not unresolved
            if self.clock.now() >= deadline and not unresolved:
                return True
            if self.clock.now() >= deadline + MANUAL_PROVISIONAL_WAIT_MS / 1000:
                return not unresolved
            await self.clock.wait(TIMEOUTS.SILENCE_CHECK_INTERVAL)

    async def _apply_end_decision(self) -> None:
        if self.state.finalized or self._cp_ending:
            return
        if self._cp_caller_voice_active:
            logger.info(f"{self._cp_label} - deferred END (caller mid-utterance)")
            return
        logger.info(f"{self._cp_label} - CONTROL END → goodbye + hangup")
        if self.provider_ws is not None:
            if self.state.last_response_heard:
                survived = await self._cp_nothing_followed_our_goodbye()
            else:
                survived = await self._cp_line_survived(self._cp_spoken_line(SpokenLineEnum.GOODBYE))
            if not survived:
                self._cp_compensate(CompensationEnum.END_CANCELLED_BY_CALLER, f"turn={self._cp_caller_turns}")
                logger.info(f"{self._cp_label} - END cancelled: the caller spoke after the goodbye")
                return
        await self._cp_apply_end()

    async def _apply_escalate_decision(self) -> None:
        if self.state.finalized or self._cp_ending:
            return
        if self._cp_caller_voice_active:
            logger.info(f"{self._cp_label} - deferred ESCALATE (caller mid-utterance)")
            return
        if not self._cp_can_escalate:
            logger.warning(f"{self._cp_label} - ESCALATE requested but this leg cannot transfer; staying")
            await self._cp_play_reengagement(ESCALATE_UNAVAILABLE_LINE)
            return
        logger.info(f"{self._cp_label} - CONTROL ESCALATE → announce + transfer")
        if self.provider_ws is not None and not await self._cp_line_survived(ESCALATE_LINE):
            self._cp_compensate(CompensationEnum.ESCALATE_CANCELLED_BY_CALLER, f"turn={self._cp_caller_turns}")
            logger.info(f"{self._cp_label} - ESCALATE cancelled: the caller spoke over the announcement")
            return
        await self._cp_apply_escalate()

    async def _apply_route(
        self,
        teammate: TeammateRef,
        reason: str | None = None,
        confidence: float | None = None,
    ) -> None:
        if self._cp_caller_voice_active:
            logger.info(f"{self._cp_label} - skipped route to {teammate.name} (caller mid-utterance)")
            return
        if self.transfer_count >= LIMITS.MAX_TRANSFERS_PER_CALL:
            logger.warning(f"{self._cp_label} - ROUTE refused: transfer cap ({LIMITS.MAX_TRANSFERS_PER_CALL}) reached")
            await self._cp_play_reengagement(ROUTE_UNAVAILABLE_LINE)
            return
        async with db_context() as db:
            target_config = await CallService(db).load_assistant_config(
                teammate.assistant_id,
                self.assistant_config.workspace_id,
            )
        if target_config is None or target_config.team_id != self.assistant_config.team_id:
            logger.warning(f"{self._cp_label} - ROUTE refused: {teammate.name} is not on this team")
            await self._cp_play_reengagement(ROUTE_UNAVAILABLE_LINE)
            return
        self._cp_on_caller_turn()
        await asyncio.gather(self._cp_supersede_playback(), self._cp_prewarm_tools(target_config))
        self.clock.release_audible()
        await self._cp_swap(target_config, reason, confidence)
        self._cp_drop_kb_prefetch()
        self._cp_drop_tool_prefetch()
        self.transfer_count += 1
        self._routed_this_utterance = True
        logger.info(f"{self._cp_label} - *** CONTROL ROUTE -> {target_config.name} ***")
        self._pending_post_swap_reply = self.provider_ws is not None and not self._cp_caller_voice_active
        if not self._pending_post_swap_reply:
            logger.info(f"{self._cp_label} - skipped post-swap response.create (caller speaking)")
        if self._post_swap_fallback_task is not None and not self._post_swap_fallback_task.done():
            self._post_swap_fallback_task.cancel()
        self._post_swap_fallback_task = asyncio.create_task(self._post_swap_reply_fallback())

    async def _post_swap_reply_fallback(self) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await self.clock.wait(TIMEOUTS.SESSION_UPDATED_ACK)
            if self._pending_post_swap_reply:
                self._cp_compensate(CompensationEnum.POST_SWAP_REPLY_FALLBACK, "specialist_silent_after_swap")
            await self._cp_fire_pending_post_swap_reply()

    async def _cp_fire_pending_post_swap_reply(self) -> None:
        self._cp_settled_tool_generation = self._cp_tool_generation()
        task = self._post_swap_fallback_task
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        if not self._pending_post_swap_reply:
            return
        self._pending_post_swap_reply = False
        if not self._reflex_session_live or self._cp_caller_speaking:
            return
        await self.provider_ws.send(orjson.dumps({"type": "response.create"}).decode())
