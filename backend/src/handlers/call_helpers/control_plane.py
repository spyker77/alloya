import asyncio
import contextlib
import logging
import re
import time
from abc import ABC, abstractmethod
from collections import Counter, deque
from collections.abc import Callable, Coroutine, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Any, assert_never
from uuid import uuid4
from zoneinfo import ZoneInfo

import orjson
from pydantic_ai.usage import RunUsage

from src.ai.agents.callback_extract_agent import (
    CallbackDeps,
    ExtractedCallback,
    callback_extract_agent,
    callback_output_valid,
    callback_prompt,
)
from src.ai.agents.control_agent import CallerIntentEnum, ControlAction, SideActionEnum
from src.ai.agents.kb_answer_agent import KbAnswerKindEnum, kb_answer_agent
from src.ai.agents.tool_intent_agent import ToolIntentDeps, tool_intent_agent, tool_intent_prompt
from src.ai.control import (
    CONTROL_TIMEOUT,
    ControlOutcome,
    IntentOutcome,
    caller_finished,
    decide_action,
    decide_intent,
    decide_route,
    with_caller_intent,
)
from src.ai.grounding import digits_the_caller_said, kb_answer_claims_action
from src.ai.models import (
    DEFAULT_AGENT_MODEL,
    MODEL_REGISTRY,
    REALTIME_TO_CHAT_MODEL,
    STREAMING_STT_MODEL,
    SYNTHESIS_MODEL,
    Unit,
    stt_billed_seconds,
    synthesis_requests,
)
from src.ai.prompt_assembler import (
    HANDOFF_ANNOUNCE_PATTERN,
    HANDOFF_RECHECK_PATTERN,
    KB_CLARIFICATION_PATTERN,
    KB_FACT_DENIAL_PATTERN,
    RU_MONTHS,
    RU_WEEKDAYS_ACC,
    build_opening_prompt,
    build_session_instructions,
    kb_synth_instructions,
)
from src.ai.tool_call_parsing import (
    contains_realtime_tool_leak,
    contains_spoken_json_object,
    contains_tool_result_tag,
    has_speakable_content,
)
from src.config import CONFIG
from src.enums.assistant import EndpointReasonEnum, VadEngineEnum
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import (
    CallbackDestinationEnum,
    CallbackRequestEnum,
    CallDirectionEnum,
    MessageKindEnum,
    SpeakerEnum,
    TurnPlacementEnum,
)
from src.handlers.call_helpers.caller_replay import CallerReplay, ReplaySettlement, frame_seconds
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
    ProvisionalTurnLapsed,
    ReplyKindEnum,
    RequestReply,
    ResetCallerVoiceSource,
    ScoreEndpoint,
    StopSelfSpeech,
    YieldOwnSpeech,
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
    REALTIME_WS,
    TIMEOUTS,
)
from src.handlers.call_helpers.conversation_context import (
    AnchoredItems,
    ConversationContext,
    ConversationParticipant,
    SpokenAttribution,
)
from src.handlers.call_helpers.endpointer import score_caller_window
from src.handlers.call_helpers.lines import (
    ASIDE_CHECK_LINE,
    CALLBACK_CANCEL_FAILED_LINE,
    CALLBACK_CONFIRM_DICTATED_PREFIX,
    CALLBACK_CONFIRM_PREFIX,
    CALLBACK_FILLER_LINE,
    CALLBACK_INELIGIBLE_LINE,
    CALLBACK_MOVED_DICTATED_PREFIX,
    CALLBACK_MOVED_PREFIX,
    CALLBACK_SOON_WORDING,
    CALLBACK_TIME_LINE,
    CALLBACK_UNAVAILABLE_LINE,
    CALLBACK_WITHDRAWN_LINE,
    CALLER_REPEAT_LINE,
    ESCALATE_LINE,
    ESCALATE_UNAVAILABLE_LINE,
    HOLD_REASSURE_LINE,
    IDLE_REENGAGE_LINE,
    PROVIDER_STALLED_LINE,
    RECONNECT_BRIDGE_LINE,
    RESTATE_AFTER_CUT_PREFIX,
    ROUTE_ANNOUNCEMENT_LINE,
    ROUTE_UNAVAILABLE_LINE,
    TOOL_FILLER_LINES,
    SpokenLineEnum,
    spoken_line,
)
from src.handlers.call_helpers.messages import (
    CallerTranscription,
    MessageBuilder,
    MessageInput,
    echoes_our_words,
    is_meaningful_transcript,
    is_self_echo,
    last_caller_sequence,
    speech_text,
)
from src.handlers.call_helpers.metrics import (
    record_caller_resumed,
    record_caller_turn,
    record_endpoint_score,
    record_turn,
)
from src.handlers.call_helpers.provider import (
    CONTEXT_PREFIX,
    DIRECTIVE_ITEM_PREFIX,
    WHISPER_PREFIX,
    StandingWhisper,
    connect_realtime_ws,
    context_item,
    directive_item,
    is_recoverable_provider_error,
    is_transient_server_error,
    provider_event,
    recoverable_error_should_reprompt,
    replayed_conversation,
    send_tool_response,
    trigger_response,
    withdraw_directive,
)
from src.handlers.call_helpers.readback import (
    CALLBACK_NOT_BOOKED_PREFIX,
    CALLBACK_NOT_MOVED_PREFIX,
    callback_confirmation_line,
    callback_readback_whisper,
    offered_tool,
    readback_whisper,
    reads_back_callback_exactly,
)
from src.handlers.call_helpers.realtime_provider import RealtimeProvider, get_voice_provider
from src.handlers.call_helpers.response_debt import (
    QUIET_ACTIONS,
    CompletionActionEnum,
    CompletionContext,
    ResponseDebt,
    TickActionEnum,
    TickContext,
    TruncationActionEnum,
    quiet_since,
)
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum, ReplyRequestOrigin, ResponseCompletion
from src.handlers.call_helpers.response_output import (
    ResponseOrigin,
    ResponsePurposeEnum,
    TurnVerdictEnum,
    control_reply_command,
    dead_turn_recovery_command,
    endpoint_uncertain_command,
    extract_file_citations,
    extract_response_text,
    kb_dead_turn_recovery_command,
    kb_grounded_recovery_command,
    midstream_continue_command,
    process_response_output,
    route_recovery_command,
    tool_grounded_recovery_command,
    visible_response_text,
)
from src.handlers.call_helpers.speech_playback import (
    MAX_CONCURRENT_RECOVERIES,
    MAX_RECOVERY_AUDIO_SECONDS,
    MIN_RECOVERY_AUDIO_SECONDS,
    SpeechPlayback,
)
from src.handlers.call_helpers.state import ConversationState, HeardSourceEnum, settled_result
from src.handlers.call_helpers.tool_dispatch import TOOL_WORK_LIMIT_MESSAGE, ToolDispatcher
from src.handlers.call_helpers.tool_runner import ToolCallRunner
from src.handlers.call_helpers.turn_engine import (
    PATIENCE_HOLD_MS,
    PATIENCE_RELEASE_SLACK_SECONDS,
    PCM16_BYTES_PER_SAMPLE,
    RECENT_PROVIDER_EVENTS,
    CommitText,
    ForwardAudio,
    Intent,
    TruncateResponse,
    TurnEngine,
    send_truncate,
)
from src.handlers.call_helpers.turn_tape import TurnStageEnum, TurnTape
from src.infrastructure.db import db_context
from src.infrastructure.speechkit import (
    ANSWER_PART_GAP_MS,
    SPOKEN_LINES,
    TTS_ANSWER_TIMEOUT_SECONDS,
    TTS_INJECTED_TIMEOUT_SECONDS,
    SpokenLineKey,
    SynthesizedSpeech,
    join_speech,
    speech_text_through,
    synthesize_timed_line,
)
from src.infrastructure.transcription import transcribe_clip
from src.integrations.base import IntegrationOutcome
from src.schemas.call import AssistantConfig, TeammateRef, covered_zone
from src.services.billing import can_workspace_make_calls
from src.services.call import CallService
from src.services.cost_tracking import CostService
from src.services.do_not_call import OPT_OUT_REASON_CALLER_REQUEST, record_opt_out
from src.services.knowledge import KnowledgeService
from src.services.knowledge_backends import KbAnswer, KbAnswerProgress, clean_spoken_kb_answer, get_knowledge_backend
from src.utils.phone import dictated_form, extracted_callback_number
from src.utils.time_utils import current_business_time, parse_local_future_iso, utcnow

logger = logging.getLogger(__name__)

CALLBACK_SOON_LEAD_MINUTES = 15
CALLBACK_ASAP_LEAD_MINUTES = 5
CALLBACK_CANCELLED_WHISPER = (
    "перезвон отменён по просьбе собеседника — забудь про ранее назначенное время и больше не подтверждай его."
)
CALLBACK_WITHDRAWN_WHISPER = (
    "собеседник отозвал просьбу о перезвоне. Звонок не назначался; больше не уточняй и не подтверждай его."
)
CALLBACK_DONE_WHISPER = (
    "обратный звонок уже оформлен ({when}). НЕ спрашивай время и номер "
    "повторно и не обещай оформить ещё раз — просто продолжай разговор или попрощайся."
)
CALLBACK_ASAP_KEY = "asap"
CALLBACK_FAILED_WHISPER = (
    "обратный звонок НЕ оформлен. Не обещай перезвонить и не говори, что звонок назначен — этого не "
    "произошло. Если он всё ещё ждёт перезвона, спроси недостающее (дату, время или номер) и дождись ответа."
)
CALLBACK_MOVE_TIME_WHISPER = (
    f"{CALLBACK_NOT_MOVED_PREFIX} Прежний перезвон в силе. Если собеседник хочет его перенести, спроси новые "
    "дату и время и дождись ответа."
)
CALLBACK_UNVERIFIED_WHISPER = (
    "обратный звонок пока НЕ оформлен. Не говори собеседнику, что звонок назначен или оформлен: об этом скажет система."
)
CALLBACK_INELIGIBLE_WHISPER = (
    "перезвон сейчас недоступен, и оформить его нельзя. Не спрашивай дату, время или номер и не обещай "
    "перезвонить — предложи помочь чем-то другим прямо сейчас."
)
CALLBACK_TOLD_SUFFIX = (
    " Собеседнику это уже сказано вслух. Не повторяй это сообщение без его просьбы."
    " Если в его реплике был ещё вопрос, ответь на него."
)
CALLBACK_NOT_TOLD_SUFFIX = " Собеседнику об этом ещё НЕ сказали — скажи."


def callback_transcript(messages: Sequence[MessageInput]) -> tuple[MessageInput, ...]:
    return tuple(
        message
        for message in messages
        if message.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT) and message.kind is MessageKindEnum.SPEECH
    )


def callback_scheduled_line(when: datetime, now: datetime, dictated_number: bool, rescheduling: bool) -> str:
    if rescheduling:
        prefix = CALLBACK_MOVED_DICTATED_PREFIX if dictated_number else CALLBACK_MOVED_PREFIX
    else:
        prefix = CALLBACK_CONFIRM_DICTATED_PREFIX if dictated_number else CALLBACK_CONFIRM_PREFIX
    if timedelta(0) <= when - now <= timedelta(minutes=CALLBACK_SOON_LEAD_MINUTES):
        return f"{prefix}{CALLBACK_SOON_WORDING}."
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
KB_VERDICT_DEADLINE = 2.0
CLIP_RESUME_WINDOW_S = 8.0
CLIP_RESUME_LIMIT = 2
ASIDE_CHECK_DELAY_S = 2.5
WORDS_WAIT_MS = 1000
CALLER_REPLAY_SECONDS = 30.0
VERDICT_WAIT_MS = 1500
MAX_SPOKEN_CHARS_PER_SECOND = 30
TRANSCRIPT_CHARS_SLACK = 6
TOOL_SELECTION_DEADLINE = 6.0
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


@dataclass(frozen=True)
class KbAnswerContext:
    config: AssistantConfig
    store_id: str
    history: str
    query: str


@dataclass(frozen=True)
class CallbackTerms:
    callback_dt: datetime
    asap: bool
    target_number: str | None
    committed_key: str


class CallbackGapEnum(StrEnum):
    NO_TIME = "no_time"
    NO_NUMBER = "no_number"


class CallbackConsentEnum(StrEnum):
    CLASSIFIED = "classified"
    EXTRACTED = "extracted"


class CallbackBookingEnum(StrEnum):
    BOOKED = "booked"
    MOVED = "moved"
    SKIPPED = "skipped"
    FAILED = "failed"


class CallbackDeliveryEnum(StrEnum):
    PENDING = "pending"
    PLAYING = "playing"
    HEARD = "heard"


class CallbackCancelEnum(StrEnum):
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(frozen=True)
class FirstPart:
    text: str
    speech: SynthesizedSpeech
    verdict: asyncio.Task[bool]


@dataclass(frozen=True)
class KbGeneration:
    answer: KbAnswer
    generation_ms: int
    verdict: asyncio.Task[bool]
    first_part: FirstPart | None

    def split(self) -> tuple[SynthesizedSpeech | None, str]:
        text = self.answer.text or ""
        if self.first_part is None or not text.startswith(self.first_part.text):
            return None, text
        return self.first_part.speech, text[len(self.first_part.text) :].strip()


@dataclass(frozen=True)
class PreparedAnswer:
    generated: KbGeneration
    first: SynthesizedSpeech
    rest: SynthesizedSpeech | None

    @property
    def text(self) -> str:
        return self.generated.answer.text or ""

    @property
    def verdict(self) -> asyncio.Task[bool]:
        return self.generated.verdict

    def whole(self, sample_rate: int) -> SynthesizedSpeech:
        if self.rest is None:
            return self.first
        return join_speech(self.first, self.rest, sample_rate, ANSWER_PART_GAP_MS)


@dataclass(frozen=True)
class AnswerStart:
    first: FirstPart
    completion: asyncio.Task[PreparedAnswer | None]

    @property
    def verdict(self) -> asyncio.Task[bool]:
        return self.first.verdict


Playable = PreparedAnswer | AnswerStart


def assemble_answer(
    generated: KbGeneration,
    part: SynthesizedSpeech | None,
    pcm: SynthesizedSpeech | None,
) -> PreparedAnswer | None:
    if pcm is None:
        return None
    return PreparedAnswer(generated, pcm, None) if part is None else PreparedAnswer(generated, part, pcm)


@dataclass(frozen=True)
class AnswerContinuation:
    text: str
    rest: SynthesizedSpeech | None


class WordlessReasonEnum(StrEnum):
    EMPTY = "empty_transcript"
    JUNK = "junk_transcript"
    MISSING = "no_transcript"
    PHANTOM = "phantom_transcript"
    SELF_ECHO = "self_echo"


class ProvisionalReplyEnum(StrEnum):
    NONE = "none"
    REQUESTED = "requested"
    RETRACTED = "retracted"


def transcript_outruns_forwarded_speech(text: str, forwarded_ms: float | None) -> bool:
    if forwarded_ms is None:
        return False
    return len(text.strip()) > forwarded_ms / 1000 * MAX_SPOKEN_CHARS_PER_SECOND + TRANSCRIPT_CHARS_SLACK


@dataclass(frozen=True)
class CallbackConfirmationAsk:
    caller_turn: int
    request_sequence: int
    terms: CallbackTerms
    notes: str | None
    spoken: dict[str, str]


@dataclass(frozen=True)
class CallbackReadback:
    terms: CallbackTerms
    notes: str | None
    after_sequence: int
    line: str


@dataclass
class CallbackResultNotice:
    receipt: str
    line: str
    whisper: str
    delivery: CallbackDeliveryEnum


@dataclass(frozen=True)
class CutClip:
    speech: SynthesizedSpeech
    text: str
    played_ms: int
    source: HeardSourceEnum
    origin: ResponseOrigin
    cut_at: float
    resumes: int


@dataclass(frozen=True)
class KbAnswerStream:
    first_part: asyncio.Future[FirstPart | None]
    generation: asyncio.Task[KbGeneration | None]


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
    _cp_debt: ResponseDebt | None = None
    _cp_tape: TurnTape | None = None
    _routed_this_utterance: bool = False
    _idle_reengaged: bool = False
    caller_turn: CallerTurnEngine | None = None
    _caller_side_tasks: dict[asyncio.Task, None] | None = None
    _cp_pending_reply: ReplyRequestOrigin | None = None
    _cp_sent_reply: tuple[Any, ReplyRequestOrigin] | None = None
    _cp_open_directives: list[tuple[Any, str]] | None = None
    _cp_send_lock: asyncio.Lock | None = None
    _caller_turn_lock: asyncio.Lock | None = None
    _cp_session_ws: Any = None
    _cp_turn_detection_armed: bool = False
    _cp_armed_turn_detection: dict | None = None
    _cp_provider_vad_forced: bool = False
    _cp_self_speech: str | None = None
    _cp_echo_reference: tuple[str, float] | None = None
    _cp_reply_text: str = ""
    _cp_route_repaired_turn: int = -1
    _cp_route_notice_origin: ResponseOrigin | None = None
    _cp_route_preparing_turn: int | None = None
    _cp_route_preparation: asyncio.Task[Any] | None = None
    _cp_reply_reference: tuple[str, float] | None = None
    _cp_orphan_until: float = 0.0
    _cp_hold_until: float = 0.0
    _cp_hold_granted: bool = False
    _cp_caller_intent: CallerIntentEnum = CallerIntentEnum.UNKNOWN
    _cp_speech_in_flight: int = 0
    _cp_self_speech_aborted: bool = False
    _cp_cut_clip: CutClip | None = None
    _cp_aside_checked: bool = False
    _cp_aside_check_task: asyncio.Task | None = None
    _cp_words_owed: bool = False
    _cp_open_span_forwarded_ms: float = 0.0
    _cp_last_accepted_turn: int = -1
    _cp_last_accepted_answered: bool = False
    _cp_owed_before_onset: bool = False
    _cp_onset_outran_words: bool = False
    _cp_reply_awaits_words: bool = False
    _cp_provisional_reply: ProvisionalReplyEnum = ProvisionalReplyEnum.NONE
    _cp_session_suspended: bool = False
    _cp_caller_replay: CallerReplay | None = None
    _cp_reply_after_resume: RequestReply | None = None
    _intent_task: asyncio.Task[IntentOutcome] | None = None
    _cp_inference_tasks: set[asyncio.Task] | None = None
    _verdict_wait_task: asyncio.Task | None = None
    _cp_verdict_turn: int = -1
    _words_task: asyncio.Task[Any] | None = None
    _cp_recent_sends: deque[tuple[str, float]] | None = None
    _cp_greeting_vad_armed: bool = False
    _cp_caller_turns: int = 0
    _cp_control_turn: int = -1
    _cp_verdict_applied_turn: int = -1
    _cp_off_band_turn: int = -1
    _cp_turn_settled_by: ResponseOrigin | None = None
    _cp_kb_prefetch_turn: int = -1
    _cp_warmed_lines_config: AssistantConfig | None = None
    _cp_kb_speculation_key: tuple[Any, int, int, str] | None = None
    _cp_callback_attempt_sequence: int | None = None
    _cp_callback_ineligible: bool = False
    _cp_confirmed_callback_number: str | None = None
    _cp_playback_lock: asyncio.Lock | None = None
    _cp_provider_task: asyncio.Task[None] | None = None
    _cp_playback_generation: int = 0
    _cp_injected_playback: SpeechPlayback | None = None
    _cp_playback_followup: asyncio.Task[Any] | None = None
    _completed_side_actions: Mapping[SideActionEnum, str] = MappingProxyType({})
    _cp_callback_request_sequence: int | None = None
    _cp_callback_lock: asyncio.Lock | None = None
    _cp_callback_booking: asyncio.Task[CallbackBookingEnum] | None = None
    _cp_callback_booked_sequence: int | None = None
    _cp_callback_confirmation_ask: CallbackConfirmationAsk | None = None
    _cp_callback_ask_redriven: CallbackConfirmationAsk | None = None
    _cp_callback_readback: CallbackReadback | None = None
    _cp_callback_result_notice: CallbackResultNotice | None = None
    _cp_standing_whispers: list[StandingWhisper] | None = None
    _pending_post_swap_reply: bool = False
    _post_swap_fallback_task: asyncio.Task[Any] | None = None
    _cp_settled_tool_generation: int = 0
    _cp_resumed_after_cap: bool = False
    _cp_cap_cut_pending: bool = False
    _cp_cap_fragment: str = ""
    _cp_transcription: CallerTranscription | None = None
    _cp_uncertain_transcript_turn: int = -1
    _cp_control_failures: int = 0
    _reconnect_requested: bool = False
    _cp_recovery_lock: asyncio.Lock | None = None
    _cp_session_acked: asyncio.Event | None = None
    _cp_tool_prefetch: asyncio.Task[Any] | None = None
    _cp_denial_task: asyncio.Task | None = None
    _cp_response_turn: int = 0
    _cp_response_origins: dict[str | None, ResponseOrigin] | None = None
    _cp_retired_playback: list[ResponseOrigin] | None = None
    _cp_answer_origin: ResponseOrigin | None = None
    _cp_active_response_id: str | None = None
    _cp_contaminated_ws: Any = None
    _cp_compensations: Counter | None = None
    _cp_kb_prefetch: asyncio.Task | None = None
    _cp_kb_prefetch_query: str = ""
    _cp_kb_speculation: asyncio.Task | None = None
    _cp_kb_first_part: asyncio.Future[FirstPart | None] | None = None
    _cp_kb_streaming_turn: int = -1
    _cp_kb_recovery_key: tuple[int, int] | None = None
    _cp_kb_recoveries: Counter[tuple[int, int]] | None = None
    _cp_kb_answer_key: tuple[Any, int, int] | None = None
    _cp_kb_answer_task: asyncio.Task[bool] | None = None
    _cp_kb_recovery_task: asyncio.Task[None] | None = None
    _cp_supports_dtmf: bool = False
    _cp_cost_tasks: set[asyncio.Task] | None = None
    _cp_history_tasks: set[asyncio.Task] | None = None
    _cp_recoveries_in_flight: int = 0
    _cp_context: ConversationContext | None = None

    def _cp_conversation_context(self) -> ConversationContext:
        if self._cp_context is None:
            self._cp_context = ConversationContext()
        return self._cp_context

    @property
    @abstractmethod
    def _cp_conversation_cost_category(self) -> CostCategoryEnum: ...

    def _cp_reply_request_origin(self) -> ReplyRequestOrigin:
        return ReplyRequestOrigin(self._cp_tool_generation(), self._cp_caller_turns)

    def _cp_turn_settled(self) -> bool:
        return self.debt.answered_turn == self._cp_caller_turns

    def _cp_composed_reply_is_current(self, response_id: str) -> bool:
        origin = (self._cp_response_origins or {}).get(response_id)
        return origin is not None and self._cp_response_origin_is_current(origin)

    async def _cp_admit_composed_reply(self, response_id: str, settled_at_request: bool) -> bool:
        return (
            self._cp_composed_reply_is_current(response_id)
            and not self.turn.condemn_response
            and (settled_at_request or not self._cp_turn_settled())
        )

    async def _cp_composed_route(self, response_id: str) -> ControlOutcome | None:
        if (
            not self.assistant_config.teammates
            or self._routed_this_utterance
            or self.state.waiting_for_initial_greeting
        ):
            return None
        while self._cp_composed_reply_is_current(response_id):
            task = self._control_task
            if task is None or self._cp_control_turn != self._cp_caller_turns:
                raise RuntimeError("A team reply requires current caller selection")
            try:
                outcome = await asyncio.shield(task)
            except asyncio.CancelledError:
                if task is self._control_task or asyncio.current_task().cancelling():
                    raise
                continue
            if task is not self._control_task:
                continue
            if not self._cp_composed_reply_is_current(response_id):
                return None
            if outcome.failed:
                raise RuntimeError("Team selection failed")
            if outcome.action is not ControlAction.ROUTE or outcome.intent in (
                CallerIntentEnum.HOLD,
                CallerIntentEnum.ASIDE,
            ):
                return None
            return ControlOutcome(ControlAction.ROUTE, outcome.target, None, intent=outcome.intent)
        return None

    def _cp_composed_context(self, generation: int, anchored: Sequence[AnchoredItems]) -> list[dict]:
        return self._cp_conversation_context().project(
            self.state.messages,
            [whisper for whisper in self._cp_standing_whispers or [] if whisper.caller_turn == self._cp_caller_turns],
            generation,
            anchored,
        )

    async def _cp_composed_evidence(self) -> tuple[str, str] | None:
        query = self._cp_caller_question()
        if not query or self.state.waiting_for_initial_greeting:
            return None
        found = await self._cp_kb_snippets(query)
        return (query, found) if found else None

    def _cp_composed_action_state(self) -> dict:
        readback = self._cp_current_callback_readback()
        booked = self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK)
        if readback is not None and readback.terms.committed_key == booked:
            readback = None
        caller_sequence = last_caller_sequence(self.state.messages)
        notice = self._cp_callback_result_notice
        if notice is not None and notice.receipt != booked:
            notice = None
        return {
            "completed": {action.value: value for action, value in self._completed_side_actions.items()},
            "callback_in_flight": self._cp_callback_booking_in_flight(),
            "callback_request_open": (
                self._cp_callback_request_sequence is not None
                and not self._cp_callback_ineligible
                and (booked is None or readback is not None or self._cp_callback_confirmation_ask is not None)
            ),
            "callback_read_back": readback.line if readback is not None else None,
            "callback_awaiting_caller": (
                readback is not None and caller_sequence is not None and caller_sequence < readback.after_sequence
            ),
            "callback_confirmation": (
                {
                    "receipt": notice.receipt,
                    "line": notice.line,
                    "delivered": notice.delivery is CallbackDeliveryEnum.HEARD,
                }
                if notice is not None
                else None
            ),
            "human_transfer_available": self._cp_can_escalate,
            "transfers_remaining": max(0, LIMITS.MAX_TRANSFERS_PER_CALL - self.transfer_count),
        }

    def _cp_history_length(self) -> int:
        return len(self.state.messages)

    def _cp_record_vendor_cost(
        self,
        category: CostCategoryEnum,
        model: str,
        units: dict[Unit, float],
        detail: dict,
        known: bool,
    ) -> None:
        workspace_id, call_id = self.assistant_config.workspace_id, self._cp_cost_call_id
        self._cp_track_cost(
            asyncio.create_task(
                CostService.record_cost(workspace_id, call_id, category, model, units, detail)
                if known
                else CostService.record_estimate(
                    workspace_id,
                    call_id,
                    category,
                    model,
                    None,
                    MODEL_REGISTRY[model].currency,
                    detail,
                )
            )
        )

    def _cp_record_chat_cost(self, category: CostCategoryEnum, usage: RunUsage) -> None:
        task = asyncio.create_task(
            CostService.record_chat_completion(
                self.assistant_config.workspace_id,
                self._cp_cost_call_id,
                category,
                DEFAULT_AGENT_MODEL,
                usage.input_tokens or 0,
                usage.output_tokens or 0,
                cached_tokens=usage.cache_read_tokens or 0,
            )
        )
        self._cp_track_cost(task)

    def _cp_track_cost(self, task: asyncio.Task) -> None:
        if self._cp_cost_tasks is None:
            self._cp_cost_tasks = set()
        self._cp_cost_tasks.add(task)
        task.add_done_callback(self._cp_cost_finished)

    def _cp_cost_finished(self, task: asyncio.Task) -> None:
        if self._cp_cost_tasks is not None:
            self._cp_cost_tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error(f"{self._cp_label} - cost persistence failed", exc_info=error)

    async def _cp_drain_costs(self) -> None:
        if self._cp_inference_tasks:
            await asyncio.gather(*self._cp_inference_tasks, return_exceptions=True)
        if self._cp_cost_tasks:
            await asyncio.gather(*self._cp_cost_tasks, return_exceptions=True)

    def _cp_compensate(self, kind: CompensationEnum, why: str) -> None:
        if self._cp_compensations is None:
            self._cp_compensations = Counter()
        self._cp_compensations[kind.value] += 1
        record_compensation(self._cp_label, kind, why)

    def _cp_drain_compensations(self) -> dict[str, int]:
        counted = dict(self._cp_compensations or Counter())
        self._cp_compensations = None
        return counted

    @property
    def debt(self) -> ResponseDebt:
        if self._cp_debt is None:
            self._cp_debt = ResponseDebt()
        return self._cp_debt

    @property
    def tape(self) -> TurnTape:
        if self._cp_tape is None:
            self._cp_tape = TurnTape()
        return self._cp_tape

    def _cp_mark_turn_answered(self, turn_index: int) -> None:
        self._cp_turn_settled_by = None
        self.debt.answered_turn = turn_index
        if turn_index == self._cp_last_accepted_turn:
            self._cp_last_accepted_answered = True
        if turn_index == self._cp_caller_turns:
            self.debt.settle()
            self._cp_caller_transcript.settle()

    def _cp_reopen_answer(self, origin: ResponseOrigin) -> None:
        self.debt.reopen(origin.caller_turn, self.clock.now())
        if origin.caller_turn == self._cp_last_accepted_turn:
            self._cp_last_accepted_answered = False
        self._cp_turn_settled_by = None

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

    @property
    def _cp_caller_moved_on(self) -> bool:
        if self.turn.caller_speaking:
            return True
        return (
            self._cp_owns_caller_turns
            and self.caller_turn.voice_active
            and not self.caller_turn.voice_through_own_speech
        )

    @abstractmethod
    def _cp_tool_generation(self) -> int: ...

    @abstractmethod
    async def _cp_prewarm_tools(self, target_config: AssistantConfig) -> None: ...

    @abstractmethod
    def _cp_read_tool_defs(self) -> list[dict]: ...

    @property
    @abstractmethod
    def _cp_tool_dispatcher(self) -> ToolDispatcher: ...

    @abstractmethod
    async def _cp_record_tool_message(self, message: MessageInput) -> None: ...

    async def _cp_dispatch_off_band_tool(
        self,
        tool_name: str,
        arguments: dict,
        generation: int,
        is_current: Callable[[], bool],
    ) -> IntegrationOutcome | None:
        dispatcher = self._cp_tool_dispatcher
        context = dispatcher.ctx
        if not is_current():
            return None
        await self._cp_record_tool_message(
            MessageBuilder.tool_call_message(tool_name, orjson.dumps(arguments).decode())
        )
        for execute in (dispatcher.execute_integration_tool, dispatcher.execute_mcp_tool):
            if not is_current():
                return None
            outcome = await execute(tool_name, arguments, generation, is_current)
            if outcome is not None:
                await self._cp_record_tool_message(MessageBuilder.tool_result_message(tool_name, outcome.text))
                await self._cp_record_tool_message(
                    MessageBuilder.tool_action_message(
                        tool_name,
                        outcome,
                        None,
                        context.assistant_id,
                        context.assistant_config.name,
                    )
                )
                return outcome
        return None

    @property
    def _cp_swap_settling(self) -> bool:
        return (
            self._cp_route_preparing_turn == self._cp_caller_turns
            or self._cp_tool_generation() != self._cp_settled_tool_generation
        )

    def _cp_session_ack_gate(self) -> asyncio.Event:
        if self._cp_session_acked is None:
            self._cp_session_acked = asyncio.Event()
        return self._cp_session_acked

    async def _cp_on_session_updated(self) -> None:
        self._cp_session_ack_gate().set()
        self._cp_prewarm_spoken_lines()
        await self._cp_fire_pending_post_swap_reply()

    def _cp_prewarm_spoken_lines(self) -> None:
        config = self.assistant_config
        if self._cp_warmed_lines_config is config or self.state.monitoring:
            return
        self._cp_warmed_lines_config = config
        self._cp_track_caller_side_task(asyncio.create_task(self._cp_warm_spoken_lines(config)))

    def _cp_spoken_lines_to_warm(self, config: AssistantConfig) -> tuple[str, ...]:
        return (
            *TOOL_FILLER_LINES,
            HOLD_REASSURE_LINE,
            CALLBACK_FILLER_LINE,
            RECONNECT_BRIDGE_LINE,
            self._cp_spoken_line(SpokenLineEnum.GOODBYE),
            PROVIDER_STALLED_LINE,
            ESCALATE_LINE,
            *(ROUTE_ANNOUNCEMENT_LINE.format(name=teammate.name) for teammate in config.teammates),
        )

    async def _cp_warm_spoken_lines(self, config: AssistantConfig) -> None:
        for text in self._cp_spoken_lines_to_warm(config):
            if self.state.finalized or self._cp_call_over:
                return
            if SPOKEN_LINES.get(self._cp_spoken_line_key(text, config)) is None:
                await self._cp_synthesize_line(text, config)

    def _cp_spoken_line_key(self, text: str, config: AssistantConfig) -> SpokenLineKey:
        return SpokenLineKey(text, config.voice.value, config.amplua.value, self._cp_audio_rate)

    def _cp_prepared_line_key(self, text: str, config: AssistantConfig) -> SpokenLineKey | None:
        if len(text) > TTS_SHORT_LINE_MAX_CHARS or text not in self._cp_spoken_lines_to_warm(config):
            return None
        return self._cp_spoken_line_key(text, config)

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
        deadline = max(deadline, self._cp_queued_audio_until())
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

    def _cp_session_policy(self, system_message: str) -> str:
        return build_session_instructions(
            system_message,
            self._cp_known_caller_number(),
            self.transfer_count >= LIMITS.MAX_TRANSFERS_PER_CALL,
        )

    def _cp_known_caller_number(self) -> str | None:
        try:
            return self._cp_caller_number
        except Exception:
            logger.exception(f"{self._cp_label} - caller-number lookup failed")
            return None

    async def _cp_push_session(self, ws: Any, turn_detection: dict | None, system_message: str) -> None:
        if not self.realtime.keeps_conversation:
            self._cp_conversation_context().participants[self._cp_tool_generation()] = ConversationParticipant(
                self.assistant_config.assistant_id,
                self.assistant_config.name,
            )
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
        await self._cp_push_session_update(ws, turn_detection, self._cp_session_policy(system_message), arm)

    @property
    @abstractmethod
    def _cp_tools(self) -> Any: ...

    async def _cp_spawn_tool_call(self, call: dict, generation: int) -> None:
        is_current = self._cp_capture_tool_authority()
        if await self.tool_runner.spawn(call, generation) or not is_current():
            return
        await self._cp_send_tool_response(
            call.get("call_id") or call.get("id"),
            call.get("name") or "",
            IntegrationOutcome.blocked(TOOL_WORK_LIMIT_MESSAGE),
            is_current,
        )

    async def _cp_send_tool_response(
        self,
        tool_call_id: str | None,
        tool_name: str,
        outcome: IntegrationOutcome,
        is_current: Callable[[], bool],
    ) -> None:
        ws = self.provider_ws
        async with self._cp_sending():
            await send_tool_response(
                ws,
                tool_call_id or "",
                tool_name,
                outcome,
                self._cp_label,
                is_current,
                self._cp_send_item,
                self._cp_send_provider_sequence,
            )

    @abstractmethod
    async def _cp_commit_assistant_turn(self, text: str, citations: list | None, interrupted: bool) -> None: ...

    @abstractmethod
    async def _cp_commit_response_history(self, message: MessageInput, origin: ResponseOrigin | None) -> None: ...

    async def _cp_record_response_history(self, message: MessageInput, origin: ResponseOrigin | None) -> None:
        if origin is None:
            await self._cp_commit_response_history(message, None)
            return
        if origin.recovery_started:
            message = replace(message, interrupted=True)
        await asyncio.shield(self._cp_queue_audio_history(message, origin))

    async def _cp_amend_interrupted_history(self, origin: ResponseOrigin | None) -> None:
        if origin is None:
            return
        self._cp_recover_interrupted_history(origin, self.clock.now())

    def _cp_record_delivered_interruption(self, origin: ResponseOrigin | None, offset: int | None) -> None:
        if origin is None:
            return
        message = origin.history or MessageBuilder.assistant_message("", audio_offset_ms=offset)
        self._cp_queue_audio_history(replace(message, interrupted=True), origin)

    async def _cp_record_interrupted_response_history(
        self,
        output_items: Sequence[dict],
        origin: ResponseOrigin | None,
    ) -> None:
        if origin is None or origin.history is None:
            return
        history = origin.history
        await self._cp_record_response_history(
            replace(history, citations=extract_file_citations(output_items) or history.citations),
            origin,
        )
        if origin.playback is None or origin.playback.stopped_ms is not None:
            self._cp_recover_interrupted_history(origin, self.clock.now())

    def _cp_note_audio_delivery(
        self,
        origin: ResponseOrigin | None,
        pcm: bytes,
        rate: int,
        item_id: str | None,
    ) -> None:
        if not pcm or (origin is not None and origin.retired):
            return
        self.tape.note_delivered(
            self.clock.now(),
            self._cp_caller_turns,
            item_id,
            len(pcm) * 1000 // (rate * PCM16_BYTES_PER_SAMPLE),
        )
        self._cp_record_heard_audio(HeardSourceEnum.PROVIDER)
        if origin is None:
            return
        if origin.playback is None:
            origin.playback = SpeechPlayback(rate, queued_until=self._cp_queued_audio_until())
        origin.item_id = item_id
        origin.playback.sent(pcm, self.clock.now())

    def _cp_record_heard_audio(self, source: HeardSourceEnum) -> None:
        turn = self.state.turn_latency.mark_first_audio(self.clock.now(), source)
        if turn is not None:
            record_turn(turn)

    def _cp_on_playback_position(self, item_id: str | None, played_ms: int) -> None:
        self.tape.note_played(self.clock.now(), self._cp_caller_turns, item_id, played_ms)
        self.turn.on_playback_position(item_id, played_ms)
        if not item_id:
            return
        for origin in self._cp_playback_origins():
            playback = origin.playback
            if (
                origin.item_id != item_id
                or not origin.recovery_started
                or playback is None
                or playback.stopped_ms is None
                or played_ms >= playback.stopped_ms
            ):
                continue
            playback.stopped_ms = max(0, played_ms)
            if origin.history is not None:
                text = "" if origin.contaminated else speech_text_through(playback.words, playback.stopped_ms)
                text = visible_response_text(text, origin.tools.names)
                self._cp_queue_audio_history(replace(origin.history, content=text, interrupted=True), origin)

    def _cp_playback_origins(self) -> Iterator[ResponseOrigin]:
        yield from (self._cp_response_origins or {}).values()
        yield from self._cp_retired_playback or ()

    def _cp_queued_audio_until(self) -> float:
        return max(
            (
                origin.playback.queued_until
                for origin in self._cp_playback_origins()
                if origin.playback is not None and origin.playback.stopped_ms is None
            ),
            default=self.clock.now(),
        )

    def _cp_recover_interrupted_history(self, origin: ResponseOrigin, stopped_at: float | None) -> None:
        if origin.contaminated:
            return
        playback = origin.playback
        previous_stop = playback.stopped_ms if playback is not None else None
        if playback is not None and stopped_at is not None:
            playback.stop(stopped_at)
        if origin.recovery_started:
            if playback is not None and playback.stopped_ms != previous_stop and origin.history is not None:
                text = speech_text_through(playback.words, playback.heard_limit_ms())
                text = visible_response_text(text, origin.tools.names)
                self._cp_queue_audio_history(replace(origin.history, content=text, interrupted=True), origin)
            return
        origin.recovery_started = True
        message = origin.history or MessageBuilder.assistant_message("", self.state.response_start_offset_ms)
        self._cp_queue_audio_history(replace(message, content="", interrupted=True), origin)
        if playback is None:
            return
        pcm = playback.heard_audio()
        playback.pcm.clear()
        if not pcm:
            return
        if len(pcm) < playback.sample_rate * PCM16_BYTES_PER_SAMPLE * MIN_RECOVERY_AUDIO_SECONDS:
            self._cp_compensate(CompensationEnum.TRANSCRIPT_RECOVERY_BRIEF, f"heard_ms={playback.stopped_ms or 0}")
            return
        if self._cp_recoveries_in_flight >= MAX_CONCURRENT_RECOVERIES:
            self._cp_compensate(CompensationEnum.TRANSCRIPT_RECOVERY_LIMIT, "recognition concurrency")
            return
        self._cp_recoveries_in_flight += 1
        task = asyncio.create_task(self._cp_recognize_interruption(origin, pcm, playback))
        task.add_done_callback(self._cp_recovery_finished)
        self._cp_track_history(task)

    def _cp_recovery_finished(self, task: asyncio.Task) -> None:
        self._cp_recoveries_in_flight -= 1

    async def _cp_recognize_interruption(self, origin: ResponseOrigin, pcm: bytes, playback: SpeechPlayback) -> None:
        rate = playback.sample_rate
        words = []
        try:
            async with contextlib.aclosing(transcribe_clip(pcm, rate)) as segments:
                async for finalized in segments:
                    words.extend(finalized)
                    if words and origin.history is not None and not origin.contaminated and origin.playback is playback:
                        playback.words = tuple(words)
                        text = speech_text_through(playback.words, playback.heard_limit_ms())
                        text = visible_response_text(text, origin.tools.names)
                        self._cp_queue_audio_history(replace(origin.history, content=text, interrupted=True), origin)
        except Exception:
            logger.warning(f"{self._cp_label} - interrupted speech recognition failed; usage unknown", exc_info=True)
            return
        self._cp_track_cost(
            asyncio.create_task(
                CostService.record_cost(
                    self.assistant_config.workspace_id,
                    self._cp_cost_call_id,
                    CostCategoryEnum.TRANSCRIPT_RECOVERY,
                    STREAMING_STT_MODEL,
                    {Unit.INPUT_AUDIO_SECOND: stt_billed_seconds(len(pcm) / (rate * PCM16_BYTES_PER_SAMPLE))},
                )
            )
        )

    @abstractmethod
    def _cp_injected_message(self, text: str) -> MessageInput: ...

    @abstractmethod
    def _cp_reserve_audio_history(self, message: MessageInput, origin: ResponseOrigin) -> Coroutine[Any, Any, None]: ...

    def _cp_queue_audio_history(self, message: MessageInput, origin: ResponseOrigin) -> asyncio.Task[None]:
        if origin.history_sequence is None:
            message = replace(message, turn=TurnPlacementEnum.NEW_TURN)
        write = self._cp_reserve_audio_history(message, origin)
        if not self.realtime.keeps_conversation and origin.history_sequence is not None:
            self._cp_conversation_context().attributions[origin.history_sequence] = SpokenAttribution(
                origin.generation,
                origin.purpose,
            )
        previous = self._cp_answer_origin
        if (
            message.content
            and origin.purpose is ResponsePurposeEnum.ANSWER
            and (origin.generation, origin.caller_turn) == (self._cp_tool_generation(), self._cp_caller_turns)
            and (
                previous is None
                or (origin.history_sequence is not None and origin.history_sequence >= (previous.history_sequence or 0))
            )
        ):
            self._cp_answer_origin = origin
        task = asyncio.create_task(self._cp_write_history_after(origin.history_task, write))
        origin.history_task = task
        self._cp_track_history(task)
        return task

    def _cp_track_history(self, task: asyncio.Task[None]) -> None:
        if self._cp_history_tasks is None:
            self._cp_history_tasks = set()
        self._cp_history_tasks.add(task)
        task.add_done_callback(self._cp_history_done)

    async def _cp_owned_history_write(self, write: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(write)
        self._cp_track_history(task)
        await asyncio.shield(task)

    async def _cp_write_history_after(
        self,
        previous: asyncio.Task[None] | None,
        write: Coroutine[Any, Any, None],
    ) -> None:
        try:
            if previous is not None:
                await asyncio.gather(previous, return_exceptions=True)
            await write
        finally:
            write.close()

    def _cp_history_done(self, task: asyncio.Task) -> None:
        if self._cp_history_tasks is not None:
            self._cp_history_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error(f"{self._cp_label} - transcript persistence failed", exc_info=task.exception())

    async def _cp_drain_history(self) -> None:
        if self._cp_playback_lock is not None:
            async with self._cp_playback_lock:
                pass
        await self._cp_flush_history()

    async def _cp_flush_history(self) -> None:
        while self._cp_history_tasks:
            tasks = tuple(self._cp_history_tasks)
            await asyncio.gather(*tasks, return_exceptions=True)
            self._cp_history_tasks.difference_update(tasks)

    def _cp_commit_aside(self, message: MessageInput, origin: ResponseOrigin) -> None:
        self._cp_queue_audio_history(message, origin)
        if (origin.generation, origin.caller_turn) == (self._cp_tool_generation(), self._cp_caller_turns):
            self._cp_caller_transcript.settle()

    @abstractmethod
    async def _cp_commit_caller_turn(self, text: str, placement: TurnPlacementEnum) -> None: ...

    @abstractmethod
    async def _cp_discard_queued_playback(self) -> None: ...

    def _cp_note_cap_fragment(self, transcript: str) -> None:
        if self._cp_cap_cut_pending:
            self._cp_cap_cut_pending = False
            self._cp_cap_fragment = transcript

    def _cp_rejoin_a_cut_fragment(
        self,
        messages: list,
        transcript: str,
        placement: TurnPlacementEnum,
    ) -> tuple[str, TurnPlacementEnum]:
        fragment = self._cp_cap_fragment
        if not self._cp_resumed_after_cap or not fragment:
            return transcript, placement
        if not messages or messages[-1].speaker is not SpeakerEnum.CALLER or messages[-1].content != fragment:
            return transcript, placement
        self._cp_resumed_after_cap = False
        joined = transcript if transcript.startswith(fragment) else f"{fragment} {transcript}"
        self._cp_cap_fragment = joined
        logger.info(f"{self._cp_label} - rejoining the cap-cut fragment {fragment!r} with {transcript!r}")
        return joined, TurnPlacementEnum.OPEN_TURN

    async def _cp_settle_routing_hold(self) -> None:
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        if origin is not None and origin is self._cp_route_notice_origin:
            return
        if not self.turn.routing_pending or self._cp_control_turn == self._cp_caller_turns:
            return
        logger.info(f"{self._cp_label} - no routing question in this turn — releasing the held reply")
        self.turn.routing_pending = False
        await self._cp_release_patience_now()

    async def _cp_drop_caller_turn(self, reason: WordlessReasonEnum) -> None:
        await self._cp_void_provisional_turn(reason)
        await self._cp_settle_routing_hold()

    def _cp_note_caller_onset(self) -> None:
        self._cp_onset_outran_words = self._cp_words_owed
        if self._cp_caller_turns == self._cp_last_accepted_turn and not self._cp_last_accepted_answered:
            self._cp_owed_before_onset = True

    async def _cp_drop_wordless_caller_turn(self, reason: WordlessReasonEnum) -> None:
        if self.caller_turn.provisional_pending:
            await self._cp_drop_caller_turn(reason)
            return
        owed_before = self._cp_owed_before_onset and not self._cp_last_accepted_answered
        self._cp_owed_before_onset = False
        caller_turn = self._cp_caller_turns
        async with self._caller_turn_lock:
            if caller_turn != self._cp_caller_turns:
                return
            self._cp_compensate(
                CompensationEnum.WORDLESS_TURN_RETRACTED,
                f"turn={self._cp_caller_turns} {reason.value}",
            )
            origin = self._cp_on_caller_speech()
            ws = self.provider_ws
            discarded = self.turn.discard_reply()
            self.turn.on_response_done()
            self._cp_mark_turn_answered(self._cp_caller_turns)
            if self._cp_owns_caller_turns:
                await self._cp_run_caller_intents(self.caller_turn.reply_finished())
        await self._cp_discard_queued_playback()
        for intent in discarded:
            await send_truncate(ws, intent, self._cp_label, self.realtime.send)
        await self._cp_amend_interrupted_history(origin)
        cut = self._cp_take_cut_clip()
        if cut is not None and cut.source is not HeardSourceEnum.FILLER:
            self._cp_track_caller_side_task(asyncio.create_task(self._cp_resume_cut_clip(cut)))
            return
        if owed_before and self._cp_owns_caller_turns and not self._cp_call_over:
            await self._cp_redrive_owed_reply()

    async def _cp_redrive_owed_reply(self) -> None:
        async with self._caller_turn_lock:
            if self.caller_turn.state is not CallerTurnState.LISTENING:
                return
            self._cp_compensate(CompensationEnum.OWED_REPLY_REDRIVEN, f"turn={self._cp_caller_turns}")
            self._cp_words_owed = False
            self._cp_owe_the_caller()
            self.caller_turn.reply_started()
            await self._cp_run_caller_intents([RequestReply(ReplyKindEnum.TURN, False)])

    def _cp_take_cut_clip(self) -> CutClip | None:
        cut, self._cp_cut_clip = self._cp_cut_clip, None
        if cut is None or self.clock.now() - cut.cut_at > CLIP_RESUME_WINDOW_S:
            return None
        return cut

    async def _cp_resume_cut_clip(self, cut: CutClip) -> None:
        if cut.resumes >= CLIP_RESUME_LIMIT:
            self._cp_compensate(CompensationEnum.CLIP_RESUME_SKIPPED, f"cut_ms={cut.played_ms} reason=limit")
            return
        if cut.played_ms * self._cp_audio_rate * PCM16_BYTES_PER_SAMPLE // 1000 >= len(cut.speech.data):
            self._cp_compensate(CompensationEnum.CLIP_RESUME_SKIPPED, f"cut_ms={cut.played_ms} reason=nothing_left")
            return
        if cut.origin.generation != self._cp_tool_generation():
            return
        self._cp_cut_clip = replace(cut, resumes=cut.resumes + 1)
        played = await self._cp_play_prepared_reengagement(
            cut.text,
            cut.speech,
            self._cp_caller_turns,
            cut.source,
            cut.origin.purpose,
        )
        self._cp_compensate(
            CompensationEnum.CLIP_RESUMED,
            f"cut_ms={cut.played_ms} played={played} resumes={cut.resumes + 1}",
        )

    async def _cp_hold_aside(self) -> None:
        turn = self._cp_caller_turns
        self._cp_compensate(CompensationEnum.ASIDE_HELD, f"turn={turn}")
        self._cp_drop_kb_speculation()
        ws = self.provider_ws
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        discarded = self.turn.discard_reply()
        self._cp_mark_turn_answered(turn)
        await self._cp_discard_queued_playback()
        for intent in discarded:
            await send_truncate(ws, intent, self._cp_label, self.realtime.send)
        await self._cp_amend_interrupted_history(origin)
        if self._cp_aside_check_task is not None and not self._cp_aside_check_task.done():
            self._cp_aside_check_task.cancel()
        self._cp_aside_check_task = asyncio.create_task(self._cp_aside_check_in(turn))
        self._cp_track_caller_side_task(self._cp_aside_check_task)

    def _cp_arm_words_hold(self) -> None:
        self._cp_reply_awaits_words = self._cp_words_owed

    def _launch_words_wait(self, response_id: str | None) -> None:
        self._cancel_words_wait()
        if self.realtime.owns_response_timeout(self.provider_ws, response_id):
            return
        self._words_task = asyncio.create_task(self._words_wait(response_id))

    def _cancel_words_wait(self) -> None:
        if self._words_task is not None and not self._words_task.done():
            self._words_task.cancel()

    async def _words_wait(self, response_id: str | None) -> None:
        await self.clock.wait(WORDS_WAIT_MS / 1000)
        if not self.turn.awaiting_words or self._cp_active_response_id != response_id or self._cp_call_over:
            return
        self._cp_orphan_until = self.clock.now() + ORPHAN_TRANSCRIPT_WINDOW_MS / 1000
        self._cp_replay.settled()
        await self._cp_drop_wordless_caller_turn(WordlessReasonEnum.MISSING)

    async def _cp_release_words_now(self) -> None:
        if not self.turn.awaiting_words:
            return
        self.turn.awaiting_words = False
        self._cancel_words_wait()
        await self._cp_release_patience_now()

    def _launch_intent_preverdict(self, messages: list[MessageInput]) -> asyncio.Task[IntentOutcome]:
        self._cancel_intent_preverdict()
        self._cp_verdict_turn = self._cp_caller_turns
        context = (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)
        owner = asyncio.current_task()
        self._intent_task = asyncio.create_task(self._run_intent_preverdict(messages, context, owner))
        self._cp_keep_inference(self._intent_task)
        return self._intent_task

    def _cancel_intent_preverdict(self) -> None:
        for task in (self._intent_task, self._verdict_wait_task):
            if task is not None and not task.done():
                task.cancel()
        self._intent_task = None
        self._verdict_wait_task = None

    async def _run_intent_preverdict(
        self,
        messages: list[MessageInput],
        context: tuple[Any, int, int],
        owner: asyncio.Task | None,
    ) -> IntentOutcome:
        outcome = await decide_intent(
            messages,
            self.assistant_config.name,
            covered_zone(self.assistant_config.specialty, self.assistant_config.description),
        )
        if outcome.usage is not None:
            self._cp_record_chat_cost(CostCategoryEnum.CONTROL_PLANE, outcome.usage)
        if (
            context != (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)
            or self._cp_call_over
            or outcome.failed
            or owner is None
            or owner.done()
        ):
            return outcome
        if outcome.intent is not CallerIntentEnum.ASIDE:
            return outcome
        if self._cp_verdict_applied_turn == context[2]:
            return outcome
        self.turn.awaiting_verdict = True
        self._verdict_wait_task = asyncio.create_task(self._verdict_wait(context))
        return outcome

    async def _verdict_wait(self, context: tuple[Any, int, int]) -> None:
        await self.clock.wait(VERDICT_WAIT_MS / 1000)
        if (
            not self.turn.awaiting_verdict
            or context != (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)
            or self._cp_call_over
        ):
            return
        self._cp_compensate(CompensationEnum.VERDICT_HOLD_EXPIRED, f"turn={context[2]}")
        await self._cp_release_verdict_now()

    async def _cp_release_verdict_now(self) -> None:
        if not self.turn.awaiting_verdict:
            return
        held = bool(self.turn.held_deltas) and not (
            self.turn.awaiting_words or self.turn.routing_pending or self.turn.patience_active()
        )
        self.turn.awaiting_verdict = False
        waiting = self._verdict_wait_task
        self._verdict_wait_task = None
        if waiting is not None and not waiting.done() and waiting is not asyncio.current_task():
            waiting.cancel()
        if held:
            self._cp_compensate(CompensationEnum.REPLY_HELD_FOR_VERDICT, f"turn={self._cp_verdict_turn}")
        await self._cp_release_patience_now()

    def _cp_note_sent(self, kind: str) -> None:
        if self._cp_recent_sends is None:
            self._cp_recent_sends = deque(maxlen=RECENT_PROVIDER_EVENTS)
        self._cp_recent_sends.append((kind, self.clock.now()))

    def _cp_recent_traffic(self, events: Sequence[tuple[str, float]] | None) -> str:
        now = self.clock.now()
        return ", ".join(f"{kind}@{at - now:+.1f}s" for kind, at in (events or ()))

    async def _cp_aside_check_in(self, turn: int) -> None:
        await self.clock.wait(ASIDE_CHECK_DELAY_S)
        if (
            self._cp_aside_checked
            or turn != self._cp_caller_turns
            or self._cp_caller_voice_active
            or not self._reflex_session_live
            or self._cp_speech_in_flight
        ):
            return
        self._cp_aside_checked = True
        self._cp_compensate(CompensationEnum.ASIDE_CHECK_IN, f"turn={turn}")
        await self._cp_play_reengagement(ASIDE_CHECK_LINE, HeardSourceEnum.CHECK_IN, ResponsePurposeEnum.CONTROL)

    @property
    def _cp_caller_transcript(self) -> CallerTranscription:
        if self._cp_transcription is None:
            self._cp_transcription = CallerTranscription(self.realtime.transcript_scope)
        return self._cp_transcription

    async def _cp_ingest_caller_transcript(self, event: dict) -> None:
        transcript = event.get("transcript") or ""
        cursor = self._cp_caller_transcript
        source = (event["item_id"], event.get("content_index", 0)) if event.get("item_id") else None
        if cursor.revises_a_closed_item(source):
            logger.info(f"{self._cp_label} - ignored a late revision of closed caller item {source}")
            return
        fresh_item = source is None or source != cursor.open_source
        settlement = self._cp_replay.settled() if fresh_item else ReplaySettlement(None, None, False)
        unbacked = fresh_item and settlement.consumed_speech_seconds is None
        speech_ms = None if settlement.available_speech_seconds is None else settlement.available_speech_seconds * 1000
        words_owed = self._cp_words_owed
        self._cp_words_owed = False
        outran_words, self._cp_onset_outran_words = self._cp_onset_outran_words, False
        self._cp_reply_awaits_words = False
        self._cancel_words_wait()
        incomplete = bool(event.get("incomplete"))
        if not is_meaningful_transcript(transcript) and not incomplete:
            if transcript:
                logger.info(f"{self._cp_label} - skipped junk transcript {transcript!r}")
            reason = WordlessReasonEnum.JUNK if transcript else WordlessReasonEnum.EMPTY
            if words_owed or not self._cp_owns_caller_turns:
                await self._cp_drop_wordless_caller_turn(reason)
            else:
                await self._cp_drop_caller_turn(reason)
            return
        messages = self.state.messages
        heard_so_far = transcript
        if self._cp_owns_caller_turns and self.caller_turn.provisional_pending:
            cursor.speech_started()
        delta = cursor.reconcile(transcript, source)
        if settlement.ambiguous or incomplete:
            delta = replace(delta, ambiguous=True)
        self.tape.note_transcript(
            self.clock.now(),
            self._cp_caller_turns,
            source,
            transcript,
            delta.text,
            delta.ambiguous,
            cursor.cumulative_seen,
            len(cursor.consumed),
        )
        reissued_without_a_commit = unbacked and cursor.reissues_the_span(transcript)
        if self._cp_owns_caller_turns and (
            reissued_without_a_commit
            or (
                delta.ambiguous
                and cursor.repeats_the_span(transcript)
                and transcript_outruns_forwarded_speech(transcript, speech_ms or 0.0)
            )
        ):
            logger.info(
                f"{self._cp_label} - reissued transcript {transcript[:60]!r}: {len(transcript)} chars for "
                f"{speech_ms or 0.0:.0f} ms of forwarded speech, committed={not unbacked}, words_owed={words_owed}"
            )
            if words_owed:
                await self._cp_drop_wordless_caller_turn(WordlessReasonEnum.PHANTOM)
            else:
                await self._cp_drop_caller_turn(WordlessReasonEnum.PHANTOM)
            return
        if delta.ambiguous:
            self._cp_on_caller_speech()
            cursor.reject(transcript)
            self.tape.note_reject(self.clock.now(), self._cp_caller_turns, transcript)
            self._cp_uncertain_transcript_turn = self._cp_caller_turns
            self._cp_mark_turn_answered(self._cp_caller_turns)
            self._cancel_control_tail()
            self._cp_compensate(CompensationEnum.TRANSCRIPT_AMBIGUOUS, f"chars={len(transcript)}")
            await self._cp_supersede_playback()
            if self._cp_tail_lock is None:
                self._cp_tail_lock = asyncio.Lock()
            self._cp_tail_task = asyncio.create_task(
                self._cp_repeat_unclear_transcript(
                    self.provider_ws,
                    self._cp_tool_generation(),
                    self._cp_caller_turns,
                )
            )
            return
        transcript = delta.text
        echo = self._cp_is_self_echo(transcript)
        if not is_meaningful_transcript(transcript) or echo:
            if echo and cursor.open_span == cursor.consumed:
                cursor.accept(heard_so_far, transcript, source)
                cursor.settle()
            await self._cp_drop_caller_turn(WordlessReasonEnum.SELF_ECHO if echo else WordlessReasonEnum.JUNK)
            return
        forwarded_ms = speech_ms
        if cursor.extends_open_span(transcript, source):
            forwarded_ms = (speech_ms or 0.0) + self._cp_open_span_forwarded_ms
        if self._cp_owns_caller_turns and fresh_item and transcript_outruns_forwarded_speech(transcript, forwarded_ms):
            logger.info(
                f"{self._cp_label} - phantom transcript {transcript[:60]!r}: "
                f"{len(transcript)} chars for {forwarded_ms:.0f} ms of forwarded speech, "
                f"words_owed={words_owed}"
            )
            if words_owed:
                await self._cp_drop_wordless_caller_turn(WordlessReasonEnum.PHANTOM)
            else:
                await self._cp_drop_caller_turn(WordlessReasonEnum.PHANTOM)
            return
        spoke_over_injected_line = self._idle_nudge_in_flight
        confirming_provisional = self._cp_owns_caller_turns and self.caller_turn.provisional_pending
        await self._cp_confirm_provisional_turn()
        placement = cursor.placement(transcript, source)
        if placement is TurnPlacementEnum.OPEN_TURN and cursor.open_text == transcript:
            await self._cp_drop_caller_turn(WordlessReasonEnum.PHANTOM)
            return
        cursor.accept(heard_so_far, transcript, source)
        self._cp_open_span_forwarded_ms = (settlement.consumed_speech_seconds or 0.0) * 1000 + (
            self._cp_open_span_forwarded_ms if placement is TurnPlacementEnum.OPEN_TURN else 0.0
        )
        transcript, placement = self._cp_rejoin_a_cut_fragment(messages, transcript, placement)
        self._cp_note_cap_fragment(transcript)
        response_id = self._cp_active_response_id
        origin = (self._cp_response_origins or {}).get(response_id)
        current_origin = (self._cp_tool_generation(), self._cp_caller_turns)
        self._cp_on_accepted_caller_turn()
        self._cp_owed_before_onset = False
        self._cp_cut_clip = None
        pending = self._cp_pending_reply
        if pending is not None and (pending.generation, pending.caller_turn) == current_origin:
            pending.caller_turn = self._cp_caller_turns
        sent = self._cp_sent_reply
        if (
            sent is not None
            and sent[0] is self.provider_ws
            and (sent[1].generation, sent[1].caller_turn) == current_origin
        ):
            sent[1].caller_turn = self._cp_caller_turns
        if (
            origin is not None
            and (origin.generation, origin.caller_turn) == current_origin
            and not origin.retired
            and not self.turn.condemn_response
            and (
                origin.completion_status is None
                or self.turn.releasing_audio is not None
                or (
                    self.turn.held_response_done
                    and self.turn.held_deltas
                    and not self.turn.audio_forwarded
                    and origin.history_sequence is None
                )
            )
        ):
            origin.caller_turn = self._cp_caller_turns
            self._cp_response_turn = self._cp_caller_turns
            if (self.debt.answered_turn == current_origin[1] and not confirming_provisional) or (
                self.turn.audio_forwarded
            ):
                self._cp_last_accepted_answered = True
        if outran_words:
            self._cp_note_caller_onset()
        if spoke_over_injected_line:
            await self._cp_discard_queued_playback()
        await self._cp_commit_caller_turn(transcript, placement)
        await self._cp_answer_an_orphan_turn()
        self._launch_control_decision(list(self.state.messages), placement)
        question = self._cp_caller_question() or transcript
        self._cp_launch_kb_prefetch(question)
        self._cp_launch_kb_speculation(question)
        self._cp_launch_tool_prefetch()
        if self.turn.on_caller_transcript(transcript):
            self._launch_patience_release()
        await self._cp_release_words_now()

    async def _cp_repeat_unclear_transcript(self, ws: Any, generation: int, caller_turn: int) -> None:
        async with self._cp_tail_lock:
            if (
                (ws, generation, caller_turn) != (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)
                or self._cp_call_over
                or self._cp_caller_voice_active
            ):
                return
            await self._cp_play_reengagement(
                CALLER_REPEAT_LINE,
                HeardSourceEnum.REPEAT_REQUEST,
                ResponsePurposeEnum.CONTROL,
            )

    @abstractmethod
    async def _cp_record_response_usage(self, completion: ResponseCompletion) -> None: ...

    @abstractmethod
    async def _deliver_released_audio(self, released: list[Intent]) -> tuple[bool, int | None]: ...

    @abstractmethod
    async def _cp_send_response_audio(self, delta: str) -> bool: ...

    @abstractmethod
    def _cp_response_pcm(self, delta: str) -> bytes: ...

    async def _cp_deliver_released_audio(self, released: list[Intent], offset: int | None) -> tuple[bool, int | None]:
        turn = self.turn
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        authority = (self._cp_tool_generation(), self._cp_caller_turns)
        history_origin = origin or ResponseOrigin(
            *authority,
            self._cp_tools,
            ResponsePurposeEnum.ANSWER,
        )
        message = replace(
            MessageBuilder.assistant_message("", audio_offset_ms=offset),
            turn=TurnPlacementEnum.NEW_TURN,
        )
        turn.releasing_audio = released
        item = turn.last_assistant_item
        turn.audio_forwarded = False
        turn.response_audio_bytes = 0
        forwarded = False
        completed = False

        def current() -> bool:
            return (
                self.turn is turn
                and turn.releasing_audio is released
                and not self._cp_call_over
                and not self._cp_ending
                and (
                    self._cp_response_origin_is_current(origin)
                    if origin is not None
                    else authority == (self._cp_tool_generation(), self._cp_caller_turns)
                )
            )

        if self._cp_playback_lock is None:
            self._cp_playback_lock = asyncio.Lock()
        try:
            async with self._cp_playback_lock:
                if not current():
                    return False, offset
                for intent in released:
                    if not current() or turn.is_audio_dropped(item):
                        break
                    if not isinstance(intent, ForwardAudio):
                        continue
                    history_origin.audio_admitted = True
                    if not await self._cp_send_response_audio(intent.delta):
                        break
                    forwarded = True
                    if current():
                        self._cp_note_audio_delivery(
                            history_origin,
                            self._cp_response_pcm(intent.delta),
                            self._cp_audio_rate,
                            item,
                        )
                        turn.account_audio_out(item, intent.delta)
                        self.clock.mark_activity()
                        self._cp_hold_through_playback()
                    if history_origin.history_sequence is None:
                        commit = next((intent for intent in released if isinstance(intent, CommitText)), None)
                        if commit is not None:
                            message = replace(message, citations=commit.citations)
                        self._cp_queue_audio_history(message, history_origin)
                else:
                    completed = forwarded and current() and not turn.is_audio_dropped(item)
                return completed, offset
        except Exception:
            logger.exception(f"{self._cp_label} - held audio delivery failed")
            return False, offset
        finally:
            commit = next((intent for intent in released if isinstance(intent, CommitText)), None)
            if forwarded and commit is not None:
                message = replace(
                    message,
                    content=commit.text if completed and current() else "",
                    interrupted=commit.interrupted or not (completed and current()),
                    citations=commit.citations,
                )
                self._cp_queue_audio_history(message, history_origin)
                if not (completed and current()):
                    self._cp_recover_interrupted_history(history_origin, self.clock.now())
            if current():
                turn.release_failed = not completed
                if not completed:
                    turn.suppress_audio()
            if turn.releasing_audio is released:
                turn.releasing_audio = None
                turn.held_response_done = False
            if forwarded and completed:
                await self._cp_arm_greeting_vad()

    def _cp_next_filler_line(self) -> str:
        line = TOOL_FILLER_LINES[self._cp_filler_uses % len(TOOL_FILLER_LINES)]
        self._cp_filler_uses += 1
        return line

    async def _cp_bridge_the_wait(self, pending: asyncio.Task, text: str) -> bool:
        if pending.done() or self._cp_speech_in_flight or not self._reflex_session_live:
            return False
        ws = self.provider_ws
        generation = self._cp_tool_generation()
        turns_before = self._cp_caller_turns
        synthesis = asyncio.create_task(self._cp_synthesize_reengagement(text))
        try:
            await asyncio.wait((pending, synthesis), return_when=asyncio.FIRST_COMPLETED)
            if pending.done():
                return False
            pcm = synthesis.result()
        finally:
            if not synthesis.done():
                synthesis.cancel()
            await asyncio.gather(synthesis, return_exceptions=True)
        if (
            pending.done()
            or pcm is None
            or self._cp_speech_in_flight
            or ws is not self.provider_ws
            or generation != self._cp_tool_generation()
        ):
            return False
        self._cp_playback_followup = pending
        try:
            return await self._cp_play_prepared_reengagement(
                text,
                pcm,
                turns_before,
                HeardSourceEnum.FILLER,
                ResponsePurposeEnum.CONTROL,
            )
        finally:
            self._cp_playback_followup = None

    def _launch_patience_release(self) -> None:
        if self._patience_task is not None and not self._patience_task.done():
            self._patience_task.cancel()
        self._patience_task = asyncio.create_task(self._patience_release())

    async def _patience_release(self) -> None:
        await self.clock.wait(PATIENCE_HOLD_MS / 1000 + PATIENCE_RELEASE_SLACK_SECONDS)
        await self._cp_release_patience_now()

    @property
    def _cp_waiting_for_caller_resolution(self) -> bool:
        return self._cp_owns_caller_turns and (
            self.caller_turn.voice_through_own_speech or self.caller_turn.provisional_pending
        )

    def _cp_gate_response_audio(self, item_id: str | None, delta: str) -> list[Intent] | None:
        gated = self.turn.gate_audio(item_id, delta)
        if gated is None and not self.turn.audio_forwarded and self._cp_waiting_for_caller_resolution:
            return self.turn.hold_audio(item_id, delta)
        return gated

    async def _cp_release_patience_now(self) -> bool:
        if not self.turn.audio_forwarded and self._cp_waiting_for_caller_resolution:
            return False
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        if origin is not None and (
            not self._cp_response_origin_is_current(origin) or origin is self._cp_route_notice_origin
        ):
            return False
        turn = self.turn
        released = self.turn.release_due()
        if released and not self._cp_call_over:
            completed, _ = await self._deliver_released_audio(released)
            if not completed:
                return False
            current = (
                self.turn is turn
                and not self._cp_call_over
                and (origin is None or self._cp_response_origin_is_current(origin))
            )
            if (
                current
                and origin is not None
                and origin.completion_status
                in (CompletionStatusEnum.CANCELLED, CompletionStatusEnum.FAILED, CompletionStatusEnum.UNKNOWN)
            ):
                self._cp_recover_interrupted_history(origin, None)
            elif current and (
                origin is None
                or (not origin.dispatched_tool and origin.completion_status in (None, CompletionStatusEnum.COMPLETED))
            ):
                self._cp_mark_turn_answered(self._cp_caller_turns)
                self._cp_turn_settled_by = origin
            for intent in released:
                if current and isinstance(intent, CommitText):
                    self._cp_observe_commit(intent.text)
                    self._cp_reply_text = intent.text
            return current
        return False

    async def _cp_deliver_route_notice(self, completion: ResponseCompletion) -> bool:
        output = completion.output
        content = output[0].get("content", []) if len(output) == 1 and output[0].get("type") == "message" else []
        streamed = self.turn.streamed_text().strip()
        valid = (
            completion.status is CompletionStatusEnum.COMPLETED
            and len(content) == 1
            and content[0].get("type") == "output_audio"
            and content[0].get("transcript", "").strip() == ROUTE_UNAVAILABLE_LINE
            and (not streamed or streamed == ROUTE_UNAVAILABLE_LINE)
            and not self.turn.was_interrupted()
        )
        self.turn.routing_pending = False
        self.turn.patience_deadline = None
        if not valid:
            self.turn.suppress_audio()
            return False
        self.turn.hold_commit(ROUTE_UNAVAILABLE_LINE, None, False)
        self._cp_route_notice_origin = None
        return await self._cp_release_patience_now()

    async def _cp_arm_greeting_vad(self) -> None:
        if self._cp_greeting_vad_armed or not self.state.waiting_for_initial_greeting:
            return
        self._cp_greeting_vad_armed = True
        if self.provider_ws and not self.state.finalized:
            await self._cp_enable_caller_vad()

    async def _cp_finish_response(self, response: dict) -> None:
        completion = self.realtime.completion(response)
        response_id = completion.response_id
        origins = self._cp_response_origins
        origin = (origins or {}).get(response_id)
        if response_id is None and origin is None and origins:
            pending = [(key, value) for key, value in origins.items() if value.completion_status is None]
            if not pending:
                return
            if len(origins) == 1:
                response_id, origin = pending[0]
        if origin is not None and origin.completion_status is not None:
            return
        output_items = completion.output
        text = extract_response_text(output_items)
        tool_names = origin.tools.names if origin is not None else self._cp_tools.names
        if (origin is not None or (response_id is None and not origins)) and (
            contains_tool_result_tag(text)
            or (contains_spoken_json_object(text) and not contains_realtime_tool_leak(text, tool_names))
        ):
            self._cp_contaminate_response(text, origin)
        current = not self._cp_swap_settling and (
            (origin is None and response_id is None and not origins)
            or (
                origin is not None
                and response_id == self._cp_active_response_id
                and (origin.generation, origin.caller_turn) == (self._cp_tool_generation(), self._cp_caller_turns)
                and not origin.retired
            )
        )
        if origin is not None:
            origin.completion_status = completion.status
        if not current:
            try:
                if origin is not None and not origin.audio_admitted and origin.playback is None:
                    ws = self.provider_ws
                    for item in output_items:
                        content = item.get("content", [])
                        if (
                            item.get("type") == "message"
                            and item.get("role") == "assistant"
                            and item.get("id")
                            and content
                            and content[0].get("type") == "output_audio"
                        ):
                            await send_truncate(ws, TruncateResponse(item["id"], 0), self._cp_label, self.realtime.send)
            finally:
                with contextlib.suppress(Exception):
                    await self._cp_record_response_usage(completion)
                await self._cp_record_interrupted_response_history(completion.output, origin)
            return
        if origin is not None and completion.status is CompletionStatusEnum.COMPLETED:
            origin.control = completion.control
            if completion.control is not None:
                self._cp_caller_intent = completion.control.intent
                self._cp_verdict_applied_turn = self._cp_caller_turns
        generation = origin.generation if origin is not None and completion.response_id else -1
        turn = self.turn
        caller_turn = self._cp_caller_turns

        def current_response() -> bool:
            return (
                self.turn is turn
                and caller_turn == self._cp_caller_turns
                and not self._cp_call_over
                and (
                    self._cp_response_origin_is_current(origin) if origin is not None else not self._cp_response_origins
                )
            )

        self.turn.mark_provider_event("response.done")
        is_greeting = self.state.waiting_for_initial_greeting
        produced = False
        kb_query: str | None = None
        verdict = TurnVerdictEnum.COMPLETE
        unverified_denial: str | None = None
        spoken_denial = ""
        response_text = ""
        try:
            if origin is not None and origin is self._cp_route_notice_origin:
                produced = await self._cp_deliver_route_notice(completion)
                verdict = TurnVerdictEnum.COMPLETE if produced else TurnVerdictEnum.EMPTY
                response_text = ROUTE_UNAVAILABLE_LINE if produced else ""
            else:
                out = await process_response_output(
                    completion,
                    self._cp_tools,
                    lambda call: self._cp_spawn_tool_call(call, generation),
                    log_id=self._cp_label,
                )
                if not current_response():
                    await self._cp_record_interrupted_response_history(completion.output, origin)
                    return
                if origin is not None:
                    origin.dispatched_tool = out.dispatched_tool
                    if out.dispatched_tool and self._cp_turn_settled_by is origin:
                        self._cp_reopen_answer(origin)
                kb_query = self._cp_kb_recovery_query(out.narrated_search)
                response_text = out.text
                heard = self.turn.audio_reaches_caller()
                if out.narrated_search:
                    self._cp_compensate(CompensationEnum.KB_NATIVE_SEARCH_SKIPPED, "narrated_not_executed")
                contaminated = self.provider_ws is not None and self.provider_ws is self._cp_contaminated_ws
                verdict = (
                    TurnVerdictEnum.FABRICATED if contaminated else out.verdict(heard, self.turn.was_interrupted())
                )
                if verdict is TurnVerdictEnum.TRUNCATED:
                    signal = "status" if out.status is CompletionStatusEnum.INCOMPLETE else "text_shape"
                    logger.info(f"{self._cp_label} - truncated response detected by {signal}")
                if out.speech_cut:
                    logger.info(
                        f"{self._cp_label} - response {completion.status}: "
                        f"reason={completion.cancellation} error={completion.error!r}"
                    )
                    if origin is not None:
                        if self._cp_turn_settled_by is origin:
                            self._cp_reopen_answer(origin)
                        if origin.playback is not None and self.turn.releasing_audio is None:
                            self._cp_recover_interrupted_history(origin, None)
                if verdict is TurnVerdictEnum.EMPTY:
                    logger.info(
                        f"{self._cp_label} - empty response: status={completion.status} "
                        f"cancellation={completion.cancellation} error={completion.error!r} "
                        f"items={completion.item_shapes} text_chars={len(out.text)} heard={heard}"
                    )
                announced_handoff = self.assistant_config.teammates and HANDOFF_RECHECK_PATTERN.search(out.text)
                if (
                    not contaminated
                    and not announced_handoff
                    and self.turn.releasing_audio is None
                    and not self.turn.release_failed
                    and out.answered_the_caller(self.turn.audio_forwarded)
                ):
                    self._cp_mark_turn_answered(self._cp_response_turn)
                    self._cp_turn_settled_by = origin
                produced = not contaminated and out.produced_real_turn(heard)
                interrupted = self.turn.was_interrupted() or contaminated or verdict is TurnVerdictEnum.TRUNCATED
                committable = out.text if heard and not self.turn.was_interrupted() and not out.speech_cut else ""
                if origin is not None and origin.contaminated:
                    committable = origin.history.content if origin.history is not None else ""
                self._cp_settle_correction(out, heard, committable)
                unverified_denial = None if self.turn.routing_pending else self._cp_denial_to_verify(out, committable)
                spoken_denial = committable if unverified_denial else ""
                if announced_handoff:
                    unverified_denial = None
                    produced = False
                    if self.turn.leak_guard.suppress_audio:
                        committable = ""
                elif self.turn.denial_suppressed:
                    unverified_denial = None
                    committable = ""
                    if (
                        not self.turn.routing_pending
                        and await self._cp_replace_suppressed_denial(
                            out.text if completion.status is CompletionStatusEnum.COMPLETED else ""
                        )
                        and current_response()
                    ):
                        produced = True
                        self._cp_mark_turn_answered(self._cp_response_turn)
                if not current_response():
                    await self._cp_record_interrupted_response_history(completion.output, origin)
                    return
                if committable and not self.turn.hold_commit(committable, out.citations or None, interrupted):
                    self._cp_observe_commit(committable)
                    self._cp_reply_text = committable
                    await self._cp_commit_assistant_turn(committable, out.citations or None, interrupted)
        except Exception:
            logger.exception(f"{self._cp_label} - error handling response.done")
        finally:
            with contextlib.suppress(Exception):
                await self._cp_record_response_usage(completion)
            if current_response():
                self.turn.on_response_done()
                await self._cp_caller_turns_reply_finished()
                if self.state.waiting_for_initial_greeting:
                    await self._cp_arm_greeting_vad()
                    self.state.waiting_for_initial_greeting = False
                    await self._cp_whisper(self.provider_ws, self._cp_greeting_follow_up_whisper())
        if not current_response():
            return
        self._cp_spawn_control_tail(is_greeting, produced, kb_query, verdict, response_text)
        if unverified_denial is not None and not self.turn.routing_pending:
            self.debt.denial_checked = True
            self._cp_spawn_denial_check(unverified_denial, spoken_denial)

    @abstractmethod
    def _cp_opening_line(self) -> str | None: ...

    @property
    def _cp_effective_vad_engine(self) -> VadEngineEnum:
        if self._cp_provider_vad_forced or not self.SUPPORTS_MANUAL_TURNS:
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

    def _cp_grant_hold(self) -> None:
        if self._cp_hold_granted:
            return
        self._cp_hold_granted = True
        self._cp_hold_until = self.clock.now() + LIMITS.HOLD_SILENCE_TIMEOUT
        self._cp_compensate(CompensationEnum.HOLD_GRANTED, f"turn={self._cp_caller_turns}")

    @property
    def _cp_holding(self) -> bool:
        return self.clock.now() < self._cp_hold_until

    async def _cp_answer_an_orphan_turn(self) -> None:
        if not self._cp_owns_caller_turns or self.caller_turn.state not in (
            CallerTurnState.LISTENING,
            CallerTurnState.SELF_SPEAKING,
        ):
            return
        if self.clock.now() > self._cp_orphan_until:
            return
        self._cp_orphan_until = 0.0
        origin = (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)
        pending, sent = self._cp_pending_reply, self._cp_sent_reply
        if self.caller_turn.state is CallerTurnState.SELF_SPEAKING:
            await self._cp_yield_own_speech()
        if (
            origin != (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)
            or pending is not self._cp_pending_reply
            or sent is not self._cp_sent_reply
            or self._cp_orphan_until != 0.0
            or self._cp_call_over
            or self._cp_ending
            or self._cp_caller_voice_active
            or self._cp_session_suspended
        ):
            return
        self.caller_turn.reply_started()
        await self._cp_run_caller_intents([RequestReply(ReplyKindEnum.TURN, False)])

    async def _cp_confirm_provisional_turn(self) -> None:
        if self._cp_owns_caller_turns:
            async with self._caller_turn_lock:
                if self.caller_turn.provisional_pending:
                    self._cp_orphan_until = 0.0
                await self._cp_run_caller_intents(self.caller_turn.confirm_provisional_turn())

    async def _cp_void_provisional_turn(self, reason: WordlessReasonEnum) -> None:
        if self._cp_owns_caller_turns:
            async with self._caller_turn_lock:
                if self.caller_turn.provisional_pending:
                    await self._cp_run_caller_intents(self.caller_turn.void_provisional_turn())
                    await self._cp_retract_provisional_reply(reason)

    async def _cp_retract_provisional_reply(self, reason: WordlessReasonEnum) -> None:
        active = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        held = active is not None and active.provisional
        requested = self._cp_provisional_reply is ProvisionalReplyEnum.REQUESTED
        delayed = self._cp_pending_reply is not None
        logger.info(f"{self._cp_label} - provisional caller turn retracted ({reason.value}); its reply is dropped")
        self._cp_compensate(
            CompensationEnum.PROVISIONAL_TURN_RETRACTED,
            f"turn={self._cp_caller_turns + 1} {reason.value} delayed={delayed} requested={requested} held={held}",
        )
        self._cp_pending_reply = None
        if requested:
            self._cp_provisional_reply = ProvisionalReplyEnum.RETRACTED
            self._cp_reply_awaits_words = False
        async with self._cp_sending():
            await self._cp_withdraw_directives(self.provider_ws)
        if active is None or not held:
            if self.turn.held_deltas:
                self._cp_track_caller_side_task(asyncio.create_task(self._cp_release_patience_now()))
            return
        active.retired = True
        self._cp_active_response_id = None
        ws = self.provider_ws
        discarded = self.turn.discard_reply()
        self.turn.on_response_done()
        for intent in discarded:
            await send_truncate(ws, intent, self._cp_label, self.realtime.send)

    async def _cp_yield_own_speech(self) -> None:
        self._cp_stop_self_speech()
        self.clock.release_audible()
        active = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        if active is not None and active.provisional:
            self._cp_stop_superseded_playback(active)
            await self._cp_discard_queued_playback()
            return
        self._cp_retire_response()
        await self._cp_supersede_playback()

    @property
    def _cp_replay(self) -> CallerReplay:
        if self._cp_caller_replay is None:
            self._cp_caller_replay = CallerReplay(CALLER_REPLAY_SECONDS)
        return self._cp_caller_replay

    def _cp_rebase_caller_turns(self) -> None:
        self.caller_turn.session_replaced()
        self._cp_provisional_reply = ProvisionalReplyEnum.NONE
        self._cp_reply_awaits_words = False

    async def _cp_replay_caller_audio(self, ws: Any) -> bool:
        async with self._caller_turn_lock:
            self._cp_replay.session_replaced()
            segments = self._cp_replay.segments()
            for segment in segments:
                for frame in segment.frames:
                    await self._cp_leg_forward_caller_pcm(frame, segment.rate)
                if segment.committed:
                    await self._cp_send_provider(ws, {"type": "input_audio_buffer.commit"})
            self._cp_session_suspended = False
            request, self._cp_reply_after_resume = self._cp_reply_after_resume, None
            committed = [segment for segment in segments if segment.committed]
            if committed:
                seconds = sum(frame_seconds(frame, segment.rate) for segment in committed for frame in segment.frames)
                self._cp_compensate(
                    CompensationEnum.CALLER_AUDIO_REPLAYED,
                    f"commits={len(committed)} seconds={seconds:.1f}",
                )
                if not self.caller_turn.provisional_pending:
                    self._cp_owe_the_caller()
                await self._cp_run_caller_intent(request or RequestReply(ReplyKindEnum.TURN, False))
            return bool(committed)

    def _cp_init_caller_turns(self) -> None:
        self.caller_turn = CallerTurnEngine(
            clock=self.clock.now,
            echo_free_input=self._cp_leg_echo_free_input,
            reasks_unanswered_requests=not self.realtime.coalesces_reply_requests,
        )
        self._cp_provisional_reply = ProvisionalReplyEnum.NONE
        if self._caller_side_tasks is None:
            self._caller_side_tasks = {}
        if self._caller_turn_lock is None:
            self._caller_turn_lock = asyncio.Lock()

    def _cp_track_caller_side_task(self, task: asyncio.Task) -> None:
        if self._caller_side_tasks is None:
            self._caller_side_tasks = {}
        self._caller_side_tasks[task] = None
        task.add_done_callback(self._cp_forget_caller_side_task)

    def _cp_forget_caller_side_task(self, task: asyncio.Task) -> None:
        if self._caller_side_tasks is not None:
            self._caller_side_tasks.pop(task, None)

    def _cp_reply_request_is_current(self, ws: Any, origin: ReplyRequestOrigin) -> bool:
        return (
            ws is self.provider_ws
            and origin is self._cp_pending_reply
            and (origin.generation, origin.caller_turn) == (self._cp_tool_generation(), self._cp_caller_turns)
            and not self._cp_call_over
            and not self._cp_ending
            and not self._cp_caller_voice_active
            and not self._cp_session_suspended
        )

    def _cp_request_reply_later(self, command: dict, delay_seconds: float) -> None:
        ws = self.provider_ws
        origin = ReplyRequestOrigin(self._cp_tool_generation(), self._cp_caller_turns)
        self._cp_pending_reply = origin

        async def request() -> None:
            try:
                await self.clock.wait(delay_seconds)
                if not self._cp_reply_request_is_current(ws, origin):
                    self._cp_compensate(CompensationEnum.REPLY_REQUEST_SUPERSEDED, f"turn={origin.caller_turn}")
                    return
                if self._cp_owns_caller_turns:
                    self.caller_turn.reply_requested()
                await self._cp_send_reply_request(ws, command)
            finally:
                if self._cp_pending_reply is origin:
                    self._cp_pending_reply = None

        self._cp_track_caller_side_task(asyncio.create_task(request()))

    async def _cp_send_reply_request(self, ws: Any, command: dict) -> bool:
        armed = self._cp_reply_awaits_words
        self._cp_arm_words_hold()
        sent = await self._cp_send_provider(ws, command)
        if not sent:
            self._cp_reply_awaits_words = armed
        if sent and self._cp_owns_caller_turns and self.caller_turn.provisional_pending:
            self._cp_provisional_reply = ProvisionalReplyEnum.REQUESTED
        return sent

    def _cp_will_redrive_cancelled(self) -> bool:
        if self._cp_caller_voice_active or (self._cp_owns_caller_turns and self.caller_turn.provisional_pending):
            return False
        return self.debt.can_redrive_cancelled

    def _cp_cancel_caller_turn_tasks(self) -> None:
        self._cp_pending_reply = None
        for task in self._caller_side_tasks or ():
            if not task.done():
                task.cancel()

    async def _cp_caller_turns_reply_started(self) -> None:
        if not self._cp_owns_caller_turns:
            return
        async with self._caller_turn_lock:
            self.caller_turn.reply_started()

    async def _cp_caller_vad_event(self, event: VadEvent) -> None:
        if not self._cp_owns_caller_turns:
            return
        self.tape.note_vad(self.clock.now(), self._cp_caller_turns, event.value)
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
        self.tape.note_playout(self.clock.now(), self._cp_caller_turns, active)
        async with self._caller_turn_lock:
            engine = self.caller_turn
            if active:
                engine.playout_started()
                return
            intents = engine.playout_finished()
            self._cp_reply_reference = (self._cp_reply_text, self.clock.now() + SELF_ECHO_TAIL_SECONDS)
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
            await self._cp_run_caller_intents(self.caller_turn.self_speech_finished())

    @abstractmethod
    async def _cp_reset_caller_voice_source(self) -> None: ...

    async def _cp_run_caller_intents(self, intents: list[CallerIntent]) -> None:
        for intent in intents:
            await self._cp_run_caller_intent(intent)

    async def _cp_run_caller_intent(self, intent: CallerIntent) -> None:
        match intent:
            case ForwardCallerAudio():
                self._cp_replay.forwarded(intent.frames, intent.rate, intent.speech_frames)
                if not self._cp_session_suspended:
                    for frame in intent.frames:
                        await self._cp_leg_forward_caller_pcm(frame, intent.rate)
            case ScoreEndpoint():
                self._cp_track_caller_side_task(asyncio.create_task(self._cp_score_endpoint(self.caller_turn, intent)))
            case MarkSpeechStopped():
                self.state.turn_latency.vad_window_ms = intent.silence_window_ms
                self.state.turn_latency.mark_speech_stopped(intent.at)
            case CommitCallerTurn():
                if not intent.provisional:
                    self._cp_owe_the_caller()
                logger.info(
                    f"{self._cp_label} - caller turn {self._cp_caller_turns + 1} "
                    f"{'provisionally ' if intent.provisional else ''}committed: "
                    f"reason={intent.reason.value} rescores={intent.rescores}"
                )
                self.tape.note_commit(
                    self.clock.now(),
                    self._cp_caller_turns + 1,
                    intent.reason.value,
                    intent.provisional,
                    intent.vad_closed_at,
                )
                self._cp_replay.committed()
                if not self._cp_session_suspended:
                    await self._cp_send_provider(self.provider_ws, {"type": "input_audio_buffer.commit"})
                self._cp_words_owed = True
                if not intent.provisional:
                    self._cp_count_caller_turn(intent.reason, intent.rescores)
                    self._cp_cap_cut_pending = intent.reason is EndpointReasonEnum.CAP
                    record_caller_turn(intent)
            case ConfirmCallerTurn():
                self._cancel_pending_control()
                if self._cp_reply_waits_for_control:
                    self.turn.routing_pending = True
                self._cp_owe_the_caller()
                self.tape.note_confirm(self.clock.now(), self._cp_caller_turns, intent.reason.value)
                self._cp_count_caller_turn(intent.reason, intent.rescores)
                record_caller_turn(intent)
                self._cp_leg_note_confirmed_talk_over(intent.spoke_at)
                self._cp_provisional_reply = ProvisionalReplyEnum.NONE
                active = (self._cp_response_origins or {}).get(self._cp_active_response_id)
                if active is not None:
                    active.provisional = False
            case YieldOwnSpeech():
                await self._cp_yield_own_speech()
            case RequestReply():
                if self._cp_session_suspended:
                    self._cp_reply_after_resume = intent
                    return
                if (
                    self.assistant_config.teammates
                    and not self.realtime.native_turns
                    and intent.kind is ReplyKindEnum.TURN
                    and not self.caller_turn.provisional_pending
                ):
                    self.turn.routing_pending = True
                    self._cp_owe_the_caller()
                if intent.kind is ReplyKindEnum.TURN and intent.endpoint_uncertain:
                    self._cp_compensate(CompensationEnum.ENDPOINT_UNCERTAIN, f"turn={self._cp_caller_turns}")
                    command = endpoint_uncertain_command()
                else:
                    command = {"type": "response.create"}
                if (
                    intent.kind is ReplyKindEnum.TURN
                    and self.realtime.spaces_reply_requests
                    and CONFIG.MANUAL_REPLY_DELAY_MS > 0
                ):
                    self._cp_request_reply_later(command, CONFIG.MANUAL_REPLY_DELAY_MS / 1000)
                else:
                    sent = await self._cp_send_reply_request(self.provider_ws, command)
                    if sent and intent.kind is ReplyKindEnum.REASK:
                        logger.info(f"{self._cp_label} - manual turn stalled, re-asked once")
            case NotifyCallerSpeaking():
                if intent.speaking:
                    self._cp_note_caller_onset()
                    await self._cp_leg_speech_started()
                else:
                    await self._cp_leg_speech_stopped()
            case StopSelfSpeech():
                if await self._cp_abort_self_speech():
                    self.clock.release_audible()
            case ResetCallerVoiceSource():
                await self._cp_reset_caller_voice_source()
            case ProvisionalTurnLapsed():
                self._cp_orphan_until = self.clock.now() + ORPHAN_TRANSCRIPT_WINDOW_MS / 1000
                if self._cp_provisional_reply is ProvisionalReplyEnum.REQUESTED:
                    self._cp_replay.settled()
                await self._cp_retract_provisional_reply(WordlessReasonEnum.MISSING)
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
        scoring_started = self.clock.now()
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
        scored_at = self.clock.now()
        self.tape.note_eou(
            scored_at,
            self._cp_caller_turns + 1,
            intent.score_id,
            intent.rung,
            intent.threshold,
            decision.probability,
            decision.complete,
            int((scored_at - scoring_started) * 1000),
        )
        async with self._caller_turn_lock:
            scored = engine.endpoint_scored(intent.score_id, decision.complete, decision.probability)
            if engine is self.caller_turn:
                self.state.caller_eou_score_rungs[f"{intent.rung}:{decision.probability:.1f}"] += 1
                await self._cp_run_caller_intents(scored)

    def _cp_sending(self) -> asyncio.Lock:
        if self._cp_send_lock is None:
            self._cp_send_lock = asyncio.Lock()
        return self._cp_send_lock

    async def _cp_send_provider(self, ws: Any, payload: dict) -> bool:
        async with self._cp_sending():
            return await self._cp_send_provider_sequence(ws, payload)

    async def _cp_send_provider_sequence(self, ws: Any, payload: dict) -> bool:
        if ws is None or ws.state.name != "OPEN":
            return False
        coalesced = False
        if payload.get("type") == "response.create" and self.realtime.coalesces_reply_requests:
            sent = self._cp_sent_reply
            same_request = (
                sent is not None
                and sent[0] is ws
                and (sent[1].generation, sent[1].caller_turn) == (self._cp_tool_generation(), self._cp_caller_turns)
            )
            if not same_request:
                self.turn.reply_requests_outstanding = 0
            elif (
                self.turn.reply_requests_outstanding
                and self.clock.now() - self.turn.last_response_request_monotonic < TIMEOUTS.PROVIDER_QUIET_DEADLINE
            ):
                coalesced = True
        if payload.get("type") == "response.create" and self._cp_route_repaired_turn == self._cp_caller_turns:
            if self.debt.answered_turn == self._cp_caller_turns:
                return False
            payload = route_recovery_command()
        if payload.get("type") == "response.create" and ws is self._cp_contaminated_ws:
            return False
        if payload.get("type") == "response.create" and self._cp_route_repaired_turn == self._cp_caller_turns:
            self.debt.continuation_expected = True
        context = self.realtime.reply_context(payload)
        payload = context.request
        adopted = self.provider_ws
        origin = None
        if payload.get("type") == "response.create":
            origin = ReplyRequestOrigin(self._cp_tool_generation(), self._cp_caller_turns)
            self._cp_pending_reply = origin
        try:
            if payload.get("type") == "input_audio_buffer.commit":
                self._cp_route_repaired_turn = -1
                self._cp_sent_reply = None
                await self._cp_withdraw_directives(ws)
            if context.evidence is not None:
                if not await self._cp_inject_context(ws, f"{CONTEXT_PREFIX} {context.evidence}"):
                    return False
                if self._cp_request_outdated(origin, adopted):
                    return False
            if context.directive is not None:
                if not await self._cp_send_directive(ws, context.directive):
                    return False
                if self._cp_request_outdated(origin, adopted):
                    return False
            if coalesced:
                self._cp_compensate(CompensationEnum.REPLY_REQUEST_WITHHELD, f"turn={self._cp_caller_turns}")
                return False
            if origin is not None and ws is self.provider_ws and self._cp_owns_caller_turns:
                self._cp_replay.requested()
            if origin is not None and ws is self.provider_ws:
                self._cp_sent_reply = (ws, origin)
                self.turn.mark_response_requested()
                self.tape.note_request(self.clock.now(), self._cp_caller_turns)
            await self.realtime.send(ws, payload)
            self._cp_note_sent(str(payload.get("type")))
        finally:
            if origin is not None and self._cp_pending_reply is origin:
                self._cp_pending_reply = None
        return True

    async def _cp_negotiate_caller_voice_source(self, voice_events: bool, echo_free_input: bool) -> None:
        self.caller_turn.echo_free_input = echo_free_input
        if self._cp_owns_caller_turns and not voice_events:
            self.realtime = get_voice_provider(VadEngineEnum.SERVER_VAD)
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
        else:
            self._cp_note_caller_onset()
            await self._cp_leg_speech_started()
        async with self._cp_sending():
            await self._cp_withdraw_directives(self.provider_ws)

    async def _cp_provider_speech_stopped(self) -> None:
        if not self._idle_nudge_in_flight:
            if not self._cp_owns_caller_turns:
                self.state.turn_latency.mark_speech_stopped(self.clock.now())
            await self._cp_leg_speech_stopped()
            if self._cp_reply_waits_for_control:
                self.turn.routing_pending = True
                self._cp_owe_the_caller()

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
        if engine is not VadEngineEnum.MANUAL and not self.SUPPORTS_MANUAL_TURNS:
            logger.warning(
                f"{self._cp_label} - manual turns have no caller-voice source on this leg — using {engine.value}"
            )
        return self.realtime.turn_detection(engine)

    async def _cp_open_session(self, ws: Any) -> None:
        opening_line = self._cp_opening_line() or None
        await self._cp_send_session_config(ws, opening_line)
        if opening_line is not None:
            await self._cp_await_session_ack()
            await self._cp_trigger_opening_line(ws, opening_line)

    async def _cp_send_session_config(self, ws: Any, opening_line: str | None) -> None:
        if opening_line is None:
            await self._cp_push_session(ws, self._cp_turn_detection(), self.system_message)
            return
        self._cp_reply_text = opening_line
        await self._cp_push_session(ws, None, build_opening_prompt(self.system_message, opening_line))

    async def _cp_trigger_opening_line(self, ws: Any, message: str) -> None:
        logger.info(f"{self._cp_label} - triggering opening line: {message[:100]}")
        self.state.waiting_for_initial_greeting = True
        self._cp_owe_the_caller()
        await self._cp_send_provider(ws, trigger_response())

    async def _cp_enable_caller_vad(self) -> None:
        await self._cp_push_active_config()

    async def _cp_push_active_config(self) -> None:
        if self.provider_ws is not None:
            await self._cp_push_session(self.provider_ws, self._cp_turn_detection(), self.system_message)

    @abstractmethod
    async def _cp_apply_escalate(self) -> None: ...

    @abstractmethod
    async def _cp_send_audio_chunk(self, pcm: bytes, rate: int) -> bool: ...

    @abstractmethod
    async def _cp_dispatch_provider_event(self, raw_message: str | bytes | dict) -> None: ...

    @property
    @abstractmethod
    def _cp_vector_store_id(self) -> str | None: ...

    @property
    def _cp_reply_waits_for_control(self) -> bool:
        return bool(self.assistant_config.teammates) and not self.realtime.native_turns

    @property
    def _cp_rescue_store_id(self) -> str | None:
        return self._cp_vector_store_id if self.realtime.answers_off_band else None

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

    @property
    def _cp_ending(self) -> bool:
        return False

    @property
    def _cp_can_escalate(self) -> bool:
        return False

    @property
    def _reflex_session_live(self) -> bool:
        return (
            not self.state.finalized
            and not self._cp_ending
            and not self.state.monitoring
            and self.provider_ws is not None
        )

    async def _cp_on_receive_fatal(self) -> None:
        return

    def _cp_leg_note_confirmed_talk_over(self, spoke_at: float) -> None:
        return None

    async def _cp_provider_availability_changed(self) -> None:
        return

    async def _cp_close_provider(self) -> None:
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        if (
            origin is not None
            and origin.playback is not None
            and (origin.completion_status is None or origin.playback.queued_until > self.clock.now())
        ):
            self._cp_retire_response()
        ws = self.provider_ws
        self.provider_ws = None
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()
        task = self._cp_provider_task
        if task is not None and task is not asyncio.current_task():
            _, pending = await asyncio.wait({task}, timeout=REALTIME_WS.CLOSE_TIMEOUT)
            if pending:
                logger.warning(f"{self._cp_label} - provider drain timed out; cancelling undelivered work")
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _cp_provider_drained(self) -> None:
        task = self._cp_provider_task
        if task is None:
            return
        await asyncio.wait({task})
        if not task.cancelled():
            task.result()

    async def _cp_pump_provider(self) -> None:
        while not self.state.finalized:
            ws = self.provider_ws
            if ws is None:
                break
            try:
                async for raw_message in ws:
                    if ws is not self.provider_ws:
                        event = provider_event(raw_message)
                        if event.get("type") != "response.done" or self.realtime.completion(event).response_id is None:
                            continue
                    await self._cp_dispatch_provider_event(raw_message)
                    if self.state.finalized:
                        return
                    if self._reconnect_requested:
                        break
            except Exception:
                logger.exception(
                    f"{self._cp_label} - provider receive loop error "
                    f"(sent: {self._cp_recent_traffic(self._cp_recent_sends)}; "
                    f"received: {self._cp_recent_traffic(self.turn.recent_provider_events)})"
                )
                if ws is not self.provider_ws:
                    continue
                await self._cp_provider_availability_changed()
                if not self._reconnect_requested:
                    await self._cp_on_receive_fatal()
                    return
            if ws is not self.provider_ws:
                continue
            if not self._reconnect_requested:
                await self._cp_provider_availability_changed()
                logger.info(
                    f"{self._cp_label} - provider socket closed "
                    f"(finalized={self.state.finalized} owed={bool(self.debt.owed_since)})"
                )
                if not self.state.finalized:
                    await self._cp_on_receive_fatal()
                break
            if not self.state.finalized:
                await self._cp_reconnect_session()

    async def _cp_detach_replaced_session(self) -> None:
        old = self.provider_ws
        self.provider_ws = None
        await self._cp_provider_availability_changed()
        if old is not None:
            with contextlib.suppress(Exception):
                await old.close()

    async def _cp_connect_fresh_session(self) -> Any:
        return await self.realtime.open_session(self, connect_realtime_ws)

    async def _cp_abandon_fresh_session(self, connecting: asyncio.Task) -> None:
        connecting.cancel()
        [ws] = await asyncio.gather(connecting, return_exceptions=True)
        if ws is not None and not isinstance(ws, BaseException):
            with contextlib.suppress(Exception):
                await ws.close()

    async def _cp_reconnect_session(self) -> None:
        self._reconnect_requested = False
        self.debt.note_reconnect()
        logger.warning(
            f"{self._cp_label} - reconnecting realtime session ({self.debt.reconnects}/{LIMITS.MAX_CONSECUTIVE_RECONNECTS})"
        )
        self._cp_session_suspended = self._cp_owns_caller_turns
        self._cp_reply_after_resume = None
        try:
            await self._cp_resume_in_a_fresh_session()
        finally:
            self._cp_session_suspended = False

    def _cp_cut_opening_line(self) -> str | None:
        if self._cp_caller_turns or not self.state.waiting_for_initial_greeting:
            return None
        return self._cp_opening_line() or None

    def _cp_reply_owed(self) -> bool:
        return self.debt.answered_turn != self._cp_caller_turns and (
            self._cp_caller_turns > 0 or self.debt.owed or self.debt.remedy_attempted
        )

    def _cp_last_caller_row_unanswered(self) -> bool:
        return (
            last_caller_sequence(self.state.messages) is not None
            and self.debt.answered_turn < self._cp_last_accepted_turn
        )

    def _cp_conversation_awaits_a_reply(self) -> bool:
        return self._cp_last_caller_row_unanswered() or not self._cp_caller_turns

    async def _cp_resume_in_a_fresh_session(self) -> None:
        opening_line = self._cp_cut_opening_line()
        greeting_spoken_over = self.state.waiting_for_initial_greeting and opening_line is None
        self._cp_retire_response_at_reconnect()
        for origin in (self._cp_response_origins or {}).values():
            if origin.history is not None and origin.history_sequence is None:
                await self._cp_record_interrupted_response_history((), origin)
        await self._cp_detach_replaced_session()
        connecting = asyncio.create_task(self._cp_connect_fresh_session())
        if greeting_spoken_over:
            self._cp_remember_whisper(self._cp_greeting_follow_up_whisper())
        resuming = False
        try:
            if opening_line is None and self._cp_reply_owed():
                await self._cp_play_filler(RECONNECT_BRIDGE_LINE)
            if opening_line is None:
                await self._cp_drain_history()
            resuming = not self._cp_call_over
        finally:
            if not resuming:
                await self._cp_abandon_fresh_session(connecting)
        if not resuming:
            return

        self.turn = TurnEngine(self.clock.now)
        if self._cp_retired_playback is None:
            self._cp_retired_playback = []
        for origin in (self._cp_response_origins or {}).values():
            origin.retired = True
            if origin.playback is not None:
                self._cp_retired_playback.append(origin)
        self._cp_response_origins = None
        self._cp_active_response_id = None
        self._cp_cancel_caller_turn_tasks()
        self._cp_rebase_caller_turns()
        self._cp_reset_pending_control()
        self.state.waiting_for_initial_greeting = False
        self._idle_reengaged = False

        ws = None
        try:
            ws = await connecting
            if self._cp_call_over:
                await ws.close()
                return
            prefetch = self._cp_tool_prefetch
            if prefetch is not None and not prefetch.done():
                await asyncio.wait((prefetch,), timeout=TOOL_SELECTION_DEADLINE)
            if self._cp_call_over:
                await ws.close()
                return
            await self._cp_send_session_config(ws, opening_line)
            if not await self._cp_restore_conversation(ws, opening_line is not None):
                raise ConnectionError("Could not restore conversation history")
            if self._cp_call_over:
                await ws.close()
                return
            self.provider_ws = ws
            self._cp_transcription = None
            self._cp_contaminated_ws = None
            if opening_line is not None:
                self._cp_greeting_vad_armed = False
                self.state.waiting_for_initial_greeting = True
            replayed = await self._cp_replay_caller_audio(ws)
            if opening_line is not None and not replayed:
                await self._cp_trigger_opening_line(ws, opening_line)
            owes_a_turn = (
                opening_line is None
                and not replayed
                and self._cp_reply_owed()
                and self._cp_conversation_awaits_a_reply()
            )
            if owes_a_turn:
                self._cp_owe_the_caller()
                if (
                    self._cp_last_caller_text()
                    and self.assistant_config.teammates
                    and self._cp_route_repaired_turn != self._cp_caller_turns
                ):
                    self._launch_control_decision(list(self.state.messages), TurnPlacementEnum.NEW_TURN)
                prefetched = self._cp_prefetched_tool_result()
                if self._cp_route_repaired_turn == self._cp_caller_turns:
                    command = route_recovery_command()
                elif prefetched is not None:
                    command = tool_grounded_recovery_command(prefetched[1], self._cp_spoken_this_turn())
                else:
                    command = {"type": "response.create"}
                await self._cp_redrive_answer(ws, command, None)
            if self._cp_call_over:
                self.provider_ws = None
                await ws.close()
                return
            await self._cp_provider_availability_changed()
        except Exception:
            if self.provider_ws is ws:
                self.provider_ws = None
            if ws is not None:
                with contextlib.suppress(Exception):
                    await ws.close()
            logger.exception(f"{self._cp_label} - reconnect could not resume a fresh session → ending")
            await self._cp_on_reopen_failure()

    async def _cp_restore_conversation(self, ws: Any, opening_cut: bool) -> bool:
        if not self.realtime.keeps_conversation:
            return True
        rows = self.state.messages
        if opening_cut:
            replies_before, whispers = 0, []
        elif self._cp_last_caller_row_unanswered():
            replies_before, whispers = last_caller_sequence(rows) + 1, self._cp_standing_whispers or []
        else:
            replies_before, whispers = len(rows), self._cp_standing_whispers or []
        for item in replayed_conversation(rows, whispers, self.realtime.assistant_text_type, replies_before):
            if not await self._cp_send_item(ws, item):
                return False
        return True

    def _cp_remember_whisper(self, text: str) -> None:
        if self._cp_standing_whispers is None:
            self._cp_standing_whispers = []
        self._cp_standing_whispers.append(StandingWhisper(text, len(self.state.messages), self._cp_caller_turns))

    async def _cp_whisper(self, ws: Any, text: str) -> bool:
        self._cp_remember_whisper(text)
        if not self.realtime.keeps_conversation:
            return ws is not None and ws.state.name == "OPEN"
        return await self._cp_inject_context(ws, f"{WHISPER_PREFIX} {text}")

    async def _cp_on_reopen_failure(self) -> None:
        self.state.finalized = True

    def _cp_stop_self_speech(self) -> bool:
        if self._cp_self_speech is None:
            return False
        self._cp_self_speech_aborted = True
        if self._cp_injected_playback is not None:
            self._cp_injected_playback.stop(self.clock.now())
        return True

    async def _cp_on_response_created(self, response: dict) -> None:
        started = self.realtime.start(response)
        self.tape.note_response(self.clock.now(), self._cp_caller_turns, started.response_id)
        self._cp_note_response_started(started.response_id)
        await self._cp_caller_turns_reply_started()

    def _cp_note_response_started(self, response_id: str | None) -> None:
        if self._cp_response_origins is None:
            self._cp_response_origins = {}
        if response_id is not None and response_id in self._cp_response_origins:
            return
        if self._cp_provider_continues_its_turn() and self.debt.answered_turn == self._cp_caller_turns:
            self._cp_compensate(CompensationEnum.PROVIDER_CONTINUED_TURN, f"turn={self._cp_caller_turns}")
            self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.PROVIDER_CONTINUED)
            previous = self._cp_turn_settled_by
            if previous is not None:
                self._cp_reopen_answer(previous)
        for previous in self._cp_playback_origins():
            if (
                previous.completion_status is not None
                and previous.playback is not None
                and previous.playback.queued_until <= self.clock.now()
            ):
                previous.playback.pcm.clear()
        provisional = self._cp_provisional_reply is ProvisionalReplyEnum.REQUESTED
        self._cp_provisional_reply = ProvisionalReplyEnum.NONE
        self.turn.on_response_started()
        self.state.response_start_offset_ms = None
        self._cp_active_response_id = response_id
        self._cp_response_origins[response_id] = ResponseOrigin(
            -1 if self._cp_swap_settling else self._cp_tool_generation(),
            self._cp_caller_turns,
            self._cp_tools,
            ResponsePurposeEnum.CONTROL
            if self._cp_route_repaired_turn == self._cp_caller_turns
            else ResponsePurposeEnum.ANSWER,
            provisional=provisional,
        )
        if self._cp_route_repaired_turn == self._cp_caller_turns:
            self._cp_route_notice_origin = self._cp_response_origins[response_id]
            self.turn.routing_pending = True
        if self._cp_owns_caller_turns and self._cp_caller_speaking:
            self.turn.condemn_response = True
        if (
            self._cp_caller_turns in (self.debt.answered_turn, self._cp_off_band_turn)
            and not (self._cp_owns_caller_turns and self.caller_turn.state is CallerTurnState.AWAITING_REPLY)
            and not provisional
            and not self.state.waiting_for_initial_greeting
            and not self._pending_post_swap_reply
            and not self._cp_swap_settling
            and not self.debt.continuation_expected
        ):
            self.turn.condemn_response = True
        self.debt.continuation_expected = False
        self._cp_response_turn = self._cp_caller_turns
        if self._cp_reply_awaits_words:
            self._cp_reply_awaits_words = False
            self.turn.awaiting_words = True
            self._launch_words_wait(response_id)

    def _cp_provider_continues_its_turn(self) -> bool:
        requested = self.turn.take_reply_request()
        if not self.realtime.continues_turns:
            return False
        previous = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        return (
            not requested
            and self._cp_owns_caller_turns
            and self._cp_off_band_turn != self._cp_caller_turns
            and previous is not None
            and previous is self._cp_turn_settled_by
            and previous.caller_turn == self._cp_caller_turns
        )

    def _cp_response_event_is_current(self, response: dict) -> bool:
        kind = response.get("type", "")
        response_id = response.get("response_id")
        if not kind.startswith("response.") or kind == "response.done":
            return True
        if kind == "response.created":
            started = self.realtime.start(response)
            response_id = started.response_id
            if started.origin is not None and (started.origin.generation, started.origin.caller_turn) != (
                self._cp_tool_generation(),
                self._cp_caller_turns,
            ):
                if self._cp_response_origins is None:
                    self._cp_response_origins = {}
                if response_id not in self._cp_response_origins:
                    self._cp_response_origins[response_id] = ResponseOrigin(
                        started.origin.generation,
                        started.origin.caller_turn,
                        self._cp_tools,
                        ResponsePurposeEnum.ANSWER,
                        retired=True,
                    )
                    self.turn.take_reply_request()
                return False
            known = response_id is not None and response_id in (self._cp_response_origins or {})
            current = self._cp_created_response_is_current(response_id)
            if not current and not known:
                self.turn.take_reply_request()
            return current
        if self._cp_swap_settling:
            return False
        if not response_id:
            if self._cp_response_origins and len(self._cp_response_origins) > 1:
                return False
            response_id = self._cp_active_response_id
            if not self._cp_response_origins:
                return True
        origin = (self._cp_response_origins or {}).get(response_id)
        return (
            origin is not None
            and not origin.retired
            and origin.completion_status is None
            and response_id == self._cp_active_response_id
            and (origin.generation, origin.caller_turn) == (self._cp_tool_generation(), self._cp_caller_turns)
        )

    def _cp_created_response_is_current(self, response_id: str | None) -> bool:
        previous = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        awaiting_tool = (
            previous is not None
            and previous.dispatched_tool
            and (previous.generation, previous.caller_turn) == (self._cp_tool_generation(), self._cp_caller_turns)
            and not self.turn.reply_requests_outstanding
        )
        if self._cp_provisional_reply is ProvisionalReplyEnum.RETRACTED:
            self._cp_provisional_reply = ProvisionalReplyEnum.NONE
            if self._cp_response_origins is None:
                self._cp_response_origins = {}
            self._cp_response_origins.setdefault(
                response_id,
                ResponseOrigin(
                    self._cp_tool_generation(),
                    self._cp_caller_turns,
                    self._cp_tools,
                    ResponsePurposeEnum.ANSWER,
                    retired=True,
                ),
            )
            return False
        if self._cp_uncertain_transcript_turn == self._cp_caller_turns:
            return False
        if (
            awaiting_tool
            or (self.provider_ws is not None and self.provider_ws is self._cp_contaminated_ws)
            or (self._cp_route_repaired_turn == self._cp_caller_turns and not self.debt.continuation_expected)
        ):
            if self._cp_response_origins is None:
                self._cp_response_origins = {}
            self._cp_response_origins.setdefault(
                response_id,
                ResponseOrigin(
                    self._cp_tool_generation(),
                    self._cp_caller_turns,
                    self._cp_tools,
                    ResponsePurposeEnum.ANSWER,
                    retired=True,
                ),
            )
            return False
        return response_id is None or response_id not in (self._cp_response_origins or {})

    def _cp_on_accepted_caller_turn(self) -> None:
        self._cp_on_caller_turn()
        self._cp_last_accepted_turn = self._cp_caller_turns
        self._cp_last_accepted_answered = False

    def _cp_on_caller_turn(self) -> None:
        self._cp_caller_turns += 1
        self._cp_caller_intent = CallerIntentEnum.UNKNOWN
        self._cancel_intent_preverdict()
        self._cp_drop_tool_prefetch()
        if self._cp_stop_self_speech():
            self.clock.release_audible()
        self._cp_mark_activity()
        self._idle_reengaged = False
        self._cp_owe_the_caller()

    def _cp_response_origin_is_current(self, origin: ResponseOrigin) -> bool:
        return (
            not origin.retired
            and origin is (self._cp_response_origins or {}).get(self._cp_active_response_id)
            and (origin.generation, origin.caller_turn) == (self._cp_tool_generation(), self._cp_caller_turns)
            and not self._cp_swap_settling
        )

    def _cp_capture_tool_authority(self) -> Callable[[], bool]:
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        generation, caller_turn, ws = self._cp_tool_generation(), self._cp_caller_turns, self.provider_ws

        def is_current() -> bool:
            return (
                not self._cp_call_over
                and ws is self.provider_ws
                and ws is not self._cp_contaminated_ws
                and self._cp_route_repaired_turn != caller_turn
                and generation == self._cp_tool_generation()
                and (
                    self._cp_response_origin_is_current(origin)
                    if origin is not None
                    else caller_turn == self._cp_caller_turns
                )
            )

        return is_current

    def _cp_stop_superseded_playback(self, kept: ResponseOrigin | None) -> None:
        for previous in self._cp_playback_origins():
            if (
                previous is not kept
                and previous.playback is not None
                and previous.playback.queued_until > self.clock.now()
            ):
                self._cp_recover_interrupted_history(previous, self.clock.now())

    def _cp_retire_response(self) -> ResponseOrigin | None:
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        self._cp_stop_superseded_playback(origin)
        if origin is not None:
            origin.retired = True
            if origin.playback is not None and (
                origin.completion_status is None or origin.playback.queued_until > self.clock.now()
            ):
                origin.playback.stop(self.clock.now())
                self._cp_recover_interrupted_history(origin, self.clock.now())
        self._cp_active_response_id = None
        return origin

    def _cp_retire_response_at_reconnect(self) -> None:
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        if origin is not None:
            origin.retired = True
            if origin.playback is not None and origin.completion_status is None:
                self._cp_recover_interrupted_history(origin, None)
        self._cp_active_response_id = None

    def _cp_on_caller_speech(self) -> ResponseOrigin | None:
        self.tape.note_speech(self.clock.now(), self._cp_caller_turns)
        self._cp_caller_transcript.speech_started()
        if self._cp_response_origins is None:
            self._cp_response_origins = {}
        origin = self._cp_response_origins.get(self._cp_active_response_id)
        if not self._cp_response_origins and (
            self.turn.audio_forwarded or self.turn.response_in_flight or self.turn.held_deltas
        ):
            origin = ResponseOrigin(
                self._cp_tool_generation(),
                self._cp_caller_turns,
                self._cp_tools,
                ResponsePurposeEnum.ANSWER,
            )
            self._cp_response_origins[self._cp_active_response_id] = origin
        audible = (
            self.turn.still_reaching_the_caller()
            if origin is not None and origin.completion_status is not None
            else self.turn.audio_forwarded
        )
        if (
            origin is not None
            and not origin.retired
            and self.turn.audio_forwarded
            and not self.turn.leak_guard.suppress_audio
            and origin.history is None
        ):
            origin.history = replace(
                MessageBuilder.assistant_message("", audio_offset_ms=self.state.response_start_offset_ms),
                turn=TurnPlacementEnum.NEW_TURN,
            )
        self._cp_retire_response()
        self._cp_caller_turns += 1
        self._cp_caller_intent = CallerIntentEnum.UNKNOWN
        self._cp_drop_tool_prefetch()
        self._cancel_pending_control()
        self.clock.release_audible()
        self._cp_mark_activity()
        self._idle_reengaged = False
        return origin if audible else None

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
        caller_turn = self._cp_caller_turns
        prefetched_tool = self._cp_prefetched_tool_result()
        speculation = self._cp_kb_speculation_key
        ctx = CompletionContext(
            now=self.clock.now(),
            verdict=verdict,
            produced=produced,
            caller_turn=caller_turn,
            suppressed=(
                is_greeting
                or control_acted
                or self._cp_swap_settling
                or not self._reflex_session_live
                or self._cp_caller_speaking
            ),
            route_repaired=self._cp_route_repaired_turn == caller_turn,
            caller_engaged=self._cp_caller_voice_active
            or (self._cp_owns_caller_turns and self.caller_turn.provisional_pending),
            kb_query=kb_query,
            off_band_this_turn=self._cp_off_band_turn == caller_turn,
            kb_recovery_taken=self._cp_kb_recovery_key == (self._cp_tool_generation(), caller_turn),
            side_acted=side_acted,
            response_in_flight=self.turn.response_in_flight,
            tool_in_flight=self.tool_runner.has_in_flight,
            kb_recovery_in_flight=self._cp_kb_recovery_in_flight(),
            tool_prefetched=prefetched_tool is not None,
            speculation_ready=speculation is not None
            and self._cp_kb_speculation_ready(self.provider_ws, speculation[3]),
        )
        action = self.debt.decide_on_completion(ctx)
        if action is CompletionActionEnum.DELIVER_SPECULATION:
            if speculation is not None and await self._cp_deliver_speculation(
                self.provider_ws,
                speculation[3],
                "dead_turn",
            ):
                return
            action = self.debt.decide_on_completion(replace(ctx, speculation_ready=False))
        match action:
            case CompletionActionEnum.REDRIVE_ROUTE:
                await self._cp_redrive_answer(self.provider_ws, route_recovery_command(), None)
            case CompletionActionEnum.CONTINUE_TRUNCATED:
                await self._cp_finish_truncated_answer(response_text)
            case CompletionActionEnum.REDRIVE_CANCELLED:
                self._cp_compensate(
                    CompensationEnum.PROVIDER_CANCELLED_RESPONSE,
                    f"redrive={self.debt.cancelled_redrives} pending={self._cp_pending_caller_text()!r}",
                )
                await self._cp_redrive_answer(self.provider_ws, {"type": "response.create"}, None)
            case CompletionActionEnum.RECOVER_NARRATED_SEARCH if kb_query is not None:
                self._cp_kb_recovery_key = (self._cp_tool_generation(), caller_turn)
                self._cp_compensate(CompensationEnum.KB_DEAD_TURN, f"query={kb_query!r}")
                await self._cp_recover_narrated_search(self.provider_ws, kb_query)
            case CompletionActionEnum.ESCALATE:
                self._cp_compensate(CompensationEnum.DEAD_TURN_ESCALATED, f"pending={self._cp_pending_caller_text()!r}")
                await self._cp_escalate_unresponsive_session()
            case CompletionActionEnum.REDRIVE_TOOL_GROUNDED if prefetched_tool is not None:
                tool_name, result_text = prefetched_tool
                pending = self._cp_pending_caller_text()
                self._cp_compensate(CompensationEnum.TOOL_OFF_BAND_RESULT, f"tool={tool_name} pending={pending!r}")
                command = tool_grounded_recovery_command(result_text, self._cp_spoken_this_turn())
                await self._cp_redrive_answer(self.provider_ws, command, pending)
            case CompletionActionEnum.ESCALATE_FABRICATED:
                self._cp_compensate(
                    CompensationEnum.TOOL_RESULT_FABRICATED,
                    f"pending={self._cp_pending_caller_text()!r}",
                )
                await self._cp_escalate_unresponsive_session()
            case CompletionActionEnum.REPROMPT:
                pending = self._cp_pending_caller_text()
                self._cp_compensate(CompensationEnum.DEAD_TURN_REPROMPT, f"turn_empty pending={pending!r}")
                await self._cp_redrive_answer(
                    self.provider_ws,
                    dead_turn_recovery_command(self.realtime.native_turns),
                    pending,
                )

    async def _cp_finish_truncated_answer(self, response_text: str) -> None:
        match self.debt.decide_on_truncation(response_text.strip()):
            case TruncationActionEnum.NONE:
                return
            case TruncationActionEnum.CONTINUE:
                self._cp_compensate(
                    CompensationEnum.PROVIDER_TRUNCATED_DONE,
                    f"tail={self._cp_spoken_this_turn()[-40:]!r}",
                )
                await self._cp_redrive_answer(
                    self.provider_ws,
                    midstream_continue_command(self._cp_spoken_this_turn()),
                    None,
                )
                self._cp_owe_the_remedy()
                return
        if not self.realtime.answers_off_band:
            await self._cp_escalate_unresponsive_session()
            return
        query = self._cp_pending_caller_text() or self._cp_kb_prefetch_query or self._cp_last_caller_text() or ""
        turns_at_start = self._cp_caller_turns
        if query and await self._cp_answer_off_band(self.provider_ws, query, ""):
            self._cp_compensate(CompensationEnum.PROVIDER_TRUNCATION_REDELIVERY, f"arm=offband query={query!r}")
            self.debt.truncation_redelivered = True
            self._cp_mark_turn_answered(self._cp_response_turn)
            return
        if self._cp_caller_turns != turns_at_start:
            self._cp_compensate(CompensationEnum.PROVIDER_TRUNCATION_REDELIVERY, f"arm=none query={query!r}")
            return
        sentences = SENTENCE_END_PATTERN.match(self.debt.truncated_answer)
        if sentences and await self._cp_play_reengagement(
            f"{RESTATE_AFTER_CUT_PREFIX}{sentences.group(0)}",
            HeardSourceEnum.OFF_BAND_ANSWER,
            ResponsePurposeEnum.ANSWER,
        ):
            self._cp_compensate(CompensationEnum.PROVIDER_TRUNCATION_REDELIVERY, "arm=restate")
            self.debt.truncation_redelivered = True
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
        if not holding and self._cp_caller_turns > 0 and self.debt.answered_turn != self._cp_caller_turns:
            self._cp_compensate(CompensationEnum.IDLE_OWED_TURN, f"silent={elapsed_silence:.0f}s")
            logger.info(
                f"{self._cp_label} - caller idle {elapsed_silence:.0f}s but the answer is ours to give → filler"
            )
            if not self.debt.owed_since:
                self._cp_owe_the_caller()
            await self._cp_play_filler(self._cp_next_filler_line())
            return
        self._cp_compensate(CompensationEnum.IDLE_REENGAGE, f"silent={elapsed_silence:.0f}s hold={holding}")
        logger.info(
            f"{self._cp_label} - caller idle {elapsed_silence:.0f}s → {'hold reassurance' if holding else 're-engagement check-in'}"
        )
        await self._cp_play_reengagement(
            HOLD_REASSURE_LINE if holding else IDLE_REENGAGE_LINE,
            HeardSourceEnum.CHECK_IN,
            ResponsePurposeEnum.CONTROL,
        )

    async def _cp_silence_monitor_loop(self) -> None:
        silence_timeout = LIMITS.SILENCE_TIMEOUT
        self._cp_mark_activity()
        try:
            while not self._cp_call_over:
                await self.clock.wait(TIMEOUTS.SILENCE_CHECK_INTERVAL)
                if self._cp_call_over:
                    break
                await self._cp_tick_response_debt()
                await self._cp_tick_caller_turns()
                if self._cp_caller_speaking:
                    continue
                elapsed_silence = self._cp_elapsed_silence()
                silence_timeout = LIMITS.HOLD_SILENCE_TIMEOUT if self._cp_holding else LIMITS.SILENCE_TIMEOUT
                if elapsed_silence >= silence_timeout:
                    await self._cp_speak_farewell()
                    await self._cp_end_for_silence(silence_timeout)
                    break
                await self._cp_tick_input_channels()
                await self._maybe_idle_reengage(elapsed_silence, silence_timeout)
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception(f"{self._cp_label} - silence monitor failed")

    async def _cp_speak_farewell(self) -> None:
        if not self._reflex_session_live:
            return
        logger.info(f"{self._cp_label} - silence hangup → spoken goodbye")
        await self._cp_play_reengagement(
            self._cp_spoken_line(SpokenLineEnum.IDLE_FAREWELL),
            HeardSourceEnum.NOTICE,
            ResponsePurposeEnum.CONTROL,
        )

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
            await self._cp_play_reengagement(
                self._cp_spoken_line(SpokenLineEnum.MAX_LENGTH_WARNING),
                HeardSourceEnum.NOTICE,
                ResponsePurposeEnum.CONTROL,
            )
        return True

    async def _cp_speak_max_length_farewell(self) -> None:
        if not self._reflex_session_live:
            return
        logger.info(f"{self._cp_label} - max call length reached → spoken goodbye")
        await self._cp_supersede_playback()
        with contextlib.suppress(Exception):
            await self._cp_play_reengagement(
                self._cp_spoken_line(SpokenLineEnum.MAX_LENGTH_FAREWELL),
                HeardSourceEnum.NOTICE,
                ResponsePurposeEnum.CONTROL,
            )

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

    async def _cp_play_pcm(
        self,
        speech: SynthesizedSpeech,
        rate: int,
        text: str,
        origin: ResponseOrigin | None,
        source: HeardSourceEnum,
        continuation: asyncio.Task[AnswerContinuation | None] | None,
    ) -> bool:
        pcm = speech.data
        if self._cp_playback_lock is None:
            self._cp_playback_lock = asyncio.Lock()
        self._cp_playback_generation += 1
        generation = self._cp_playback_generation
        authority = (
            (origin.generation, origin.caller_turn) if origin else (self._cp_tool_generation(), self._cp_caller_turns)
        )

        def current() -> bool:
            return generation == self._cp_playback_generation and authority == (
                self._cp_tool_generation(),
                self._cp_caller_turns,
            )

        async with self._cp_playback_lock:
            while (
                current() and not self._cp_call_over and not self._cp_ending and self._cp_waiting_for_caller_resolution
            ):
                await self.clock.wait(TIMEOUTS.AUDIO_PLAYBACK_POLL_INTERVAL)
            if not current() or self.state.finalized or self._cp_ending or not pcm:
                return False
            cut = self._cp_cut_clip
            resuming = cut is not None and cut.speech is speech and cut.origin is origin
            message = None
            if origin is not None:
                message = replace(
                    origin.history if resuming and origin.history is not None else self._cp_injected_message(text),
                    content=text,
                    interrupted=False,
                    turn=TurnPlacementEnum.NEW_TURN,
                )
            resumes = cut.resumes if resuming else 0
            offset = cut.played_ms * rate // 1000 * PCM16_BYTES_PER_SAMPLE if resuming else 0
            pcm = speech.data[offset:]
            self._cp_cut_clip = None
            self._cp_self_speech = text
            playback = SpeechPlayback(rate, sent_bytes=offset, queued_until=self.clock.now())
            playback.pcm.extend(speech.data[: min(offset, rate * PCM16_BYTES_PER_SAMPLE * MAX_RECOVERY_AUDIO_SECONDS)])
            if origin is not None:
                origin.playback = playback
                origin.recovery_started = False
            self._cp_injected_playback = playback
            await self._cp_caller_turns_self_speech(True)
            clip_seconds = len(pcm) / (rate * PCM16_BYTES_PER_SAMPLE)
            logger.info(f"{self._cp_label} - injected clip start: {clip_seconds:.1f}s, {text[:40]!r}")
            self._cp_self_speech_aborted = False
            chunk = int(rate * PCM16_BYTES_PER_SAMPLE * self._cp_chunk_seconds)
            completed = False
            sent_seconds = 0.0
            first_chunk = True
            try:
                started = self.clock.now()

                async def send(data: bytes) -> bool:
                    nonlocal sent_seconds, first_chunk
                    for start in range(0, len(data), chunk):
                        if self._cp_playback_stopped or not current():
                            return False
                        piece = data[start : start + chunk]
                        if not await self._cp_send_audio_chunk(piece, rate):
                            return False
                        if first_chunk:
                            first_chunk = False
                            if current() and not self._cp_playback_stopped:
                                self._cp_record_heard_audio(source)
                        playback.sent(piece, self.clock.now())
                        sent_seconds += len(piece) / (rate * PCM16_BYTES_PER_SAMPLE)
                        self.clock.hold_audible_for(
                            max(0.0, started + sent_seconds - self.clock.now()) + TIMEOUTS.IDLE_ECHO_TAIL
                        )
                        if message is not None and origin is not None and origin.history_sequence is None:
                            self._cp_commit_aside(replace(message, content=""), origin)
                        delay = started + sent_seconds - self._cp_playback_lead_seconds - self.clock.now()
                        if delay > 0:
                            await self.clock.wait(delay)
                    return True

                completed = await send(pcm)
                if completed and continuation is not None:
                    drained = False
                    while not continuation.done():
                        if self._cp_playback_stopped or not current():
                            break
                        if not drained and self.clock.now() >= playback.queued_until:
                            drained = True
                            self.tape.note_stage(self.clock.now(), authority[1], TurnStageEnum.FIRST_CLIP_DRAINED)
                        await self.clock.wait(TIMEOUTS.AUDIO_PLAYBACK_POLL_INTERVAL)
                    continued = settled_result(continuation)
                    if continued is not None:
                        text = continued.text
                        if continued.rest is not None:
                            joined = join_speech(speech, continued.rest, rate, ANSWER_PART_GAP_MS)
                            self.tape.note_stage(self.clock.now(), authority[1], TurnStageEnum.ANSWER_CONTINUED)
                            completed = await send(joined.data[len(pcm) :])
                            speech, pcm = joined, joined.data
                        self._cp_self_speech = text
                        if message is not None:
                            message = replace(message, content=text)
                if completed and current():
                    await self.clock.wait(max(0.0, playback.queued_until - self.clock.now()))
                    if not self._cp_followup_ready():
                        await self.clock.wait(TIMEOUTS.IDLE_ECHO_TAIL)
                completed = completed and current() and not self._cp_playback_stopped
                return completed
            except asyncio.CancelledError:
                completed = False
                raise
            except Exception:
                completed = False
                logger.exception(f"{self._cp_label} - injected audio delivery failed")
                return False
            finally:
                if sent_seconds and message is not None and origin is not None:
                    playback.stop(self.clock.now())
                    played_ms = playback.played_ms(self.clock.now())
                    delivered = playback.sent_bytes == len(speech.data) and played_ms >= len(speech.data) * 1000 // (
                        rate * PCM16_BYTES_PER_SAMPLE
                    )
                    self._cp_queue_audio_history(
                        message
                        if delivered
                        else replace(message, content=speech.text_through(played_ms), interrupted=True),
                        origin,
                    )
                    if not delivered and not speech.words:
                        self._cp_recover_interrupted_history(origin, self.clock.now())
                    if not delivered and self._cp_self_speech_aborted:
                        self._cp_cut_clip = CutClip(
                            speech,
                            text,
                            played_ms,
                            source,
                            origin,
                            self.clock.now(),
                            resumes,
                        )
                if generation == self._cp_playback_generation:
                    if sent_seconds:
                        self._cp_echo_reference = (text, self.clock.now() + SELF_ECHO_TAIL_SECONDS)
                    self._cp_self_speech = None
                    self._cp_injected_playback = None
                    await self._cp_caller_turns_self_speech(False)

    def _cp_followup_ready(self) -> bool:
        followup = self._cp_playback_followup
        return followup is not None and followup.done()

    @property
    def _cp_playback_stopped(self) -> bool:
        return self.state.finalized or self._cp_ending or self._cp_self_speech_aborted

    async def _cp_send_item(self, ws: Any, item: dict) -> bool:
        if ws is None or ws.state.name != "OPEN":
            return False
        try:
            await self.realtime.send(ws, item)
        except Exception:
            return False
        return True

    async def _cp_inject_context(self, ws: Any, text: str) -> bool:
        return await self._cp_send_item(ws, context_item(text))

    def _cp_request_outdated(self, origin: ReplyRequestOrigin | None, adopted: Any) -> bool:
        return origin is not None and (
            self._cp_call_over
            or self._cp_ending
            or self.provider_ws is not adopted
            or (origin.generation, origin.caller_turn) != (self._cp_tool_generation(), self._cp_caller_turns)
        )

    async def _cp_send_directive(self, ws: Any, directive: str) -> bool:
        await self._cp_withdraw_directives(ws)
        entry = (ws, f"{DIRECTIVE_ITEM_PREFIX}{uuid4().hex[:16]}")
        if self._cp_open_directives is None:
            self._cp_open_directives = []
        self._cp_open_directives.append(entry)
        try:
            await self.realtime.send(ws, directive_item(directive, entry[1]))
        except Exception:
            if entry in self._cp_open_directives:
                self._cp_open_directives.remove(entry)
            return False
        return True

    async def _cp_withdraw_directives(self, ws: Any) -> None:
        open_directives, self._cp_open_directives = self._cp_open_directives or [], []
        for sent_on, item_id in open_directives:
            if sent_on is ws:
                with contextlib.suppress(Exception):
                    await self.realtime.send(ws, withdraw_directive(item_id))

    async def _cp_request_readback(self, tool_name: str, arguments: dict, missing: tuple[str, ...]) -> None:
        await self._cp_whisper(self.provider_ws, readback_whisper(tool_name, arguments, list(missing)))

    async def _cp_redrive_answer(self, ws: Any, command: dict, pending: str | None) -> None:
        provider_ws = self.provider_ws
        origin = (self._cp_tool_generation(), self._cp_caller_turns)
        if (
            ws is None
            or (provider_ws is not None and ws is not provider_ws)
            or self._cp_call_over
            or self._cp_ending
            or self._cp_caller_voice_active
        ):
            return
        if self.debt.answered_turn == self._cp_caller_turns and not self.debt.continuation_expected:
            self._cp_compensate(CompensationEnum.INVARIANT_REMEDY_ON_ANSWERED, f"pending={pending!r}")
        if pending:
            await self._cp_inject_context(ws, f"{CONTEXT_PREFIX} собеседник ждёт ответа на свой вопрос: «{pending}»")
        if (
            provider_ws is not self.provider_ws
            or origin != (self._cp_tool_generation(), self._cp_caller_turns)
            or self._cp_call_over
            or self._cp_ending
            or self._cp_caller_voice_active
        ):
            return
        with contextlib.suppress(Exception):
            await self._cp_send_provider(ws, command)

    async def _cp_synthesize_reengagement(self, text: str) -> SynthesizedSpeech | None:
        self._cp_speech_in_flight += 1
        try:
            return await self._cp_synthesize_line(text, self.assistant_config)
        finally:
            self._cp_speech_in_flight -= 1

    async def _cp_synthesize_line(self, text: str, config: AssistantConfig) -> SynthesizedSpeech | None:
        if not has_speakable_content(text):
            logger.info(f"{self._cp_label} - nothing to say in {text!r}, not synthesized")
            return None
        key = self._cp_prepared_line_key(text, config)
        if key is not None and (prepared := SPOKEN_LINES.get(key)) is not None:
            self._cp_tape_line(text, prepared)
            return prepared
        short_line = len(text) <= TTS_SHORT_LINE_MAX_CHARS
        try:
            speech = await synthesize_timed_line(
                text,
                config.voice.value,
                config.amplua.value,
                sample_rate=self._cp_audio_rate,
                timeout=TTS_INJECTED_TIMEOUT_SECONDS if short_line else TTS_ANSWER_TIMEOUT_SECONDS,
            )
        except Exception:
            logger.exception(f"{self._cp_label} - injected-line synth failed")
            return None
        if key is not None:
            SPOKEN_LINES.put(key, speech)
        task = asyncio.create_task(
            CostService.record_cost(
                config.workspace_id,
                self._cp_cost_call_id,
                CostCategoryEnum.SPEECH_SYNTHESIS,
                SYNTHESIS_MODEL,
                {Unit.SYNTHESIS_REQUEST: synthesis_requests(text)},
            )
        )
        self._cp_track_cost(task)
        self._cp_tape_line(text, speech)
        return speech

    def _cp_tape_line(self, text: str, speech: SynthesizedSpeech) -> None:
        self.tape.note_line(
            self.clock.now(),
            self._cp_caller_turns,
            text,
            len(speech.data) * 500 // self._cp_audio_rate,
            [[word.text, word.start_ms, word.end_ms] for word in speech.words],
        )

    async def _cp_play_filler(self, text: str) -> bool:
        if self._cp_speech_in_flight:
            return False
        return await self._cp_play_reengagement(text, HeardSourceEnum.FILLER, ResponsePurposeEnum.CONTROL)

    async def _cp_play_reengagement(self, text: str, source: HeardSourceEnum, purpose: ResponsePurposeEnum) -> bool:
        if self.state.finalized or self._cp_ending or self.state.monitoring:
            return False
        turns_before = self._cp_caller_turns
        generation = self._cp_tool_generation()
        if self._cp_speech_in_flight:
            self._cp_compensate(CompensationEnum.INVARIANT_OVERLAPPING_INJECTION, f"text={text[:40]!r}")
        pcm = await self._cp_synthesize_reengagement(text)
        if pcm is None or generation != self._cp_tool_generation():
            return False
        return await self._cp_play_prepared_reengagement(text, pcm, turns_before, source, purpose)

    async def _cp_play_prepared_reengagement(
        self,
        text: str,
        pcm: SynthesizedSpeech,
        turns_before: int,
        source: HeardSourceEnum,
        purpose: ResponsePurposeEnum,
    ) -> bool:
        return (await self._cp_play_injected(text, pcm, turns_before, source, purpose, None))[1]

    async def _cp_play_streaming_reengagement(
        self,
        text: str,
        pcm: SynthesizedSpeech,
        turns_before: int,
        source: HeardSourceEnum,
        purpose: ResponsePurposeEnum,
        continuation: asyncio.Task[AnswerContinuation | None],
    ) -> bool:
        return (await self._cp_play_injected(text, pcm, turns_before, source, purpose, continuation))[1]

    async def _cp_play_injected(
        self,
        text: str,
        pcm: SynthesizedSpeech,
        turns_before: int,
        source: HeardSourceEnum,
        purpose: ResponsePurposeEnum,
        continuation: asyncio.Task[AnswerContinuation | None] | None,
    ) -> tuple[ResponseOrigin | None, bool]:
        if self._cp_caller_turns != turns_before or self.state.finalized or self._cp_ending or self.state.monitoring:
            return None, False
        self._cp_speech_in_flight += 1
        try:
            cut = self._cp_cut_clip
            if cut is not None and cut.speech is pcm:
                origin = cut.origin
                if origin.generation != self._cp_tool_generation():
                    return None, False
                origin.caller_turn = turns_before
            else:
                origin = ResponseOrigin(self._cp_tool_generation(), turns_before, self._cp_tools, purpose)
            played = await self._cp_play_pcm(pcm, self._cp_audio_rate, text, origin, source, continuation)
            return origin, played
        finally:
            self._cp_speech_in_flight -= 1

    def _cp_applied_intent(self, turn: int) -> CallerIntentEnum | None:
        if self._cp_verdict_applied_turn != turn or self._cp_control_failures:
            return None
        return self._cp_caller_intent

    def _cp_kb_turn_is_current(self, origin: tuple[int, int]) -> bool:
        return (
            origin == (self._cp_tool_generation(), self._cp_caller_turns)
            and not self._cp_caller_moved_on
            and not self._cp_swap_settling
        )

    def _cp_kb_origin_is_current(self, ws: Any, origin: tuple[int, int]) -> bool:
        return (
            ws is self.provider_ws
            and not self._reconnect_requested
            and self._reflex_session_live
            and self._cp_kb_turn_is_current(origin)
        )

    def _cp_recover_narrated_search_from_stream(self) -> None:
        ws = self.provider_ws
        origin = (self._cp_tool_generation(), self._cp_caller_turns)
        if (
            ws is None
            or self._cp_kb_recovery_key == origin
            or self._cp_off_band_turn == origin[1]
            or self.debt.answered_turn == origin[1]
            or self.state.monitoring
            or self.state.waiting_for_initial_greeting
            or self._cp_swap_settling
            or self.turn.routing_pending
            or self._cp_caller_speaking
            or not self._reflex_session_live
        ):
            return
        query = self._cp_kb_recovery_query(True)
        if not query:
            return
        self._cp_kb_recovery_key = origin
        self.debt.take_narrated_recovery(origin[1], self.clock.now())
        if origin[1] == self._cp_last_accepted_turn:
            self._cp_last_accepted_answered = False
        self._cp_compensate(CompensationEnum.KB_DEAD_TURN, f"query={query!r} trigger=stream")
        if self._cp_kb_recovery_task is not None and not self._cp_kb_recovery_task.done():
            self._cp_kb_recovery_task.cancel()
        self._cp_kb_recovery_task = asyncio.create_task(self._cp_recover_narrated_search(ws, query))

    async def _cp_recover_narrated_search(self, ws: Any, query: str) -> None:
        origin = (self._cp_tool_generation(), self._cp_caller_turns)
        self.tape.note_stage(self.clock.now(), origin[1], TurnStageEnum.RESCUE_STARTED)
        if self._cp_kb_recoveries is None:
            self._cp_kb_recoveries = Counter()
        self._cp_kb_recoveries[origin] += 1
        try:
            await self._cp_run_narrated_search_recovery(ws, query, origin)
        finally:
            self._cp_kb_recoveries[origin] -= 1

    def _cp_kb_recovery_in_flight(self) -> bool:
        if not self._cp_kb_recoveries:
            return False
        return self._cp_kb_recoveries[(self._cp_tool_generation(), self._cp_caller_turns)] > 0

    async def _cp_run_narrated_search_recovery(self, ws: Any, query: str, origin: tuple[int, int]) -> None:
        if not self._cp_kb_origin_is_current(ws, origin):
            return
        if self._cp_kb_speculation_ready(ws, query) and await self._cp_deliver_speculation(
            ws,
            query,
            "narrated_search",
        ):
            return
        if not self._cp_kb_origin_is_current(ws, origin):
            return
        snippets = await self._cp_kb_snippets(query) if query else ""
        if not self._cp_kb_origin_is_current(ws, origin):
            return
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
        if not self._cp_kb_origin_is_current(ws, origin):
            return
        with contextlib.suppress(Exception):
            await self._cp_send_provider(ws, kb_grounded_recovery_command(snippets, spoken))
        if self._cp_kb_origin_is_current(ws, origin):
            self._cp_owe_the_remedy()

    async def _cp_replace_suppressed_denial(self, denied_text: str) -> bool:
        ws = self.provider_ws
        origin = (self._cp_tool_generation(), self._cp_caller_turns)
        if not self._cp_kb_origin_is_current(ws, origin):
            return False
        query = self._cp_pending_caller_text() or self._cp_response_prefetch_query()
        self._cp_compensate(CompensationEnum.KB_DENIAL_SUPPRESSED, f"query={query!r}")
        snippets = await self._cp_kb_snippets(query) if query else ""
        if not self._cp_kb_origin_is_current(ws, origin):
            return False
        intent = self._cp_applied_intent(origin[1])
        if intent is CallerIntentEnum.ASIDE:
            return False
        if (
            intent is not CallerIntentEnum.UNKNOWN
            and query
            and await self._cp_answer_while_bridging(ws, query, snippets)
        ):
            return True
        if denied_text.strip() and self._cp_kb_origin_is_current(ws, origin):
            return await self._cp_play_reengagement(
                denied_text.strip(),
                HeardSourceEnum.OFF_BAND_ANSWER,
                ResponsePurposeEnum.ANSWER,
            )
        return False

    def _cp_drop_tool_prefetch(self) -> None:
        if self._cp_tool_prefetch is not None and not self._cp_tool_prefetch.done():
            self._cp_tool_prefetch.cancel()
        self._cp_tool_prefetch = None

    def _cp_launch_tool_prefetch(self) -> None:
        self._cp_drop_tool_prefetch()
        if not self.realtime.answers_off_band:
            return
        tool_defs = self._cp_read_tool_defs()
        if not tool_defs:
            return
        self._cp_tool_prefetch = asyncio.create_task(self._cp_select_and_run_read_tool(tool_defs))

    async def _cp_select_and_run_read_tool(self, tool_defs: list[dict]) -> tuple[str, str] | None:
        generation = self._cp_tool_generation()
        caller_turn = self._cp_caller_turns

        def is_current() -> bool:
            return (
                not self._cp_call_over
                and generation == self._cp_tool_generation()
                and caller_turn == self._cp_caller_turns
            )

        try:
            async with asyncio.timeout(TOOL_SELECTION_DEADLINE):
                result = await tool_intent_agent.run(
                    tool_intent_prompt(self._build_transcript_tail(LIMITS.TOOL_SELECTION_TURNS), tool_defs),
                    deps=ToolIntentDeps(current_time=current_business_time()),
                )
        except Exception:
            logger.exception(f"{self._cp_label} - tool intent selection failed")
            return None
        if result.usage is not None:
            self._cp_record_chat_cost(CostCategoryEnum.TOOL_SELECTION, result.usage)
        intent = result.output
        if not is_current() or offered_tool(intent.tool_name, tool_defs) is None:
            return None
        outcome = await self._cp_dispatch_off_band_tool(
            intent.tool_name,
            dict(intent.arguments),
            generation,
            is_current,
        )
        if not is_current():
            return None
        if outcome is None or outcome.action_blocked or outcome.readback_missing or outcome.failed:
            return None
        return intent.tool_name, outcome.text

    def _cp_prefetched_tool_result(self) -> tuple[str, str] | None:
        return settled_result(self._cp_tool_prefetch)

    def _cp_drop_kb_prefetch(self) -> None:
        if self._cp_kb_prefetch is not None and not self._cp_kb_prefetch.done():
            self._cp_kb_prefetch.cancel()
        self._cp_kb_prefetch = None

    def _cp_launch_kb_prefetch(self, transcript: str) -> None:
        store_id = self._cp_vector_store_id
        if (
            self._cp_kb_prefetch is not None
            and not self._cp_kb_prefetch.cancelled()
            and self._cp_kb_prefetch_query == transcript
            and self._cp_kb_prefetch_turn == self._cp_caller_turns
        ):
            return
        self._cp_drop_kb_prefetch()
        if not store_id:
            return
        self._cp_kb_prefetch_query = transcript
        self._cp_kb_prefetch_turn = self._cp_caller_turns
        self._cp_kb_prefetch = asyncio.create_task(self._cp_search_with_cost(store_id, transcript))

    async def _cp_search_with_cost(self, store_id: str, query: str) -> str:
        found = await get_knowledge_backend().search(store_id, query)
        self._cp_record_kb_cost(0, 0)
        return found

    def _cp_record_kb_cost(self, input_tokens: int, output_tokens: int) -> None:
        task = asyncio.create_task(
            CostService.record_chat_completion(
                self.assistant_config.workspace_id,
                self._cp_cost_call_id,
                CostCategoryEnum.KB_RETRIEVAL,
                REALTIME_TO_CHAT_MODEL[CONFIG.REALTIME_MODEL],
                input_tokens,
                output_tokens,
                file_search_requests=1,
            )
        )
        self._cp_track_cost(task)

    def _cp_drop_kb_speculation(self) -> None:
        if self._cp_kb_speculation is not None and not self._cp_kb_speculation.done():
            self._cp_kb_speculation.cancel()
        self._cp_kb_speculation = None
        self._cp_kb_speculation_key = None
        self._cp_kb_first_part = None

    def _cp_launch_kb_speculation(self, query: str) -> None:
        self._cp_drop_kb_speculation()
        if not self._cp_rescue_store_id or not query:
            return
        turn = self._cp_caller_turns
        first_part: asyncio.Future[FirstPart | None] = asyncio.get_running_loop().create_future()
        self._cp_kb_speculation_key = (self.provider_ws, self._cp_tool_generation(), turn, query)
        self._cp_kb_first_part = first_part
        self._cp_kb_speculation = asyncio.create_task(
            self._cp_speculate_kb_answer(
                self.provider_ws,
                (self._cp_tool_generation(), turn),
                query,
                self.clock.now(),
                first_part,
            )
        )

    def _cp_turn_still_owed(self, turn: int, since: float) -> bool:
        if self._cp_caller_turns != turn or self.debt.answered_turn == turn or self.state.finalized:
            return False
        return self.turn.last_audio_out_monotonic < since

    async def _cp_speculate_kb_answer(
        self,
        ws: Any,
        origin: tuple[int, int],
        query: str,
        armed_at: float,
        first_part: asyncio.Future[FirstPart | None],
    ) -> PreparedAnswer | None:
        turn = origin[1]
        try:
            if not self._cp_kb_origin_is_current(ws, origin):
                return None
            context = KbAnswerContext(
                self.assistant_config,
                self._cp_vector_store_id or "",
                self._build_conversation_transcript(),
                query,
            )
            snippets = await self._cp_kb_snippets(query)
            if (
                not snippets
                or not self._cp_kb_origin_is_current(ws, origin)
                or not self._cp_turn_still_owed(turn, armed_at)
            ):
                return None
            stream = self._cp_start_off_band_answer(context, snippets, first_part)
            try:
                generated = await stream.generation
            except asyncio.CancelledError:
                stream.generation.cancel()
                raise
            if generated is None:
                return None
            streaming = self._cp_kb_streaming_turn == turn
            if not self._cp_kb_origin_is_current(ws, origin) or (
                not streaming and not self._cp_turn_still_owed(turn, armed_at)
            ):
                self._cp_compensate(
                    CompensationEnum.KB_SPECULATIVE_ANSWER,
                    f"outcome={'cut' if streaming else 'native_won'} generation_ms={generated.generation_ms}",
                )
                return None
            prepared = await self._cp_synthesize_answer(generated, context.config)
            self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.SYNTHESIS_DONE)
            return None if prepared is None or not self._cp_kb_origin_is_current(ws, origin) else prepared
        finally:
            if not first_part.done():
                first_part.set_result(None)

    def _cp_first_part_ready(self) -> FirstPart | None:
        future = self._cp_kb_first_part
        if future is None or not future.done() or future.cancelled():
            return None
        return future.result()

    async def _cp_await_playable(
        self,
        task: asyncio.Task[PreparedAnswer | None],
        first_part: asyncio.Future[FirstPart | None] | None,
    ) -> Playable | None:
        while True:
            if task.done():
                return task.result()
            part = (
                first_part.result()
                if first_part is not None and first_part.done() and not first_part.cancelled()
                else None
            )
            if part is not None:
                return AnswerStart(part, task)
            pending: set[asyncio.Future] = {task}
            if first_part is not None and not first_part.done():
                pending.add(first_part)
            await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)

    def _cp_kb_speculation_ready(self, ws: Any, query: str) -> bool:
        task = self._cp_kb_speculation
        origin = (self._cp_tool_generation(), self._cp_caller_turns)
        if task is None or self._cp_kb_speculation_key != (ws, *origin, query):
            return False
        return task.done() or self._cp_first_part_ready() is not None

    async def _cp_deliver_speculation(self, ws: Any, query: str, trigger: str) -> bool:
        task = self._cp_kb_speculation
        turn = self._cp_caller_turns
        origin = (self._cp_tool_generation(), turn)
        if task is None or self._cp_kb_speculation_key != (ws, *origin, query) or ws is None or not query:
            return False
        if not self._cp_kb_origin_is_current(ws, origin):
            return False
        if self._cp_kb_answer_key == (ws, *origin) and self._cp_kb_answer_task is not None:
            return await asyncio.shield(self._cp_kb_answer_task)
        wait_budget = asyncio.timeout(TIMEOUTS.KB_SPECULATION_WAIT)
        try:
            async with wait_budget:
                prepared = await self._cp_await_playable(task, self._cp_kb_first_part)
        except asyncio.CancelledError:
            if task.cancelled():
                if self._cp_kb_speculation is task:
                    self._cp_drop_kb_speculation()
                return False
            raise
        except Exception as exc:
            if isinstance(exc, TimeoutError) and wait_budget.expired():
                self._cp_compensate(CompensationEnum.KB_SPECULATIVE_ANSWER, f"outcome=not_ready trigger={trigger}")
            else:
                logger.exception(f"{self._cp_label} - speculative KB answer failed")
                if self._cp_kb_speculation is task:
                    self._cp_drop_kb_speculation()
            return False
        if not self._cp_kb_origin_is_current(ws, origin):
            return False
        if self.debt.answered_turn == turn:
            return True
        if prepared is None:
            return False
        if not self.debt.owed_since or not self._cp_response_debt_open(self.debt.owed_since):
            self._cp_compensate(CompensationEnum.KB_SPECULATIVE_ANSWER, f"outcome=native_won trigger={trigger}")
            self._cp_drop_kb_speculation()
            return False
        if self.turn.response_in_flight:
            self.turn.condemn_response = True
        try:
            return await self._cp_answer_kb(ws, query, "", False, f"speculative:{trigger}")
        finally:
            if self._cp_kb_speculation is task:
                self._cp_drop_kb_speculation()

    def _cp_prefetched_snippets(self) -> str | None:
        return settled_result(self._cp_kb_prefetch)

    def _cp_kb_has_an_answer(self) -> bool:
        return bool(self._cp_prefetched_snippets())

    async def _cp_kb_snippets(self, query: str) -> str:
        self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.SEARCH_STARTED)
        try:
            return await self._cp_kb_snippets_lookup(query)
        finally:
            self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.SEARCH_DONE)

    async def _cp_kb_snippets_lookup(self, query: str) -> str:
        if query == self._cp_kb_prefetch_query and self._cp_kb_prefetch_turn == self._cp_caller_turns:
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
        if contains_tool_result_tag(self.turn.streamed_text()):
            self._cp_contaminate_response(
                self.turn.streamed_text(),
                (self._cp_response_origins or {}).get(self._cp_active_response_id),
            )
        elif self.turn.leak_guard.file_search_narrated:
            self._cp_recover_narrated_search_from_stream()
        if self.turn.leak_guard.suppress_audio:
            return
        streamed = self.turn.streamed_text()
        if self.assistant_config.teammates and HANDOFF_ANNOUNCE_PATTERN.search(streamed):
            self.turn.suppress_audio()
            return
        if self.debt.answered_turn == self._cp_caller_turns:
            return
        if self._cp_rescue_store_id and (
            KB_FACT_DENIAL_PATTERN.search(streamed)
            or (
                KB_CLARIFICATION_PATTERN.search(streamed)
                and (self._cp_caller_intent is CallerIntentEnum.QUESTION or self._cp_kb_has_an_answer())
            )
        ):
            self.turn.suppress_as_denial()

    def _cp_contaminate_response(self, text: str, origin: ResponseOrigin | None) -> None:
        if self.provider_ws is None:
            return
        self._cp_contaminated_ws = self.provider_ws
        active = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        for affected in (origin, active):
            if affected is None or affected.contaminated:
                continue
            affected.contaminated = True
            if affected.history is not None:
                affected.history = replace(
                    affected.history,
                    content=visible_response_text(affected.history.content, affected.tools.names),
                )
            elif affected is active and self.turn.audio_forwarded:
                affected.history = replace(
                    MessageBuilder.assistant_message(
                        visible_response_text(
                            text if affected is origin else self.turn.streamed_text(), affected.tools.names
                        ),
                        audio_offset_ms=self.state.response_start_offset_ms,
                    ),
                    turn=TurnPlacementEnum.NEW_TURN,
                )
            if affected.history is not None:
                self._cp_queue_audio_history(replace(affected.history, interrupted=True), affected)
        self.turn.suppress_audio()

    def _cp_start_off_band_answer(
        self,
        context: KbAnswerContext,
        evidence: str,
        first_part: asyncio.Future[FirstPart | None],
    ) -> KbAnswerStream:
        progress = KbAnswerProgress()
        part_task = asyncio.create_task(self._cp_prepare_first_part(progress, context, first_part))
        generation = asyncio.create_task(self._cp_generate_answer(context, evidence, progress, part_task))
        return KbAnswerStream(first_part, generation)

    async def _cp_generate_off_band_answer(
        self,
        context: KbAnswerContext,
        evidence: str,
    ) -> KbGeneration | None:
        return await self._cp_generate_answer(context, evidence, KbAnswerProgress(), None)

    async def _cp_generate_answer(
        self,
        context: KbAnswerContext,
        evidence: str,
        progress: KbAnswerProgress,
        first_part: asyncio.Task[FirstPart | None] | None,
    ) -> KbGeneration | None:
        if not context.store_id:
            if first_part is not None:
                first_part.cancel()
            return None
        generation_started = time.monotonic()
        answer = None
        try:
            answer = await get_knowledge_backend().answer(
                context.store_id,
                context.query,
                context.history,
                CONFIG.REALTIME_MODEL,
                kb_synth_instructions(
                    context.config.name,
                    context.config.specialty,
                    context.config.voice,
                    evidence,
                    context.config.raw_system_prompt or "",
                ),
                progress,
            )
        except Exception:
            logger.exception(f"{self._cp_label} - off-band KB answer failed")
            return None
        finally:
            progress.finish()
            if answer is not None:
                self._cp_record_kb_cost(answer.input_tokens, answer.output_tokens)
            if first_part is not None and (answer is None or not answer.text):
                first_part.cancel()
        if not answer.text:
            return None
        self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.GENERATION_DONE)
        generation_ms = int((time.monotonic() - generation_started) * 1000)
        verdict = asyncio.create_task(self._cp_answer_admitted(context.query, answer.text, TurnStageEnum.VERDICT_DONE))
        self._cp_track_caller_side_task(verdict)
        if first_part is None:
            return KbGeneration(answer, generation_ms, verdict, None)
        if progress.first_sentence.result() is None:
            first_part.cancel()
            return KbGeneration(answer, generation_ms, verdict, None)
        try:
            prepared = await first_part
        except Exception:
            prepared = None
        if prepared is not None and not answer.text.startswith(prepared.text):
            prepared = None
        return KbGeneration(answer, generation_ms, verdict, prepared)

    async def _cp_prepare_first_part(
        self,
        progress: KbAnswerProgress,
        context: KbAnswerContext,
        ready: asyncio.Future[FirstPart | None],
    ) -> FirstPart | None:
        result: FirstPart | None = None
        try:
            sentence = await progress.first_sentence
            if sentence is None:
                return None
            spoken = clean_spoken_kb_answer(sentence)
            if not spoken or kb_answer_claims_action(spoken):
                return None
            verdict = asyncio.create_task(
                self._cp_answer_admitted(
                    context.query,
                    spoken,
                    TurnStageEnum.FIRST_PART_VERDICT,
                )
            )
            self._cp_track_caller_side_task(verdict)
            self._cp_speech_in_flight += 1
            try:
                pcm = await self._cp_synthesize_line(spoken, context.config)
            finally:
                self._cp_speech_in_flight -= 1
            if pcm is None:
                verdict.cancel()
                return None
            self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.FIRST_PART_READY)
            result = FirstPart(spoken, pcm, verdict)
            return result
        finally:
            if not ready.done():
                ready.set_result(result)

    async def _cp_synthesize_answer(self, generated: KbGeneration, config: AssistantConfig) -> PreparedAnswer | None:
        part, rest = generated.split()
        if part is not None and not rest:
            return PreparedAnswer(generated, part, None)
        return assemble_answer(generated, part, await self._cp_synthesize_line(rest, config))

    async def _cp_synthesize_reengagement_answer(self, generated: KbGeneration) -> PreparedAnswer | None:
        part, rest = generated.split()
        if part is not None and not rest:
            return PreparedAnswer(generated, part, None)
        return assemble_answer(generated, part, await self._cp_synthesize_reengagement(rest))

    async def _cp_answer_admitted(self, query: str, text: str, stage: TurnStageEnum) -> bool:
        try:
            return await self._cp_kb_answer_verdict(query, text)
        finally:
            self.tape.note_stage(self.clock.now(), self._cp_caller_turns, stage)

    async def _cp_kb_answer_kind(self, query: str, text: str) -> KbAnswerKindEnum:
        async with asyncio.timeout(KB_VERDICT_DEADLINE):
            verdict = await kb_answer_agent.run(
                orjson.dumps({"Вопрос клиента": query, "Проверяемая реплика": text}).decode()
            )
        self._cp_record_chat_cost(CostCategoryEnum.KB_RETRIEVAL, verdict.usage)
        return verdict.output.kind

    async def _cp_kb_answer_verdict(self, query: str, text: str) -> bool:
        try:
            kind = await self._cp_kb_answer_kind(query, text)
        except Exception:
            logger.exception(f"{self._cp_label} - KB answer verdict failed; the answer is not spoken")
            return False
        match kind:
            case KbAnswerKindEnum.UNCONFIRMED_ACTION:
                self._cp_compensate(CompensationEnum.KB_UNCONFIRMED_ACTION, "recovery_rejected")
                return False
            case KbAnswerKindEnum.INFORMATION | KbAnswerKindEnum.CUSTOMER_STEP | KbAnswerKindEnum.PRODUCT_CAPABILITY:
                return True
            case _ as unreachable:
                assert_never(unreachable)

    async def _cp_prepare_off_band_answer(
        self,
        ws: Any,
        query: str,
        evidence: str,
        origin: tuple[int, int],
    ) -> Playable | None:
        if not self.realtime.answers_off_band:
            return None
        task = self._cp_kb_speculation
        if task is not None and self._cp_kb_speculation_key == (ws, *origin, query):
            try:
                prepared = await self._cp_await_playable(task, self._cp_kb_first_part)
            except asyncio.CancelledError:
                if not task.cancelled():
                    raise
                prepared = None
            except Exception:
                logger.exception(f"{self._cp_label} - speculative KB preparation failed")
                if self._cp_kb_speculation is task:
                    self._cp_drop_kb_speculation()
                prepared = None
            if not self._cp_kb_origin_is_current(ws, origin):
                return None
            if prepared is not None:
                return prepared
        if not self._cp_kb_origin_is_current(ws, origin):
            return None
        context = KbAnswerContext(
            self.assistant_config,
            self._cp_vector_store_id or "",
            self._build_conversation_transcript(),
            query,
        )
        first_part: asyncio.Future[FirstPart | None] = asyncio.get_running_loop().create_future()
        stream = self._cp_start_off_band_answer(context, evidence, first_part)
        completion = asyncio.create_task(self._cp_complete_off_band_answer(stream))
        self._cp_track_caller_side_task(completion)
        try:
            prepared = await self._cp_await_playable(completion, first_part)
        except asyncio.CancelledError:
            completion.cancel()
            raise
        except Exception:
            logger.exception(f"{self._cp_label} - off-band KB preparation failed")
            return None
        if prepared is None or not self._cp_kb_origin_is_current(ws, origin):
            completion.cancel()
            return None
        return prepared

    async def _cp_complete_off_band_answer(self, stream: KbAnswerStream) -> PreparedAnswer | None:
        try:
            generated = await stream.generation
        except asyncio.CancelledError:
            stream.generation.cancel()
            raise
        if generated is None:
            return None
        prepared = await self._cp_synthesize_reengagement_answer(generated)
        self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.SYNTHESIS_DONE)
        return prepared

    async def _cp_answer_while_bridging(self, ws: Any, query: str, evidence: str) -> bool:
        return await self._cp_answer_kb(ws, query, evidence, True, "recovered")

    async def _cp_answer_kb(self, ws: Any, query: str, evidence: str, bridge: bool, source: str) -> bool:
        origin = (self._cp_tool_generation(), self._cp_caller_turns)
        key = (ws, *origin)
        task = self._cp_kb_answer_task
        if self._cp_kb_answer_key == key and task is not None:
            return await asyncio.shield(task)
        self._cp_kb_answer_key = key
        task = asyncio.create_task(self._cp_answer_kb_once(ws, query, evidence, origin, bridge, source))
        self._cp_kb_answer_task = task
        return await asyncio.shield(task)

    async def _cp_answer_kb_once(
        self,
        ws: Any,
        query: str,
        evidence: str,
        origin: tuple[int, int],
        bridge: bool,
        source: str,
    ) -> bool:
        if not self._cp_kb_origin_is_current(ws, origin):
            return True
        committed_at = self.clock.now()
        answer_task = asyncio.create_task(self._cp_prepare_off_band_answer(ws, query, evidence, origin))
        bridge_task = (
            asyncio.create_task(self._cp_bridge_the_wait(answer_task, self._cp_next_filler_line())) if bridge else None
        )
        try:
            prepared = await answer_task
            if not self._cp_kb_origin_is_current(ws, origin):
                return True
            if bridge_task is not None:
                await bridge_task
            if not self._cp_kb_origin_is_current(ws, origin):
                return True
            if prepared is None:
                return False
            admitted = await self._cp_playable_admitted(prepared)
            if not self._cp_kb_origin_is_current(ws, origin):
                return True
            if not admitted:
                return False
            if self._cp_provider_spoke_since(committed_at):
                self._cp_compensate(CompensationEnum.KB_OFF_BAND_ANSWER, f"stale=native_spoke source={source}")
                return True
            return await self._cp_deliver_off_band_answer(ws, origin, query, prepared, source)
        finally:
            for task in (bridge_task, answer_task):
                if task is None:
                    continue
                if not task.done():
                    task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    def _cp_provider_spoke_since(self, moment: float) -> bool:
        return self.turn.last_audio_out_monotonic > moment

    async def _cp_answer_off_band(self, ws: Any, query: str, evidence: str) -> bool:
        return await self._cp_answer_kb(ws, query, evidence, False, "recovered")

    async def _cp_deliver_off_band_answer(
        self,
        ws: Any,
        origin: tuple[int, int],
        query: str,
        prepared: Playable,
        source: str,
    ) -> bool:
        turns_at_start = origin[1]
        if not self._cp_kb_origin_is_current(ws, origin):
            return True
        if self._cp_off_band_turn == turns_at_start:
            self._cp_compensate(CompensationEnum.KB_OFF_BAND_ANSWER, f"stale=already_answered source={source}")
            return True
        if not await self._cp_playable_admitted(prepared):
            return False
        if not self._cp_kb_origin_is_current(ws, origin):
            return True
        if self._cp_off_band_turn == turns_at_start:
            self._cp_compensate(CompensationEnum.KB_OFF_BAND_ANSWER, f"stale=already_answered source={source}")
            return True
        owed_since = self.debt.owed_since
        speak_started = time.monotonic()
        self._cp_off_band_turn = turns_at_start
        if self.turn.response_in_flight:
            self.turn.condemn_response = True
        self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.RESCUE_PLAYBACK)
        if isinstance(prepared, PreparedAnswer):
            heard_text = prepared.text
            generation_ms = prepared.generated.generation_ms
            heard_whole = await self._cp_play_prepared_reengagement(
                heard_text,
                prepared.whole(self._cp_audio_rate),
                turns_at_start,
                HeardSourceEnum.OFF_BAND_ANSWER,
                ResponsePurposeEnum.ANSWER,
            )
            answered = heard_whole
        else:
            self._cp_kb_streaming_turn = turns_at_start
            self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.FIRST_PART_PLAYBACK)
            continuation = asyncio.create_task(self._cp_continue_answer(prepared))
            self._cp_track_caller_side_task(continuation)
            try:
                heard_whole = await self._cp_play_streaming_reengagement(
                    prepared.first.text,
                    prepared.first.speech,
                    turns_at_start,
                    HeardSourceEnum.OFF_BAND_ANSWER,
                    ResponsePurposeEnum.ANSWER,
                    continuation,
                )
            finally:
                if not continuation.done():
                    continuation.cancel()
            continued = settled_result(continuation)
            answered = heard_whole and continued is not None
            heard_text = prepared.first.text if continued is None else continued.text
            completed = settled_result(prepared.completion)
            generation_ms = -1 if completed is None else completed.generated.generation_ms
        speak_ms = int((time.monotonic() - speak_started) * 1000)
        lead_ms = int((speak_started - owed_since) * 1000) if owed_since else -1
        self._cp_compensate(
            CompensationEnum.KB_OFF_BAND_ANSWER,
            f"source={source} query={query!r} chars={len(heard_text)} generation_ms={generation_ms} "
            f"lead_ms={lead_ms} speak_ms={speak_ms} barged={not heard_whole} "
            f"streamed={isinstance(prepared, AnswerStart)} answered={answered}",
        )
        if answered and self._cp_kb_turn_is_current(origin):
            self._cp_mark_turn_answered(turns_at_start)
        if self._cp_kb_origin_is_current(ws, origin):
            if not answered:
                self._cp_off_band_turn = -1
                if heard_whole:
                    await self._cp_inject_context(
                        ws,
                        f"{CONTEXT_PREFIX} собеседник услышал только начало ответа, его нужно продолжить, "
                        f"не повторяя: {heard_text}",
                    )
                return False
            await self._cp_inject_context(ws, f"{CONTEXT_PREFIX} собеседник уже услышал этот ответ: {heard_text}")
        return True

    async def _cp_playable_admitted(self, prepared: Playable) -> bool:
        try:
            return await asyncio.shield(prepared.verdict)
        except asyncio.CancelledError:
            if prepared.verdict.cancelled():
                return False
            raise

    async def _cp_continue_answer(self, start: AnswerStart) -> AnswerContinuation | None:
        chars = len(start.first.text)
        try:
            prepared = await asyncio.shield(start.completion)
        except asyncio.CancelledError:
            if start.completion.cancelled():
                return None
            raise
        except Exception:
            self._cp_compensate(CompensationEnum.KB_ANSWER_CUT, f"completion_failed chars={chars}")
            return None
        if prepared is None:
            self._cp_compensate(CompensationEnum.KB_ANSWER_CUT, f"generation_failed chars={chars}")
            return None
        if prepared.rest is None:
            if prepared.generated.first_part is None:
                self._cp_compensate(CompensationEnum.KB_ANSWER_CUT, f"first_part_diverged chars={chars}")
                return None
            return AnswerContinuation(prepared.text, None)
        try:
            allowed = await asyncio.shield(prepared.verdict)
        except asyncio.CancelledError:
            if prepared.verdict.cancelled():
                return None
            raise
        if not allowed:
            self._cp_compensate(CompensationEnum.KB_ANSWER_CUT, f"first_part_only chars={len(prepared.text)}")
            return None
        return AnswerContinuation(prepared.text, prepared.rest)

    async def _cp_verify_denial(self, ws: Any, question: str, already_heard: str) -> None:
        origin = (self._cp_tool_generation(), self._cp_caller_turns)
        if not self._cp_kb_origin_is_current(ws, origin):
            return
        snippets = await self._cp_kb_snippets(question)
        if not snippets:
            logger.info(f"{self._cp_label} - denial verified: the KB really has nothing for {question!r}")
            return
        if not self._cp_kb_origin_is_current(ws, origin):
            logger.info(f"{self._cp_label} - denial correction dropped: the turn moved on while we searched")
            return
        if self._cp_applied_intent(origin[1]) in (CallerIntentEnum.ASIDE, CallerIntentEnum.UNKNOWN):
            logger.info(
                f"{self._cp_label} - denial correction dropped: the turn was {self._cp_caller_intent.value}, "
                "not a question to us"
            )
            return
        self._cp_compensate(CompensationEnum.KB_UNSEARCHED_DENIAL, f"question={question!r}")
        if await self._cp_answer_off_band(ws, question, evidence=snippets):
            return
        logger.warning(
            f"{self._cp_label} - the model denied the KB but it holds {len(snippets)} chars for {question!r} "
            f"(heard={already_heard[:60]!r}) — no off-band answer either, so the denial stands"
        )

    def _cp_denial_to_verify(self, out: Any, committable: str) -> str | None:
        if out.narrated_search or self.debt.denial_checked:
            return None
        if not committable or not out.denied_the_knowledge_base():
            return None
        if not self._cp_rescue_store_id:
            return None
        return self._cp_caller_question()

    def _cp_kb_recovery_query(self, attempted_file_search: bool) -> str | None:
        if not attempted_file_search or not self._cp_rescue_store_id:
            return None
        return self._cp_pending_caller_text() or self._cp_response_prefetch_query()

    def _cp_response_prefetch_query(self) -> str:
        if self._cp_kb_prefetch_turn != self._cp_response_turn:
            return ""
        return self._cp_kb_prefetch_query

    def _cp_side_action_current(self, ws: Any, origin: tuple[int, int]) -> bool:
        return (
            ws is self.provider_ws
            and origin == (self._cp_tool_generation(), self._cp_caller_turns)
            and not self._cp_caller_voice_active
            and not (self._cp_owns_caller_turns and self.caller_turn.provisional_pending)
            and not self._cp_call_over
            and self._reflex_session_live
        )

    def _cp_forget_callback_request(self) -> None:
        self._cp_callback_request_sequence = None
        self._cp_callback_confirmation_ask = None
        self._cp_callback_readback = None

    async def _cp_schedule_callback(self, consent: CallbackConsentEnum) -> bool:
        ws = self.provider_ws
        origin = (self._cp_tool_generation(), self._cp_caller_turns)

        def current() -> bool:
            return self._cp_side_action_current(ws, origin)

        if not current():
            return False
        caller_sequence = last_caller_sequence(self.state.messages)
        if caller_sequence is None or self._cp_callback_attempt_sequence == caller_sequence:
            return False
        transcript = tuple(self.state.messages[: caller_sequence + 1])
        self._cp_callback_attempt_sequence = caller_sequence
        if self._cp_callback_ineligible:
            logger.info(f"{self._cp_label} - callback still refused for this call; not repeating the line")
            return False
        self._cp_note_callback_request([SideActionEnum.SCHEDULE_CALLBACK])
        async with db_context() as db:
            allowed, reason = await can_workspace_make_calls(db, self.assistant_config.workspace_id)
        if not current():
            return False
        if not allowed:
            logger.warning(f"{self._cp_label} - callback refused, workspace cannot place calls: {reason}")
            self._cp_callback_ineligible = True
            return await self._cp_callback_notice(CALLBACK_INELIGIBLE_LINE, CALLBACK_INELIGIBLE_WHISPER)
        lapsed_before = self._cp_orphan_until
        played = False
        extract_task = asyncio.create_task(self._cp_extract_callback_time(transcript))
        first_booking = self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is None
        if not await self._cp_settled_within_dead_air(extract_task) and current() and first_booking:
            played = await self._cp_bridge_the_wait(extract_task, CALLBACK_FILLER_LINE)
        extracted = await extract_task
        if not await self._cp_floor_stayed_ours(origin[1], lapsed_before, played, 0.0) or not current():
            return False
        if extracted is not None and extracted.request_state in (
            CallbackRequestEnum.ABSENT,
            CallbackRequestEnum.WITHDRAWN,
        ):
            logger.info(
                f"{self._cp_label} - schedule_callback without a live request in the transcript; nothing to book"
            )
            self._cp_forget_callback_request()
            return False
        if extracted is None:
            logger.info(f"{self._cp_label} - callback extraction unusable; request kept, nothing booked or announced")
            if self.provider_ws is not None and self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is None:
                await self._cp_whisper(self.provider_ws, CALLBACK_UNVERIFIED_WHISPER)
            return False
        readback = self._cp_confirmed_callback_readback(extracted, transcript)
        terms = readback.terms if readback is not None else self._cp_callback_terms(extracted)
        match terms:
            case CallbackGapEnum.NO_TIME:
                booked = self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is not None
                if self.realtime.native_turns:
                    return await self._cp_callback_notice(
                        CALLBACK_TIME_LINE, CALLBACK_MOVE_TIME_WHISPER if booked else CALLBACK_FAILED_WHISPER
                    )
                if consent is CallbackConsentEnum.CLASSIFIED and self.provider_ws is not None:
                    await self._cp_whisper(
                        self.provider_ws, CALLBACK_MOVE_TIME_WHISPER if booked else CALLBACK_FAILED_WHISPER
                    )
                return False
            case CallbackGapEnum.NO_NUMBER:
                repeat_line = self._cp_spoken_line(
                    SpokenLineEnum.CALLBACK_NUMBER_REPEAT_DTMF
                    if self._cp_supports_dtmf
                    else SpokenLineEnum.CALLBACK_NUMBER_REPEAT
                )
                return await self._cp_callback_notice(repeat_line, CALLBACK_FAILED_WHISPER)
        committed_key = terms.committed_key
        if self._side_action_committed(SideActionEnum.SCHEDULE_CALLBACK, committed_key):
            return False
        if not self._cp_callback_read_back(terms, extracted, caller_sequence):
            return False
        if consent is CallbackConsentEnum.EXTRACTED and extracted.request_state is not CallbackRequestEnum.CONFIRMED:
            logger.info(
                f"{self._cp_label} - the callback request stands but the caller has not confirmed it; not booking"
            )
            self._cp_note_callback_confirmation_owed(terms, extracted)
            return False
        if consent is CallbackConsentEnum.EXTRACTED and readback is None:
            logger.info(f"{self._cp_label} - the cited consent does not follow the delivered read-back; not booking")
            return False
        notes = extracted.notes or (readback.notes if readback is not None else None)
        outcome = await asyncio.shield(self._cp_admit_callback(terms, notes, (ws, *origin)))
        match outcome:
            case CallbackBookingEnum.SKIPPED:
                return False
            case CallbackBookingEnum.FAILED:
                if not current():
                    return False
                return await self._cp_callback_notice(CALLBACK_UNAVAILABLE_LINE, CALLBACK_FAILED_WHISPER)
            case CallbackBookingEnum.BOOKED | CallbackBookingEnum.MOVED:
                pass
            case _ as unreachable:
                assert_never(unreachable)
        if not current():
            return False
        notice = self._cp_callback_result_notice
        if notice is None or notice.receipt != committed_key:
            return False
        return await self._cp_deliver_callback_result(notice)

    async def _cp_deliver_callback_result(self, notice: CallbackResultNotice) -> bool:
        if (
            notice is not self._cp_callback_result_notice
            or notice.delivery is not CallbackDeliveryEnum.PENDING
            or not self._side_action_committed(SideActionEnum.SCHEDULE_CALLBACK, notice.receipt)
        ):
            return False
        notice.delivery = CallbackDeliveryEnum.PLAYING
        try:
            spoken = await self._cp_callback_notice(notice.line, notice.whisper)
            if spoken:
                notice.delivery = CallbackDeliveryEnum.HEARD
            return spoken
        finally:
            if notice.delivery is CallbackDeliveryEnum.PLAYING:
                notice.delivery = CallbackDeliveryEnum.PENDING

    def _cp_dictated_callback_number(self, spoken: str | None) -> str | None:
        number = extracted_callback_number(spoken)
        if number is None:
            return None
        said = [m.content for m in self.state.messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]
        if digits_the_caller_said(number, said):
            return number
        logger.warning(f"{self._cp_label} - callback number {number} was never spoken aloud in this call — refusing it")
        return None

    async def _cp_callback_notice(self, line: str, whisper: str) -> bool:
        turn = self._cp_caller_turns
        spoken = await self._cp_play_reengagement(line, HeardSourceEnum.NOTICE, ResponsePurposeEnum.CONTROL)
        if spoken and turn == self._cp_caller_turns and self._cp_caller_intent is not CallerIntentEnum.QUESTION:
            self._cp_mark_turn_answered(turn)
        told = CALLBACK_TOLD_SUFFIX if spoken else CALLBACK_NOT_TOLD_SUFFIX
        await self._cp_whisper(self.provider_ws, f"{whisper}{told}")
        return spoken

    async def _cp_settled_within_dead_air(self, task: asyncio.Task) -> bool:
        while not task.done():
            remaining = TIMEOUTS.DEAD_AIR_BUDGET - self._cp_elapsed_silence()
            if remaining <= 0:
                return False
            budget = asyncio.create_task(self.clock.wait(remaining))
            await asyncio.wait({task, budget}, return_when=asyncio.FIRST_COMPLETED)
            budget.cancel()
        return True

    def _cp_note_callback_request(self, actions: list[SideActionEnum]) -> None:
        if SideActionEnum.SCHEDULE_CALLBACK in actions and self._cp_callback_request_sequence is None:
            self._cp_callback_request_sequence = last_caller_sequence(self.state.messages)

    def _cp_callback_terms(self, extracted: ExtractedCallback) -> CallbackTerms | CallbackGapEnum:
        callback_dt = parse_local_future_iso(extracted.datetime_iso, CONFIG.TIMEZONE)
        asap = callback_dt is None and extracted.asap
        if asap:
            callback_dt = utcnow() + timedelta(minutes=CALLBACK_ASAP_LEAD_MINUTES)
        if callback_dt is None:
            return CallbackGapEnum.NO_TIME
        callback_dt = callback_dt.replace(second=0, microsecond=0)
        match extracted.destination:
            case CallbackDestinationEnum.CURRENT_LINE:
                target_number = None
            case CallbackDestinationEnum.ALTERNATE:
                target_number = self._cp_dictated_callback_number(extracted.phone)
            case CallbackDestinationEnum.UNCHANGED:
                target_number = self._cp_confirmed_callback_number
            case _:
                assert_never(extracted.destination)
        if extracted.destination is CallbackDestinationEnum.ALTERNATE and target_number is None:
            return CallbackGapEnum.NO_NUMBER
        when = CALLBACK_ASAP_KEY if asap else callback_dt.isoformat()
        return CallbackTerms(callback_dt, asap, target_number, f"{when}|{target_number or ''}")

    def _cp_callback_consented(self, decision: ControlOutcome) -> bool:
        caller_sequence = last_caller_sequence(self.state.messages)
        return (
            caller_sequence is not None
            and SideActionEnum.SCHEDULE_CALLBACK not in decision.actions
            and not any(
                action in decision.actions for action in (SideActionEnum.CANCEL_CALLBACK, SideActionEnum.OPT_OUT)
            )
            and self._cp_callback_request_sequence is not None
            and (
                self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is None
                or SideActionEnum.SCHEDULE_CALLBACK in decision.pending_actions
            )
            and not self._cp_callback_ineligible
            and decision.intent is not CallerIntentEnum.HOLD
        )

    def _cp_admit_callback(
        self,
        terms: CallbackTerms,
        notes: str | None,
        authority: tuple[Any, int, int] | None,
    ) -> asyncio.Task[CallbackBookingEnum]:
        admitted_sequence = last_caller_sequence(self.state.messages)

        async def book() -> CallbackBookingEnum:
            if self._cp_callback_lock is None:
                self._cp_callback_lock = asyncio.Lock()
            async with self._cp_callback_lock:
                if self._side_action_committed(SideActionEnum.SCHEDULE_CALLBACK, terms.committed_key):
                    return CallbackBookingEnum.SKIPPED
                if authority is not None and not self._cp_side_action_current(authority[0], authority[1:]):
                    return CallbackBookingEnum.SKIPPED
                moving = self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is not None
                if not await self._cp_create_callback(terms.callback_dt, notes, terms.target_number, moving):
                    return CallbackBookingEnum.FAILED
                self._cp_confirmed_callback_number = terms.target_number
                self._mark_side_action_committed(SideActionEnum.SCHEDULE_CALLBACK, terms.committed_key)
                self._forget_side_action(SideActionEnum.CANCEL_CALLBACK)
                self._cp_callback_booked_sequence = admitted_sequence
                local_dt = terms.callback_dt.astimezone(ZoneInfo(CONFIG.TIMEZONE))
                when = f"{local_dt:%d.%m в %H:%M}" + (f", номер {terms.target_number}" if terms.target_number else "")
                self._cp_callback_result_notice = CallbackResultNotice(
                    terms.committed_key,
                    callback_scheduled_line(
                        local_dt,
                        datetime.now(local_dt.tzinfo),
                        terms.target_number is not None,
                        moving,
                    ),
                    CALLBACK_DONE_WHISPER.format(when=when),
                    CallbackDeliveryEnum.PENDING,
                )
                return CallbackBookingEnum.MOVED if moving else CallbackBookingEnum.BOOKED

        task = asyncio.create_task(book())
        self._cp_callback_booking = task
        return task

    async def _cp_await_callback_booking(self) -> None:
        task = self._cp_callback_booking
        if task is not None and not task.done():
            await asyncio.wait({task})

    def _cp_callback_booking_in_flight(self) -> bool:
        task = self._cp_callback_booking
        return task is not None and not task.done()

    def _cp_withdrawal_sequence(self, extracted: ExtractedCallback, transcript: Sequence[MessageInput]) -> int | None:
        if extracted.request_state is not CallbackRequestEnum.WITHDRAWN or extracted.request_turn is None:
            return None
        withdrawn = transcript[extracted.request_turn]
        return next((index for index, message in enumerate(self.state.messages) if message is withdrawn), None)

    async def _cp_drop_booked_callback(self, booked: str, turn: int) -> CallbackCancelEnum:
        if self._cp_callback_lock is None:
            self._cp_callback_lock = asyncio.Lock()
        async with self._cp_callback_lock:
            if booked != self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK):
                return CallbackCancelEnum.SKIPPED
            self._cp_callback_attempt_sequence = last_caller_sequence(self.state.messages)
            if not await self._cp_drop_callback():
                return CallbackCancelEnum.FAILED
            self._forget_side_action(SideActionEnum.SCHEDULE_CALLBACK)
            self._mark_side_action_committed(SideActionEnum.CANCEL_CALLBACK, booked)
            self._cp_forget_callback_request()
            self._cp_callback_booked_sequence = None
            self._cp_confirmed_callback_number = None
            self._cp_compensate(CompensationEnum.CALLBACK_CANCELLED, f"turn={turn}")
            return CallbackCancelEnum.CANCELLED

    async def _cp_reconcile_withdrawal_at_hangup(self, booked: str) -> bool:
        booked_at = self._cp_callback_booked_sequence
        transcript = callback_transcript(self.state.messages)
        extracted = await self._cp_extract_callback_time(transcript)
        if extracted is None:
            return False
        withdrawn_at = self._cp_withdrawal_sequence(extracted, transcript)
        if withdrawn_at is None or (booked_at is not None and withdrawn_at <= booked_at):
            return False
        if await self._cp_drop_booked_callback(booked, self._cp_caller_turns) is not CallbackCancelEnum.CANCELLED:
            return False
        logger.info(f"{self._cp_label} - the caller withdrew the callback before hanging up → row dropped")
        return True

    async def _cp_book_confirmed_callback(
        self,
        extracted: ExtractedCallback,
        authority: tuple[Any, int, int] | None,
        snapshot: Sequence[MessageInput],
    ) -> bool:
        readback = self._cp_confirmed_callback_readback(extracted, snapshot)
        if readback is None:
            return False
        async with db_context() as db:
            allowed, reason = await can_workspace_make_calls(db, self.assistant_config.workspace_id)
        if not allowed:
            logger.info(f"{self._cp_label} - confirmed callback not booked, workspace cannot place calls: {reason}")
            self._cp_callback_ineligible = True
            return False
        notes = extracted.notes or readback.notes
        outcome = await asyncio.shield(self._cp_admit_callback(readback.terms, notes, authority))
        return outcome in (CallbackBookingEnum.BOOKED, CallbackBookingEnum.MOVED)

    async def _cp_commit_consented_callback(self) -> bool:
        await self._cp_await_callback_booking()
        booked = self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK)
        if booked is not None:
            await self._cp_reconcile_withdrawal_at_hangup(booked)
            return False
        if (
            self._cp_callback_request_sequence is None
            or self._side_action_value(SideActionEnum.OPT_OUT) is not None
            or self._cp_callback_ineligible
            or self._cp_current_callback_readback() is None
        ):
            return False
        snapshot = tuple(self.state.messages)
        extracted = await self._cp_extract_callback_time(snapshot)
        if extracted is None or not await self._cp_book_confirmed_callback(extracted, None, snapshot):
            return False
        self._cp_compensate(CompensationEnum.CALLBACK_BOOKED_ON_HANGUP, f"turn={self._cp_caller_turns}")
        return True

    async def _cp_settle_consented_callback(self) -> None:
        try:
            await self._cp_commit_consented_callback()
        except Exception:
            logger.exception(f"{self._cp_label} - consented callback could not be settled at hang-up")

    def _cp_callback_read_back(
        self,
        terms: CallbackTerms,
        extracted: ExtractedCallback,
        caller_sequence: int,
    ) -> bool:
        readback = self._cp_current_callback_readback()
        if (
            readback is not None
            and readback.terms.committed_key == terms.committed_key
            and caller_sequence > readback.after_sequence
        ):
            return True
        self._cp_callback_readback = None
        self._cp_compensate(CompensationEnum.CALLBACK_READBACK_REQUIRED, f"turn={self._cp_caller_turns}")
        self._cp_note_callback_confirmation_owed(terms, extracted)
        return False

    def _cp_current_callback_readback(self) -> CallbackReadback | None:
        readback = self._cp_callback_readback
        if readback is None or not 0 <= readback.after_sequence < len(self.state.messages):
            return None
        row = self.state.messages[readback.after_sequence]
        if row.speaker is not SpeakerEnum.ASSISTANT or row.interrupted or row.content != readback.line:
            return None
        return readback

    def _cp_confirmed_callback_readback(
        self, extracted: ExtractedCallback, messages: Sequence[MessageInput]
    ) -> CallbackReadback | None:
        readback = self._cp_current_callback_readback()
        transcript = callback_transcript(messages)
        if (
            readback is None
            or extracted.request_state is not CallbackRequestEnum.CONFIRMED
            or extracted.request_turn is None
            or not 0 <= extracted.request_turn < len(transcript)
        ):
            return None
        consent = transcript[extracted.request_turn]
        if not any(message is consent for message in messages[readback.after_sequence + 1 :]):
            return None
        if readback.terms.callback_dt <= utcnow():
            return None
        return readback

    def _cp_note_callback_confirmation_owed(self, terms: CallbackTerms, extracted: ExtractedCallback) -> None:
        request = self._cp_callback_request_sequence
        readback = self._cp_current_callback_readback()
        if (
            request is None
            or self._cp_caller_intent is CallerIntentEnum.HOLD
            or (readback is not None and readback.terms.committed_key == terms.committed_key)
        ):
            return
        local_dt = terms.callback_dt.astimezone(ZoneInfo(CONFIG.TIMEZONE))
        spoken = {"datetime": CALLBACK_SOON_WORDING if terms.asap else f"{local_dt:%d.%m в %H:%M}"}
        if terms.target_number is not None:
            spoken["phone"] = dictated_form(extracted.phone, terms.target_number)
        self._cp_callback_confirmation_ask = CallbackConfirmationAsk(
            self._cp_caller_turns,
            request,
            terms,
            extracted.notes,
            spoken,
        )

    async def _cp_ask_owed_callback_confirmation(self, caller_turn: int, reply_settled: bool) -> bool:
        ask = self._cp_callback_confirmation_ask
        ws = self.provider_ws
        if (
            ask is None
            or ask.caller_turn != caller_turn
            or ws is None
            or self._cp_caller_voice_active
            or self._cp_call_over
            or self._cp_ending
            or self._cp_callback_ineligible
            or self._cp_callback_request_sequence != ask.request_sequence
            or self._side_action_committed(SideActionEnum.SCHEDULE_CALLBACK, ask.terms.committed_key)
        ):
            return False
        if not reply_settled and not self.realtime.native_turns:
            return False
        moving = self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is not None
        pending = CALLBACK_NOT_MOVED_PREFIX if moving else CALLBACK_NOT_BOOKED_PREFIX
        rest = (
            "Не повторяй его; ответь на другой вопрос собеседника."
            if self._cp_caller_intent is CallerIntentEnum.QUESTION
            else "Дождись ответа."
        )
        adopted = self._cp_native_callback_readback(ask)
        if adopted is not None:
            self._cp_callback_readback = adopted
            self._cp_callback_confirmation_ask = None
            self._cp_compensate(CompensationEnum.CALLBACK_READBACK_ADOPTED, f"turn={caller_turn}")
            await self._cp_whisper(ws, f"{pending} Собеседнику уже задан вопрос: «{adopted.line}». {rest}")
            return True
        if self._cp_callback_ask_redriven is ask:
            return False
        self._cp_compensate(CompensationEnum.CALLBACK_CONFIRMATION_REQUESTED, f"turn={caller_turn}")
        logger.info(f"{self._cp_label} - callback terms need confirmation; asking the caller")
        authority = (self._cp_tool_generation(), caller_turn)
        line = callback_confirmation_line(ask.spoken, moving)
        speech = await self._cp_synthesize_reengagement(line)
        if not self._cp_side_action_current(ws, authority):
            return False
        if speech is not None:
            quiet = await self._cp_floor_stayed_ours(
                caller_turn,
                self._cp_orphan_until,
                True,
                max(0.0, -self._cp_elapsed_silence()),
            )
            if not quiet or not self._cp_side_action_current(ws, authority):
                return False
            origin, _ = await self._cp_play_injected(
                line,
                speech,
                caller_turn,
                HeardSourceEnum.NOTICE,
                ResponsePurposeEnum.CONTROL,
                None,
            )
            if origin is not None and origin.history_sequence is not None:
                self._cp_callback_readback = CallbackReadback(ask.terms, ask.notes, origin.history_sequence, line)
            delivered = self._cp_current_callback_readback() is not None
            if delivered:
                self._cp_callback_confirmation_ask = None
            if not self._cp_side_action_current(ws, authority):
                return delivered
            if delivered:
                if self._cp_caller_intent is not CallerIntentEnum.QUESTION:
                    self._cp_mark_turn_answered(caller_turn)
                self.debt.continuation_expected = False
                await self._cp_whisper(ws, f"{pending} Собеседнику уже задан вопрос: «{line}». {rest}")
                return True
        self._cp_callback_ask_redriven = ask
        await self._cp_whisper(ws, f"{pending} Произнеси без изменений: «{line}». {rest}")
        self.debt.continuation_expected = True
        self._cp_owe_the_caller()
        await self._cp_redrive_answer(ws, control_reply_command(), None)
        return True

    def _cp_native_callback_readback(self, ask: CallbackConfirmationAsk) -> CallbackReadback | None:
        caller_sequence = last_caller_sequence(self.state.messages)
        if caller_sequence is None:
            return None
        moving = self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is not None
        expected = callback_confirmation_line(ask.spoken, moving)
        for index in range(len(self.state.messages) - 1, caller_sequence, -1):
            row = self.state.messages[index]
            if row.speaker is not SpeakerEnum.ASSISTANT or row.kind is not MessageKindEnum.SPEECH:
                continue
            exact = not row.interrupted and reads_back_callback_exactly(row.content, expected)
            return CallbackReadback(ask.terms, ask.notes, index, row.content) if exact else None
        return None

    async def _cp_ask_for_callback_terms(self, spoken: dict[str, str]) -> None:
        logger.info(f"{self._cp_label} - callback terms incomplete at the goodbye; asking for them first")
        if self.provider_ws is not None:
            await self._cp_whisper(self.provider_ws, callback_readback_whisper(spoken, False))

    def _side_action_committed(self, action: SideActionEnum, value: str) -> bool:
        return self._completed_side_actions.get(action) == value

    def _side_action_value(self, action: SideActionEnum) -> str | None:
        return self._completed_side_actions.get(action)

    def _forget_side_action(self, action: SideActionEnum) -> None:
        self._completed_side_actions = {k: v for k, v in self._completed_side_actions.items() if k is not action}

    def _mark_side_action_committed(self, action: SideActionEnum, value: str) -> None:
        self._completed_side_actions = {**self._completed_side_actions, action: value}

    async def _cp_extract_callback_time(self, messages: Sequence[MessageInput]) -> ExtractedCallback | None:
        transcript = callback_transcript(messages)
        prompt = callback_prompt(transcript)
        if len(prompt.encode()) > LIMITS.CALLBACK_EXTRACT_BYTES:
            logger.warning(f"{self._cp_label} - callback context exceeds its bound; extraction withheld")
            return None
        try:
            async with asyncio.timeout(CALLBACK_EXTRACT_DEADLINE):
                result = await callback_extract_agent.run(
                    prompt,
                    deps=CallbackDeps(current_time=current_business_time()),
                )
        except Exception:
            logger.exception(f"{self._cp_label} - callback time extraction failed")
            return None
        if result.usage is not None:
            self._cp_record_chat_cost(CostCategoryEnum.TIME_PARSING, result.usage)
        if not callback_output_valid(result.output, transcript):
            logger.warning(f"{self._cp_label} - callback extraction has an invalid source or conflicting destination")
            return None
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
                self.debt.empty_text_streak += 1
                if self.debt.empty_text_exhausted:
                    return await self._escalate_empty_text_loop(error)
                self._cp_compensate(CompensationEnum.EMPTY_TEXT_REPROMPT, f"streak={self.debt.empty_text_streak}")
            await self._cp_apply_control_tail(
                self.state.waiting_for_initial_greeting,
                produced=False,
                kb_query=kb_query,
                verdict=TurnVerdictEnum.EMPTY,
                response_text="",
                origin=None,
            )
            return True
        self._cp_compensate(CompensationEnum.PROVIDER_ERROR_SWALLOWED, f"error={str(error)[:200]!r}")
        return True

    async def _escalate_empty_text_loop(self, error: Any) -> bool:
        if not self._reconnect_budget_left(error, "empty-text loop"):
            return False
        self._cp_compensate(CompensationEnum.EMPTY_TEXT_RECONNECT, f"streak={self.debt.empty_text_streak}")
        await self._request_reconnect()
        return True

    async def _escalate_transient_provider_error(self, error: Any) -> bool:
        if not self._reconnect_budget_left(error, "provider server error"):
            return False
        self._cp_compensate(CompensationEnum.PROVIDER_TRANSIENT_RECONNECT, f"error={str(error)[:120]!r}")
        await self._request_reconnect()
        return True

    def _reconnect_budget_left(self, error: Any, what: str) -> bool:
        if self.debt.can_reconnect:
            return True
        logger.error(f"{self._cp_label} - {what} persists (reconnects={self.debt.reconnects}) → ending: {error}")
        return False

    async def _request_reconnect(self) -> None:
        await self._cp_drain_side_actions()
        self._reconnect_requested = True

    def _cp_spoken_this_turn(self) -> str:
        origin = self._cp_answer_origin
        if (
            origin is None
            or origin.history is None
            or (origin.generation, origin.caller_turn) != (self._cp_tool_generation(), self._cp_caller_turns)
        ):
            return ""
        return origin.history.content

    def _cp_pending_caller_text(self) -> str | None:
        if self.debt.answered_turn == self._cp_caller_turns or self._cp_caller_transcript.new_speech:
            return None
        return self._cp_caller_question()

    def _cp_last_caller_text(self) -> str | None:
        return next((msg.content for msg in reversed(self.state.messages) if msg.speaker is SpeakerEnum.CALLER), None)

    def _cp_caller_question(self) -> str | None:
        parts = []
        for msg in reversed(self.state.messages):
            if msg.speaker == SpeakerEnum.CALLER:
                parts.append(msg.content)
            elif parts and msg.speaker == SpeakerEnum.ASSISTANT:
                break
        return "\n".join(reversed(parts)) if parts else None

    def _build_transcript_tail(self, turns: int) -> str:
        tail = [m for m in self.state.messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]
        return "\n".join(
            f"{'Клиент' if m.speaker == SpeakerEnum.CALLER else 'Ассистент'}: {speech_text(m.content, m.interrupted)}"
            for m in tail[-turns:]
        )

    def _build_conversation_transcript(self) -> str:
        return self._build_transcript_tail(len(self.state.messages))

    def _launch_control_decision(self, messages: list[MessageInput], placement: TurnPlacementEnum) -> None:
        if self.realtime.native_turns and not self.assistant_config.teammates:
            if placement is TurnPlacementEnum.NEW_TURN:
                self._routed_this_utterance = False
            return
        last_caller = next((m.content for m in reversed(messages) if m.speaker == SpeakerEnum.CALLER), None)
        if last_caller is None:
            return
        if placement is TurnPlacementEnum.NEW_TURN:
            self._routed_this_utterance = False
        elif self._routed_this_utterance:
            logger.info(f"{self._cp_label} - skip control decision (already routed this utterance)")
            return
        if self._control_task is not None and not self._control_task.done():
            self._control_task.cancel()
        self._control_task = self._start_control(messages, announced_handoff=False)
        self._cp_control_turn = self._cp_caller_turns
        if self._cp_reply_waits_for_control:
            self.turn.routing_pending = True
            self._cp_spawn_control_tail(False, False, None, None, "")

    def _start_control(self, messages: list[MessageInput], announced_handoff: bool) -> asyncio.Task[ControlOutcome]:
        context = (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)
        return asyncio.create_task(self._run_control(messages, announced_handoff, context))

    async def _run_control(
        self,
        messages: list[MessageInput],
        announced_handoff: bool,
        context: tuple[Any, int, int],
    ) -> ControlOutcome:
        if self._cp_call_over or context != (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns):
            return ControlOutcome(ControlAction.STAY, None, None)
        intent = None if self.realtime.native_turns else self._launch_intent_preverdict(messages)
        classify = asyncio.create_task(self._cp_classify(messages, announced_handoff))
        self._cp_keep_inference(classify)
        outcome = await asyncio.shield(classify)
        if intent is not None:
            outcome = with_caller_intent(outcome, await asyncio.shield(intent))
        if not self._cp_call_over and context == (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns):
            self._cp_note_control_health(outcome)
            if intent is None:
                return outcome
            self._cp_note_callback_request(outcome.pending_actions)
            self._cp_caller_intent = outcome.intent
            self._cp_verdict_applied_turn = context[2]
            if outcome.intent is CallerIntentEnum.HOLD:
                self._cp_grant_hold()
            elif outcome.intent is CallerIntentEnum.ASIDE:
                await self._cp_hold_aside()
            else:
                await self._cp_release_verdict_now()
        return outcome

    def _cp_keep_inference(self, task: asyncio.Task) -> None:
        if self._cp_inference_tasks is None:
            self._cp_inference_tasks = set()
        self._cp_inference_tasks.add(task)
        task.add_done_callback(self._cp_settle_inference)

    def _cp_settle_inference(self, task: asyncio.Task) -> None:
        if self._cp_inference_tasks is not None:
            self._cp_inference_tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.warning(f"{self._cp_label} - a classification nobody waited for failed", exc_info=error)

    async def _cp_classify(self, messages: list[MessageInput], announced_handoff: bool) -> ControlOutcome:
        teammates = self.assistant_config.teammates if self.transfer_count < LIMITS.MAX_TRANSFERS_PER_CALL else []
        scope = covered_zone(self.assistant_config.specialty, self.assistant_config.description)
        if self.realtime.native_turns:
            outcome = await decide_route(messages, teammates, self.assistant_config.name, scope)
        else:
            outcome = await decide_action(
                messages,
                teammates,
                self.assistant_config.name,
                scope,
                announced_handoff,
                self._completed_side_actions,
                self._cp_callback_booking_in_flight(),
            )
        if outcome.usage is not None:
            self._cp_record_chat_cost(CostCategoryEnum.CONTROL_PLANE, outcome.usage)
        elif outcome.failed:
            self._cp_record_vendor_cost(CostCategoryEnum.CONTROL_PLANE, DEFAULT_AGENT_MODEL, {}, {}, False)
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

    async def _resolve_pending_control(self, origin: ResponseOrigin | None) -> ControlOutcome | None:
        if self.realtime.native_turns:
            if origin is None or not self._cp_response_origin_is_current(origin):
                return None
            outcome, origin.control = origin.control, None
            return outcome
        if self._control_task is None:
            return None
        task = self._control_task
        outcome: ControlOutcome | None = None
        try:
            with contextlib.suppress(asyncio.CancelledError):
                outcome = await task
        finally:
            if self._control_task is task:
                self._control_task = None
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
        self._routed_this_utterance = False

    def _cp_spawn_control_tail(
        self,
        is_greeting: bool,
        produced: bool,
        kb_query: str | None,
        verdict: TurnVerdictEnum | None,
        response_text: str,
    ) -> None:
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id) if verdict is not None else None
        if self._cp_tail_lock is None:
            self._cp_tail_lock = asyncio.Lock()
        self._cp_tail_task = asyncio.create_task(
            self._cp_run_control_tail(
                self._cp_caller_turns,
                is_greeting,
                produced,
                kb_query,
                verdict,
                response_text,
                origin,
                self._cp_tool_generation(),
                self.provider_ws,
            )
        )

    def _cp_spawn_denial_check(self, question: str, already_heard: str) -> None:
        if self._cp_tail_lock is None:
            self._cp_tail_lock = asyncio.Lock()
        self._cp_denial_task = asyncio.create_task(
            self._cp_run_denial_check(
                self.provider_ws,
                (self._cp_tool_generation(), self._cp_caller_turns),
                question,
                already_heard,
            )
        )

    async def _cp_run_denial_check(self, ws: Any, origin: tuple[int, int], question: str, already_heard: str) -> None:
        async with self._cp_tail_lock:
            if not self._cp_kb_origin_is_current(ws, origin):
                return
            try:
                await self._cp_verify_denial(ws, question, already_heard)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(f"{self._cp_label} - denial verification failed")

    async def _cp_run_control_tail(
        self,
        caller_turn: int,
        is_greeting: bool,
        produced: bool,
        kb_query: str | None,
        verdict: TurnVerdictEnum | None,
        response_text: str,
        origin: ResponseOrigin | None,
        generation: int,
        ws: Any,
    ) -> None:
        async with self._cp_tail_lock:
            if (
                caller_turn != self._cp_caller_turns
                or generation != self._cp_tool_generation()
                or ws is not self.provider_ws
                or self._cp_call_over
                or (origin is not None and not self._cp_response_origin_is_current(origin))
            ):
                return
            try:
                await self._cp_apply_control_tail(is_greeting, produced, kb_query, verdict, response_text, origin)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(f"{self._cp_label} - control tail failed")

    async def _cp_await_tail(self) -> None:
        for task in (self._cp_kb_recovery_task, self._cp_tail_task):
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
        if self._cp_kb_recovery_task is not None and not self._cp_kb_recovery_task.done():
            self._cp_kb_recovery_task.cancel()
        self._cp_kb_recovery_task = None
        self._cp_drop_kb_speculation()

    def _cp_owe_the_remedy(self) -> None:
        self.debt.owe_remedy(self.clock.now())

    def _cp_settle_correction(self, out: Any, heard: bool, committable: str) -> None:
        if not self.debt.correction_pending:
            return
        self.debt.correction_pending = False
        self._cp_compensate(
            CompensationEnum.KB_CORRECTION_OUTCOME,
            f"heard={heard} narrated={out.narrated_search} denied={out.denied_the_knowledge_base()} "
            f"said={committable[:120]!r}",
        )

    def _cp_owe_the_caller(self) -> None:
        self.debt.owe_caller(self.clock.now())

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
            if (
                self.provider_ws is not None
                and self.provider_ws is self._cp_contaminated_ws
                and not self._reconnect_requested
                and not self._cp_speech_in_flight
                and not self._cp_caller_voice_active
                and not self._cp_call_over
            ):
                await self._cp_escalate_unresponsive_session()
                return
            await self._cp_settle_response_debt()
            await self._cp_rescue_midstream_stall()
        except Exception:
            logger.exception(f"{self._cp_label} - response-debt tick failed")

    async def _cp_rescue_midstream_stall(self) -> None:
        turn = self.turn
        if self.realtime.owns_response_timeout(self.provider_ws, self._cp_active_response_id):
            return
        if not turn.response_in_flight or self.debt.owed_since or not turn.audio_forwarded:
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
        self.debt.reopen(self._cp_caller_turns, self.clock.now())
        self.debt.continuation_expected = True
        turn.response_in_flight = False
        await self._cp_redrive_answer(self.provider_ws, midstream_continue_command(spoken), None)
        self._cp_owe_the_remedy()

    def _cp_debt_state(self, ctx: TickContext, owed_since: float) -> str:
        fields = {
            "quiet_ms": int((ctx.now - quiet_since(owed_since, ctx)) * 1000),
            "owed_ms": int((ctx.now - owed_since) * 1000),
            "after": self.turn.last_provider_event_kind or "none",
            "in_flight": self.turn.response_in_flight,
            "greeting": ctx.greeting,
            "tool": ctx.tool_in_flight,
            **self.debt.snapshot(),
        }
        return " ".join(f"{key}={value}" for key, value in fields.items())

    def _cp_tick_context(self, speculation_allowed: bool) -> TickContext:
        speculation = self._cp_kb_speculation
        return TickContext(
            now=self.clock.now(),
            quiet_deadline=TIMEOUTS.PROVIDER_QUIET_DEADLINE,
            dead_air_budget=TIMEOUTS.DEAD_AIR_BUDGET,
            routing_deadline=CONTROL_TIMEOUT + TIMEOUTS.PROVIDER_QUIET_DEADLINE,
            last_audio_out=self.turn.last_audio_out_monotonic,
            last_provider_event=self.turn.last_provider_event_monotonic,
            last_response_request=self.turn.last_response_request_monotonic,
            self_speaking=self._cp_self_speech is not None,
            session_live=self.provider_ws is not None and not self.state.finalized,
            busy=bool(
                self._cp_caller_speaking
                or self._cp_ending
                or self._cp_swap_settling
                or self._cp_speech_in_flight
                or self.realtime.owns_response_timeout(self.provider_ws, self._cp_active_response_id)
            ),
            routing_pending=self.turn.routing_pending,
            reply_held=self.turn.awaiting_verdict,
            speculation_ready=(
                speculation_allowed
                and speculation is not None
                and self._cp_kb_speculation_key is not None
                and self._cp_kb_speculation_ready(self.provider_ws, self._cp_kb_speculation_key[3])
            ),
            kb_recovery_in_flight=self._cp_kb_recovery_in_flight(),
            greeting=self.state.waiting_for_initial_greeting,
            tool_in_flight=self.tool_runner.has_in_flight,
        )

    def _cp_decide_tick(self, speculation_allowed: bool) -> tuple[TickActionEnum, TickContext, float]:
        owed_since = self.debt.owed_since
        ctx = self._cp_tick_context(speculation_allowed)
        return self.debt.decide_on_tick(ctx), ctx, owed_since

    async def _cp_settle_response_debt(self) -> None:
        if not self.debt.owed:
            return
        ws = self.provider_ws
        action, ctx, owed_since = self._cp_decide_tick(True)
        if action is TickActionEnum.BRIDGE_DEAD_AIR:
            if await self._cp_bridge_dead_air(ws):
                return
            action, ctx, owed_since = self._cp_decide_tick(False)
        if action in QUIET_ACTIONS:
            logger.warning(f"{self._cp_label} - provider quiet: {self._cp_debt_state(ctx, owed_since)}")
        match action:
            case TickActionEnum.ESCALATE_ROUTING:
                self._cancel_pending_control()
                self._cp_retire_response()
                await self._cp_supersede_playback()
                self.turn.suppress_audio()
                self.turn.routing_pending = False
                self.debt.settle()
                await self._cp_escalate_unresponsive_session()
            case TickActionEnum.RESCUE_GREETING:
                self._cp_compensate(CompensationEnum.GREETING_VAD_RESCUE, "greeting_owed_provider_quiet")
                await self._cp_arm_greeting_vad()
                self.state.waiting_for_initial_greeting = False
            case TickActionEnum.FILLER:
                self._cp_compensate(CompensationEnum.RESPONSE_OWED, "tool_in_flight")
                await self._cp_play_reengagement(
                    self._cp_next_filler_line(),
                    HeardSourceEnum.FILLER,
                    ResponsePurposeEnum.CONTROL,
                )
            case TickActionEnum.REMEDY:
                if await self._cp_deliver_speculation(ws, self._cp_kb_prefetch_query, "provider_quiet"):
                    return
                self._cp_compensate(CompensationEnum.RESPONSE_OWED, "first_remedy")
                await self._cp_redrive_answer(
                    ws,
                    dead_turn_recovery_command(self.realtime.native_turns),
                    self._cp_pending_caller_text(),
                )
            case TickActionEnum.ESCALATE:
                await self._cp_escalate_unresponsive_session()

    async def _cp_bridge_dead_air(self, ws: Any) -> bool:
        key = self._cp_kb_speculation_key
        if key is None or not self._cp_kb_speculation_ready(ws, key[3]):
            return False
        return await self._cp_deliver_speculation(ws, key[3], "dead_air")

    async def _cp_escalate_unresponsive_session(self) -> None:
        ws = self.provider_ws
        origin = (self._cp_tool_generation(), self._cp_caller_turns)

        def current() -> bool:
            return (
                ws is self.provider_ws
                and origin == (self._cp_tool_generation(), self._cp_caller_turns)
                and not self._reconnect_requested
                and not self._cp_call_over
                and not self._cp_ending
            )

        if self._cp_recovery_lock is None:
            self._cp_recovery_lock = asyncio.Lock()
        async with self._cp_recovery_lock:
            if not current():
                return
            if self.debt.can_reconnect:
                self._cp_compensate(CompensationEnum.RESPONSE_OWED_RECONNECT, "remedy_spent_still_owed")
                self._reconnect_requested = True
                with contextlib.suppress(Exception):
                    await ws.close()
                return
            logger.error(
                f"{self._cp_label} - session owes audio and will not answer "
                f"(reconnects={self.debt.reconnects}) → apologise and end"
            )
            self._cp_compensate(CompensationEnum.SESSION_ABANDONED, f"reconnects={self.debt.reconnects}")
            pcm = await self._cp_synthesize_reengagement(PROVIDER_STALLED_LINE)
            if not current():
                return
            if pcm is not None:
                await self._cp_play_prepared_reengagement(
                    PROVIDER_STALLED_LINE,
                    pcm,
                    origin[1],
                    HeardSourceEnum.NOTICE,
                    ResponsePurposeEnum.CONTROL,
                )
            if not current():
                return
            await self._cp_apply_end()

    async def _cp_apply_control_tail(
        self,
        is_greeting: bool,
        produced: bool,
        kb_query: str | None,
        verdict: TurnVerdictEnum | None,
        response_text: str,
        origin: ResponseOrigin | None,
    ) -> None:
        if self.state.monitoring or (origin is not None and not self._cp_response_origin_is_current(origin)):
            return
        if produced:
            self.debt.note_produced()
        caller_turn = self._cp_caller_turns
        generation = self._cp_tool_generation()
        ws = self.provider_ws

        def current() -> bool:
            return (
                caller_turn == self._cp_caller_turns
                and generation == self._cp_tool_generation()
                and ws is self.provider_ws
                and not self._cp_caller_voice_active
                and not self._cp_call_over
                and (origin is None or self._cp_response_origin_is_current(origin))
            )

        decision = await self._resolve_pending_control(origin)
        if not current() or (verdict is None and decision is None):
            return
        if (
            self.realtime.native_turns
            and decision is not None
            and decision.action is ControlAction.STAY
            and not decision.actions
            and decision.intent is CallerIntentEnum.OTHER
            and not produced
            and not response_text
            and self._cp_composed_action_state()["callback_awaiting_caller"]
        ):
            self._cp_mark_turn_answered(caller_turn)
            return
        if decision is not None and (
            decision.intent is CallerIntentEnum.ASIDE
            or (self.realtime.native_turns and decision.intent is CallerIntentEnum.HOLD)
        ):
            if self.realtime.native_turns:
                if decision.intent is CallerIntentEnum.HOLD:
                    self._cp_grant_hold()
                    self._cp_mark_turn_answered(caller_turn)
                else:
                    await self._cp_hold_aside()
            return
        if decision is not None:
            await self._cp_release_verdict_now()
        control_acted = decision is not None and decision.acted
        acted_side = False
        notice = self._cp_callback_result_notice
        for action in decision.actions if decision is not None else []:
            if not current():
                return
            acted_side = await self._cp_dispatch_side_action(action, decision) or acted_side
            if not current():
                return
        if decision is not None and not acted_side and self._cp_callback_consented(decision):
            if not current():
                return
            acted_side = await self._cp_schedule_callback(CallbackConsentEnum.EXTRACTED)
        if not current():
            return
        if self.realtime.native_turns and notice is not None and notice is self._cp_callback_result_notice:
            acted_side = await self._cp_deliver_callback_result(notice) or acted_side
            if not current():
                return
        if decision is not None and not self.state.finalized and not self._cp_ending:
            if caller_turn != self._cp_caller_turns:
                return
            if SideActionEnum.OPT_OUT in decision.actions:
                await self._cp_apply_end()
            else:
                control_acted = await self._apply_control_decision(decision)
        if not current():
            return
        if (
            decision is not None
            and decision.failed
            and self.assistant_config.teammates
            and (verdict is None or not produced or HANDOFF_RECHECK_PATTERN.search(response_text))
        ):
            control_acted = await self._cp_keep_current_assistant()
        else:
            control_acted = await self._cp_recheck_announced_handoff(control_acted, response_text)
        if not current():
            return
        if decision is not None and not control_acted and caller_turn == self._cp_caller_turns:
            self.turn.routing_pending = False
            await self._cp_release_patience_now()
            if not current():
                return
            if acted_side and decision.intent is not CallerIntentEnum.QUESTION:
                self._cp_mark_turn_answered(caller_turn)
                if self.realtime.native_turns and decision.action is ControlAction.STAY:
                    control_acted = await self._apply_end_decision(decision)
                    if not current():
                        return
        if self.turn.routing_pending:
            return
        if self.turn.releasing_audio is not None and self._cp_playback_lock is not None:
            async with self._cp_playback_lock:
                pass
            if not current():
                return
        if self.turn.release_failed:
            produced = False
            if verdict is TurnVerdictEnum.COMPLETE:
                verdict = TurnVerdictEnum.EMPTY
        asked = await self._cp_ask_owed_callback_confirmation(caller_turn, verdict is not None)
        if not current() or verdict is None or (asked and self.debt.answered_turn == caller_turn):
            return
        if asked and verdict is TurnVerdictEnum.TRUNCATED:
            produced, verdict = False, TurnVerdictEnum.EMPTY
        if (
            self.realtime.native_turns
            and decision is not None
            and decision.intent is CallerIntentEnum.QUESTION
            and (acted_side or asked)
            and not control_acted
            and not produced
            and not self.turn.response_in_flight
            and self.debt.answered_turn != caller_turn
        ):
            self._cp_owe_the_caller()
            await self._cp_send_provider(ws, control_reply_command())
            return
        await self._maybe_recover_dead_turn(
            is_greeting,
            produced,
            control_acted,
            kb_query,
            verdict,
            response_text,
            side_acted=acted_side,
        )

    async def _cp_recheck_announced_handoff(self, control_acted: bool, response_text: str) -> bool:
        if self.realtime.native_turns:
            return control_acted
        if control_acted or self._routed_this_utterance or not self.assistant_config.teammates:
            return control_acted
        if self.state.finalized or self._cp_ending or self.state.monitoring:
            return control_acted
        spoken = response_text.strip()
        if not spoken or not HANDOFF_RECHECK_PATTERN.search(spoken):
            return control_acted
        context = (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)
        messages = list(self.state.messages)
        if not messages or messages[-1].content != spoken:
            messages.append(MessageInput(speaker=SpeakerEnum.ASSISTANT, content=spoken))
        recheck = await self._start_control(messages, announced_handoff=True)
        if (
            context != (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)
            or self._cp_caller_voice_active
            or self._cp_call_over
        ):
            return control_acted
        self._cp_compensate(CompensationEnum.ROUTE_ANNOUNCE_RECHECK, f"action={recheck.action}")
        if recheck.intent is CallerIntentEnum.ASIDE:
            return True
        if not recheck.acted:
            self._cp_compensate(CompensationEnum.ROUTE_ANNOUNCED_NOT_EXECUTED, f"spoken={spoken[:60]!r}")
            return await self._cp_keep_current_assistant()
        if not self.state.finalized and not self._cp_ending:
            await self._apply_control_decision(recheck)
            return True
        return control_acted

    async def _cp_keep_current_assistant(self) -> bool:
        caller_turn = self._cp_caller_turns
        if self._cp_call_over or self._cp_caller_voice_active:
            return False
        if self._cp_route_repaired_turn == caller_turn:
            return True
        self._cp_route_repaired_turn = caller_turn
        self.debt.continuation_expected = False
        self._cp_retire_response()
        await self._cp_supersede_playback()
        self.turn.suppress_audio()
        self.turn.routing_pending = False
        if caller_turn != self._cp_caller_turns or self._cp_caller_voice_active or self._cp_call_over:
            return False
        played = await self._cp_play_reengagement(
            ROUTE_UNAVAILABLE_LINE,
            HeardSourceEnum.NOTICE,
            ResponsePurposeEnum.CONTROL,
        )
        if caller_turn != self._cp_caller_turns or self._cp_caller_voice_active or self._cp_call_over:
            return True
        if played:
            self._cp_mark_turn_answered(caller_turn)
            self.debt.continuation_expected = False
            if self.provider_ws is not None:
                await self._cp_inject_context(self.provider_ws, f"{CONTEXT_PREFIX} {ROUTE_UNAVAILABLE_LINE}")
            return True
        self.debt.answered_turn = -1
        self._cp_owe_the_caller()
        if self.provider_ws is not None:
            self.debt.continuation_expected = True
            await self._cp_send_provider(self.provider_ws, route_recovery_command())
        return True

    async def _cp_drain_side_actions(self) -> None:
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        decision = await self._resolve_pending_control(origin)
        for action in decision.actions if decision is not None else []:
            if not self.state.finalized:
                await self._cp_dispatch_side_action(action, decision)

    async def _cp_dispatch_side_action(self, action: SideActionEnum, decision: ControlOutcome) -> bool:
        if action is SideActionEnum.SCHEDULE_CALLBACK:
            consent = CallbackConsentEnum.EXTRACTED if self.realtime.native_turns else CallbackConsentEnum.CLASSIFIED
            return await self._cp_schedule_callback(consent)
        if action is SideActionEnum.CANCEL_CALLBACK:
            return await self._cp_cancel_callback()
        if action is SideActionEnum.OPT_OUT:
            return await self._cp_opt_out()
        return False

    async def _cp_cancel_callback(self) -> bool:
        await self._cp_await_callback_booking()
        booked = self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK)
        request = self._cp_callback_request_sequence
        if booked is None and request is None:
            logger.info(f"{self._cp_label} - cancel_callback with nothing booked; not confirming an imaginary cancel")
            return False
        origin = (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)

        def current() -> bool:
            return self._cp_side_action_current(origin[0], origin[1:])

        if not current():
            return False
        extracted = await self._cp_extract_callback_time(tuple(self.state.messages))
        if (
            not current()
            or booked != self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK)
            or request != self._cp_callback_request_sequence
        ):
            return False
        if extracted is None:
            if booked is None:
                return False
            return await self._cp_play_reengagement(
                CALLBACK_CANCEL_FAILED_LINE,
                HeardSourceEnum.NOTICE,
                ResponsePurposeEnum.CONTROL,
            )
        if extracted.request_state is not CallbackRequestEnum.WITHDRAWN:
            return False
        if booked is None:
            self._cp_forget_callback_request()
            return await self._cp_callback_notice(CALLBACK_WITHDRAWN_LINE, CALLBACK_WITHDRAWN_WHISPER)
        outcome = await self._cp_drop_booked_callback(booked, origin[2])
        if outcome is CallbackCancelEnum.SKIPPED or not current():
            return False
        if outcome is CallbackCancelEnum.FAILED:
            return await self._cp_play_reengagement(
                CALLBACK_CANCEL_FAILED_LINE,
                HeardSourceEnum.NOTICE,
                ResponsePurposeEnum.CONTROL,
            )
        logger.info(f"{self._cp_label} - caller cancelled the callback → row dropped")
        spoken = await self._cp_play_reengagement(
            self._cp_spoken_line(SpokenLineEnum.CALLBACK_CANCELLED),
            HeardSourceEnum.NOTICE,
            ResponsePurposeEnum.CONTROL,
        )
        if current() and self.provider_ws is not None:
            await self._cp_whisper(self.provider_ws, CALLBACK_CANCELLED_WHISPER)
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
        logger.info(f"{self._cp_label} - caller opted out of further calls → confirm")
        spoken = SpokenLineEnum.OPT_OUT_CONFIRM if number else SpokenLineEnum.OPT_OUT_ACKNOWLEDGED
        await self._cp_play_reengagement(
            self._cp_spoken_line(spoken),
            HeardSourceEnum.NOTICE,
            ResponsePurposeEnum.CONTROL,
        )
        return True

    async def _apply_control_decision(self, decision: ControlOutcome) -> bool:
        if decision.action == ControlAction.ROUTE and decision.target is not None:
            await self._apply_route(decision.target, decision.reason, decision.confidence)
        elif decision.action == ControlAction.END:
            return await self._apply_end_decision(decision)
        elif decision.action == ControlAction.ESCALATE:
            await self._apply_escalate_decision()
        return decision.acted

    async def _cp_line_survived(self, text: str) -> bool:
        turns_before = self._cp_caller_turns
        lapsed_before = self._cp_orphan_until
        played = await self._cp_play_reengagement(text, HeardSourceEnum.NOTICE, ResponsePurposeEnum.CONTROL)
        return await self._cp_floor_stayed_ours(turns_before, lapsed_before, played, TIMEOUTS.ACTION_GRACE)

    async def _cp_prepared_line_survived(self, text: str, pcm: SynthesizedSpeech | None, turns_before: int) -> bool:
        lapsed_before = self._cp_orphan_until
        played = pcm is not None and await self._cp_play_prepared_reengagement(
            text,
            pcm,
            turns_before,
            HeardSourceEnum.NOTICE,
            ResponsePurposeEnum.CONTROL,
        )
        return await self._cp_floor_stayed_ours(turns_before, lapsed_before, played, TIMEOUTS.ACTION_GRACE)

    async def _cp_nothing_followed_our_goodbye(self, turns_before: int) -> bool:
        return await self._cp_floor_stayed_ours(turns_before, self._cp_orphan_until, True, TIMEOUTS.ACTION_GRACE)

    async def _cp_floor_stayed_ours(
        self,
        turns_before: int,
        lapsed_before: float,
        wait_for_resolution: bool,
        grace_seconds: float,
    ) -> bool:
        deadline = self.clock.now() + grace_seconds
        while True:
            if self._cp_caller_turns != turns_before:
                return False
            spoke_over_this_line = self._cp_owns_caller_turns and (
                self.caller_turn.provisional_pending or self._cp_orphan_until > lapsed_before
            )
            unresolved = self._cp_caller_voice_active or spoke_over_this_line
            if not wait_for_resolution:
                return not unresolved
            if self.clock.now() >= deadline and not unresolved:
                return True
            if self.clock.now() >= deadline + MANUAL_PROVISIONAL_WAIT_MS / 1000:
                return not unresolved
            await self.clock.wait(TIMEOUTS.SILENCE_CHECK_INTERVAL)

    async def _apply_end_decision(self, decision: ControlOutcome) -> bool:
        if self.state.finalized or self._cp_ending:
            return True
        if self._cp_caller_voice_active:
            logger.info(f"{self._cp_label} - deferred END (caller mid-utterance)")
            return True
        if self._cp_callback_confirmation_owed_now():
            return False
        if await self._cp_restore_unbooked_callback():
            return True
        ws = self.provider_ws
        origin = (self._cp_tool_generation(), self._cp_caller_turns)
        goodbye = (
            None if ws is None or self.debt.answered_turn == origin[1] else self._cp_spoken_line(SpokenLineEnum.GOODBYE)
        )
        synthesis = asyncio.create_task(self._cp_synthesize_reengagement(goodbye)) if goodbye is not None else None

        def superseded() -> bool:
            return (
                self.provider_ws is not ws
                or origin != (self._cp_tool_generation(), self._cp_caller_turns)
                or self._cp_call_over
                or self._cp_ending
                or self.state.monitoring
                or self._cp_caller_voice_active
            )

        try:
            usage = RunUsage()
            try:
                finished = await caller_finished(list(self.state.messages), usage)
            finally:
                if usage.requests:
                    self._cp_record_chat_cost(CostCategoryEnum.CONTROL_PLANE, usage)
            if superseded():
                return True
            if not finished:
                if decision.action is ControlAction.END:
                    self._cp_compensate(CompensationEnum.END_UNCONFIRMED, f"turn={self._cp_caller_turns}")
                return False
            logger.info(f"{self._cp_label} - CONTROL END → goodbye + hangup")
            if self.provider_ws is not None:
                if synthesis is None:
                    survived = await self._cp_nothing_followed_our_goodbye(origin[1])
                else:
                    pcm = await synthesis
                    synthesis = None
                    survived = not superseded() and await self._cp_prepared_line_survived(goodbye, pcm, origin[1])
                if not survived:
                    self._cp_compensate(CompensationEnum.END_CANCELLED_BY_CALLER, f"turn={self._cp_caller_turns}")
                    logger.info(f"{self._cp_label} - END cancelled: the caller spoke after the goodbye")
                    return True
            await self._cp_apply_end()
            return True
        finally:
            if synthesis is not None:
                synthesis.cancel()
                await asyncio.gather(synthesis, return_exceptions=True)

    def _cp_callback_confirmation_owed_now(self) -> bool:
        ask = self._cp_callback_confirmation_ask
        return (
            ask is not None
            and ask.caller_turn == self._cp_caller_turns
            and self._cp_callback_request_sequence is not None
            and not self._side_action_committed(SideActionEnum.SCHEDULE_CALLBACK, ask.terms.committed_key)
            and not self._cp_callback_ineligible
        )

    async def _cp_restore_unbooked_callback(self) -> bool:
        if (
            self._cp_callback_request_sequence is None
            or self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is not None
            or self._cp_callback_ineligible
        ):
            return False
        origin = (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)

        def current() -> bool:
            return self._cp_side_action_current(origin[0], origin[1:])

        if not current():
            return True
        snapshot = tuple(self.state.messages)
        extracted = await self._cp_extract_callback_time(snapshot)
        if not current():
            return True
        if self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is not None:
            return False
        if extracted is None:
            return False
        if extracted.request_state in (CallbackRequestEnum.ABSENT, CallbackRequestEnum.WITHDRAWN):
            self._cp_forget_callback_request()
            return False
        if extracted.request_state is CallbackRequestEnum.CONFIRMED:
            if await self._cp_book_confirmed_callback(extracted, origin, snapshot):
                self._cp_compensate(CompensationEnum.CALLBACK_BOOKED_AT_END, f"turn={origin[2]}")
                return False
            if not current():
                return True
        terms = self._cp_callback_terms(extracted)
        if not isinstance(terms, CallbackGapEnum):
            self._cp_note_callback_confirmation_owed(terms, extracted)
            return await self._cp_ask_owed_callback_confirmation(self._cp_caller_turns, True)
        values = {}
        callback_dt = parse_local_future_iso(extracted.datetime_iso, CONFIG.TIMEZONE)
        if callback_dt is not None:
            values["datetime"] = callback_dt.astimezone(ZoneInfo(CONFIG.TIMEZONE)).strftime("%d.%m в %H:%M")
        elif extracted.asap:
            values["datetime"] = CALLBACK_SOON_WORDING
        if extracted.destination is CallbackDestinationEnum.ALTERNATE:
            number = self._cp_dictated_callback_number(extracted.phone)
            if number is not None:
                values["phone"] = dictated_form(extracted.phone, number)
        await self._cp_ask_for_callback_terms(values)
        if not current():
            return True
        self.debt.continuation_expected = True
        self._cp_owe_the_remedy()
        await self._cp_redrive_answer(self.provider_ws, control_reply_command(), None)
        return True

    async def _apply_escalate_decision(self) -> None:
        if self.state.finalized or self._cp_ending:
            return
        if self._cp_caller_voice_active:
            logger.info(f"{self._cp_label} - deferred ESCALATE (caller mid-utterance)")
            return
        if not self._cp_can_escalate:
            logger.warning(f"{self._cp_label} - ESCALATE requested but this leg cannot transfer; staying")
            await self._cp_play_reengagement(
                ESCALATE_UNAVAILABLE_LINE,
                HeardSourceEnum.NOTICE,
                ResponsePurposeEnum.CONTROL,
            )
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
        caller_turn = self._cp_caller_turns
        ws = self.provider_ws
        origin = (self._cp_tool_generation(), caller_turn)

        def current() -> bool:
            return (
                ws is self.provider_ws
                and origin == (self._cp_tool_generation(), self._cp_caller_turns)
                and not self._cp_caller_voice_active
                and not self._cp_call_over
                and not self._cp_ending
                and not self._reconnect_requested
            )

        if self._cp_caller_voice_active or self._cp_call_over:
            logger.info(f"{self._cp_label} - skipped route to {teammate.name} (caller mid-utterance)")
            return
        if self.transfer_count >= LIMITS.MAX_TRANSFERS_PER_CALL:
            logger.warning(f"{self._cp_label} - ROUTE refused: transfer cap ({LIMITS.MAX_TRANSFERS_PER_CALL}) reached")
            await self._cp_keep_current_assistant()
            return
        query = self._cp_pending_caller_text()
        target_store = None
        try:
            async with db_context() as db:
                target_config = await CallService(db).load_assistant_config(
                    teammate.assistant_id,
                    self.assistant_config.workspace_id,
                )
                if target_config is not None and target_config.team_id == self.assistant_config.team_id and query:
                    target_store = await KnowledgeService(db).get_assistant_vector_store_id(teammate.assistant_id)
        except Exception:
            logger.exception(f"{self._cp_label} - handoff target lookup failed")
            if current():
                await self._cp_keep_current_assistant()
            return
        if not current():
            return
        if target_config is None or target_config.team_id != self.assistant_config.team_id:
            logger.warning(f"{self._cp_label} - ROUTE refused: {teammate.name} is not on this team")
            await self._cp_keep_current_assistant()
            return
        answer_task = None
        search_task = None
        if target_store and query:
            if self.realtime.answers_off_band:
                context = KbAnswerContext(target_config, target_store, self._build_conversation_transcript(), query)
                answer_task = asyncio.create_task(self._cp_prepare_route_answer(context))
            else:
                search_task = asyncio.create_task(self._cp_search_with_cost(target_store, query))
        try:
            self._cp_route_preparing_turn = caller_turn
            self._cp_route_preparation = answer_task
            try:
                async with asyncio.TaskGroup() as preparation:
                    preparation.create_task(self._cp_prewarm_tools(target_config))
                    floor = preparation.create_task(self._cp_prepare_route(target_config.name, caller_turn))
                survived = floor.result()
            except Exception:
                logger.exception(f"{self._cp_label} - handoff preparation failed")
                survived = False
            finally:
                self._cp_route_preparing_turn = None
                self._cp_route_preparation = None
            if not current():
                return
            if not survived:
                await self._cp_keep_current_assistant()
                return
            self._cp_on_caller_turn()
            adopted_turn = self._cp_caller_turns
            self.clock.release_audible()
            self.transfer_count += 1
            self._cp_drop_kb_prefetch()
            async with self._cp_sending():
                await self._cp_withdraw_directives(self.provider_ws)
            try:
                await self._cp_swap(target_config, reason, confidence)
                self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.SWAP_DONE)
            except Exception:
                logger.exception(
                    f"{self._cp_label} - handoff session update failed; recovering the active configuration"
                )
                self._pending_post_swap_reply = False
                self._cp_settled_tool_generation = self._cp_tool_generation()
                await self._cp_escalate_unresponsive_session()
                return
            if (
                (answer_task is not None or search_task is not None)
                and ws is self.provider_ws
                and adopted_turn == self._cp_caller_turns
                and target_config.assistant_id == self.assistant_config.assistant_id
                and target_store == self._cp_vector_store_id
                and not self._cp_caller_voice_active
                and not self._cp_call_over
            ):
                if answer_task is not None and settled_result(answer_task) is not None:
                    self._cp_drop_kb_speculation()
                    self._cp_kb_speculation = answer_task
                    self._cp_kb_speculation_key = (ws, self._cp_tool_generation(), adopted_turn, query)
                    self._cp_kb_first_part = None
                    answer_task = None
                if search_task is not None:
                    self._cp_kb_prefetch = search_task
                    self._cp_kb_prefetch_query = query
                    self._cp_kb_prefetch_turn = adopted_turn
                    search_task = None
            self._routed_this_utterance = True
            logger.info(f"{self._cp_label} - *** CONTROL ROUTE -> {target_config.name} ***")
            self._pending_post_swap_reply = self.provider_ws is not None and not self._cp_caller_voice_active
            if not self._pending_post_swap_reply:
                logger.info(f"{self._cp_label} - skipped post-swap response.create (caller speaking)")
            if self._post_swap_fallback_task is not None and not self._post_swap_fallback_task.done():
                self._post_swap_fallback_task.cancel()
            self._post_swap_fallback_task = asyncio.create_task(self._post_swap_reply_fallback())
        finally:
            for task in (answer_task, search_task):
                if task is not None:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def _cp_prepare_route_answer(self, context: KbAnswerContext) -> PreparedAnswer | None:
        if not self.realtime.answers_off_band:
            return None
        try:
            async with asyncio.timeout(KB_SEARCH_DEADLINE):
                snippets = await self._cp_search_with_cost(context.store_id, context.query)
            if not snippets:
                return None
            generated = await self._cp_generate_off_band_answer(context, snippets)
            if generated is None:
                return None
            prepared = await self._cp_synthesize_answer(generated, context.config)
            self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.DESTINATION_PREPARED)
            return prepared
        except Exception:
            logger.exception(f"{self._cp_label} - target KB preparation failed")
            return None

    async def _cp_prepare_route(self, name: str, caller_turn: int) -> bool:
        if caller_turn != self._cp_caller_turns or self._cp_caller_voice_active or self._cp_call_over:
            return False
        lapsed = self._cp_orphan_until
        self._cp_retire_response()
        await self._cp_supersede_playback()
        self.turn.suppress_audio()
        self.turn.routing_pending = False
        if caller_turn != self._cp_caller_turns or self._cp_caller_voice_active or self._cp_call_over:
            return False
        if self.realtime.native_turns:
            return await self._cp_floor_stayed_ours(caller_turn, lapsed, True, 0.0)
        self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.ANNOUNCEMENT_STARTED)
        played = await self._cp_play_reengagement(
            ROUTE_ANNOUNCEMENT_LINE.format(name=name),
            HeardSourceEnum.ROUTE_ANNOUNCEMENT,
            ResponsePurposeEnum.CONTROL,
        )
        self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.ANNOUNCEMENT_DONE)
        grace = 0.0 if self._cp_route_answer_ready() else TIMEOUTS.ACTION_GRACE
        return played and await self._cp_floor_stayed_ours(caller_turn, lapsed, played, grace)

    def _cp_route_answer_ready(self) -> bool:
        return settled_result(self._cp_route_preparation) is not None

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
        self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.DESTINATION_REQUESTED)
        query = self._cp_pending_caller_text()
        ws = self.provider_ws
        origin = (self._cp_tool_generation(), self._cp_caller_turns)
        prepared = self._cp_kb_speculation
        if (
            query
            and self._cp_kb_speculation_key == (ws, *origin, query)
            and prepared is not None
            and prepared.done()
            and not prepared.cancelled()
        ):
            self._cp_track_caller_side_task(asyncio.create_task(self._cp_deliver_handoff_answer(ws, origin, query)))
            return
        if query and self._cp_vector_store_id:
            self._cp_launch_kb_prefetch(query)
            self._cp_launch_kb_speculation(query)
        await self._cp_send_provider(self.provider_ws, {"type": "response.create"})

    async def _cp_deliver_handoff_answer(self, ws: Any, origin: tuple[int, int], query: str) -> None:
        if not self._cp_kb_origin_is_current(ws, origin):
            return
        if await self._cp_deliver_speculation(ws, query, "handoff"):
            return
        if self._cp_kb_origin_is_current(ws, origin):
            await self._cp_send_provider(ws, {"type": "response.create"})
