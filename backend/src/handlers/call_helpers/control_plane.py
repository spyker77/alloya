import asyncio
import contextlib
import copy
import logging
import re
from abc import ABC, abstractmethod
from collections import Counter, deque
from collections.abc import Callable, Coroutine, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Literal, assert_never
from uuid import uuid4
from zoneinfo import ZoneInfo

import orjson
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RequestUsage, RunUsage

from src.ai.agents.callback_extract_agent import (
    CallbackDeps,
    ExtractedCallback,
    callback_extract_agent,
    callback_output_valid,
    callback_prompt,
)
from src.ai.control import ControlOutcome, check_call_ending, decide_route
from src.ai.conversation_turn import contains_speech_protocol
from src.ai.grounding import digits_the_caller_said
from src.ai.models import (
    CALLBACK_MODEL,
    ENDING_MODEL,
    KNOWLEDGE_SEARCH_MODEL,
    MODEL_REGISTRY,
    STREAMING_STT_MODEL,
    SYNTHESIS_MODEL,
    TEAM_MODEL,
    Unit,
    stt_billed_seconds,
    synthesis_requests,
)
from src.ai.prompt_assembler import (
    RU_MONTHS,
    RU_WEEKDAYS_ACC,
    build_session_instructions,
)
from src.ai.tool_call_parsing import contains_spoken_json_object, contains_tool_result_tag, has_speakable_content
from src.config import CONFIG
from src.enums.assistant import EndpointReasonEnum
from src.enums.billing import CostCategoryEnum
from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.telephony import (
    CallbackDestinationEnum,
    CallbackRequestEnum,
    CallDirectionEnum,
    CallerIntentEnum,
    ControlAction,
    MessageKindEnum,
    SideActionEnum,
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
    RequestReply,
    ResetCallerVoiceSource,
    ScoreEndpoint,
    StopSelfSpeech,
    YieldOwnSpeech,
)
from src.handlers.call_helpers.caller_vad import VadEvent
from src.handlers.call_helpers.cascade import CascadeSession, KnowledgePrefetch
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.compensation import CompensationEnum, record_compensation
from src.handlers.call_helpers.constants import (
    CONTROL_OUTAGE_THRESHOLD,
    LIMITS,
    MANUAL_PROVISIONAL_WAIT_MS,
    MAX_LENGTH_WARNING_LEAD,
    ORPHAN_TRANSCRIPT_WINDOW_MS,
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
    CALLBACK_CANCEL_FAILED_LINE,
    CALLBACK_CONFIRM_DICTATED_PREFIX,
    CALLBACK_CONFIRM_PREFIX,
    CALLBACK_INELIGIBLE_LINE,
    CALLBACK_MOVE_RETRY_LINE,
    CALLBACK_MOVE_UNVERIFIED_LINE,
    CALLBACK_MOVED_DICTATED_PREFIX,
    CALLBACK_MOVED_PREFIX,
    CALLBACK_RETRY_LINE,
    CALLBACK_SOON_WORDING,
    CALLBACK_TIME_LINE,
    CALLBACK_UNAVAILABLE_LINE,
    CALLBACK_UNVERIFIED_LINE,
    CALLBACK_WITHDRAWN_LINE,
    CALLER_REPEAT_LINE,
    ESCALATE_LINE,
    ESCALATE_UNAVAILABLE_LINE,
    HOLD_REASSURE_LINE,
    IDLE_REENGAGE_LINE,
    PROVIDER_STALLED_ACCEPTED_LINE,
    PROVIDER_STALLED_CONFIRMED_LINE,
    PROVIDER_STALLED_LINE,
    PROVIDER_STALLED_UNKNOWN_LINE,
    RECONNECT_BRIDGE_LINE,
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
    StandingWhisper,
    context_item,
    provider_event,
    send_tool_response,
    trigger_response,
)
from src.handlers.call_helpers.readback import (
    CALLBACK_NOT_BOOKED_PREFIX,
    CALLBACK_NOT_MOVED_PREFIX,
    READBACK_WINDOW_TURNS,
    CallbackTerms,
    ReadbackEvidence,
    ReadbackSpeech,
    callback_confirmation_line,
    readback_whisper,
    reads_back_callback_exactly,
    spoken_tokens,
)
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.response_debt import (
    QUIET_ACTIONS,
    CompletionActionEnum,
    CompletionContext,
    ResponseDebt,
    TickActionEnum,
    TickContext,
    quiet_since,
)
from src.handlers.call_helpers.response_lifecycle import (
    CompletionStatusEnum,
    ReplyRequestOrigin,
    ResponseCompletion,
)
from src.handlers.call_helpers.response_output import (
    ResponseOrigin,
    ResponsePurposeEnum,
    TurnVerdictEnum,
    control_reply_command,
    dead_turn_recovery_command,
    endpoint_uncertain_command,
    extract_file_citations,
    process_response_output,
    route_recovery_command,
    visible_response_text,
)
from src.handlers.call_helpers.speech_playback import (
    MAX_CONCURRENT_RECOVERIES,
    MAX_RECOVERY_AUDIO_SECONDS,
    MIN_RECOVERY_AUDIO_SECONDS,
    SpeechPlayback,
)
from src.handlers.call_helpers.state import ConversationState, HeardSourceEnum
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
    SPOKEN_LINES,
    TTS_ANSWER_TIMEOUT_SECONDS,
    TTS_INJECTED_TIMEOUT_SECONDS,
    BufferedSynthesisUsage,
    SpokenLineKey,
    SynthesizedSpeech,
    synthesize_timed_line,
)
from src.infrastructure.transcription import (
    ClipTranscriptionUsage,
    transcribe_clip,
    transcript_outruns_forwarded_speech,
)
from src.integrations.base import IntegrationOutcome
from src.schemas.call import AssistantConfig, TeammateRef, covered_zone
from src.services.billing import can_workspace_make_calls
from src.services.call import CallService
from src.services.cost_tracking import CostService
from src.services.do_not_call import OPT_OUT_REASON_CALLER_REQUEST, record_opt_out
from src.services.knowledge import KnowledgeService
from src.services.knowledge_backends import get_knowledge_backend
from src.utils.phone import dictated_form, extracted_callback_number
from src.utils.time_utils import current_business_time, parse_local_future_iso, utcnow

logger = logging.getLogger(__name__)

CALLBACK_SOON_LEAD_MINUTES = 15
CALLBACK_ASAP_LEAD_MINUTES = 5
CALLBACK_CANCELLED_WHISPER = (
    "перезвон отменён по просьбе собеседника — забудь про ранее назначенное время и больше не подтверждай его."
)
CALLBACK_WITHDRAWN_WHISPER = (
    "собеседник отозвал просьбу о перезвоне. Сейчас перезвон не назначен. Больше не уточняй и не подтверждай его."
)
CALLBACK_DONE_WHISPER = (
    "обратный звонок уже оформлен ({when}). НЕ спрашивай время и номер повторно и не обещай оформить ещё раз."
)
CALLBACK_ASAP_KEY = "asap"
CALLBACK_FAILED_WHISPER = (
    "обратный звонок НЕ оформлен. Не обещай перезвонить и не говори, что звонок назначен — этого не произошло."
)
CALLBACK_MOVE_TIME_WHISPER = f"{CALLBACK_NOT_MOVED_PREFIX} Прежний перезвон в силе."
CALLBACK_UNVERIFIED_WHISPER = (
    "обратный звонок пока НЕ оформлен. Не говори собеседнику, что звонок назначен или оформлен: об этом скажет система."
)
CALLBACK_INELIGIBLE_WHISPER = (
    "перезвон сейчас недоступен, и оформить его нельзя. Не спрашивай дату, время или номер и не обещай перезвонить."
)
CALLBACK_TOLD_SUFFIX = (
    " Собеседнику это уже сказано вслух. Не повторяй это сообщение без его просьбы."
    " Если в его реплике был ещё вопрос, ответь на него."
)
CALLBACK_NOT_TOLD_SUFFIX = (
    " Реплика платформы ещё не прозвучала: «{line}». Произнеси её без повторного действия."
    " Если в его реплике был ещё вопрос, ответь на него."
)
CALLBACK_READBACK_RECOVERY_SUFFIX = (
    " Вопрос платформы ещё не прозвучал: «{line}». Произнеси только этот вопрос без изменений. "
    "Не добавляй ответ на другой вопрос и не повторяй действие; ответ продолжится после этого подтверждения."
)
CALLBACK_PENDING_SUFFIX = (
    " Подтверждение ещё не прозвучало; его повторит платформа. Не озвучивай его и не повторяй действие."
    " Если в реплике собеседника был самостоятельный вопрос, подготовь только ответ на него."
)


def callback_transcript(messages: Sequence[MessageInput]) -> tuple[MessageInput, ...]:
    return tuple(
        message
        for message in messages
        if message.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT) and message.kind is MessageKindEnum.SPEECH
    )


def callback_time_phrase(when: datetime, now: datetime, relative: bool) -> str:
    days_ahead = (when.date() - now.date()).days
    if not relative:
        day = f"{when.day} {RU_MONTHS[when.month - 1]}"
        if when.year != now.year:
            day += f" {when.year} года"
    elif days_ahead == 0:
        day = "сегодня"
    elif days_ahead == 1:
        day = "завтра"
    elif days_ahead < 7:
        day = f"в {RU_WEEKDAYS_ACC[when.weekday()]}, {when.day} {RU_MONTHS[when.month - 1]},"
    else:
        day = f"{when.day} {RU_MONTHS[when.month - 1]}"
    return f"{day} в {when.hour}:{when:%M}"


def callback_readback_time(terms: CallbackTerms) -> str:
    if terms.asap:
        return CALLBACK_SOON_WORDING
    local_dt = terms.callback_dt.astimezone(ZoneInfo(CONFIG.TIMEZONE))
    return callback_time_phrase(local_dt, utcnow().astimezone(local_dt.tzinfo), False)


def callback_scheduled_line(when: datetime, now: datetime, dictated_number: bool, rescheduling: bool) -> str:
    if rescheduling:
        prefix = CALLBACK_MOVED_DICTATED_PREFIX if dictated_number else CALLBACK_MOVED_PREFIX
    else:
        prefix = CALLBACK_CONFIRM_DICTATED_PREFIX if dictated_number else CALLBACK_CONFIRM_PREFIX
    if timedelta(0) <= when - now <= timedelta(minutes=CALLBACK_SOON_LEAD_MINUTES):
        return f"{prefix}{CALLBACK_SOON_WORDING}."
    return f"{prefix}{callback_time_phrase(when, now, True)}."


CALLBACK_EXTRACT_DEADLINE = 6.0
KB_SEARCH_DEADLINE = 4.0
KB_SEARCH_UNAVAILABLE = "Поиск в базе знаний не завершился. Наличие и содержание нужных сведений не проверены"
CLIP_RESUME_WINDOW_S = 8.0
CLIP_RESUME_LIMIT = 2
WORDS_WAIT_MS = 1000
CALLER_REPLAY_SECONDS = 30.0
TOOL_SELECTION_DEADLINE = 6.0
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


@dataclass
class CallbackAttempt:
    action: Literal[SideActionEnum.SCHEDULE_CALLBACK, SideActionEnum.CANCEL_CALLBACK]
    sequence: int | None
    awaiting_caller: bool


class CallbackGapEnum(StrEnum):
    NO_TIME = "no_time"
    NO_NUMBER = "no_number"


class CallbackBookingEnum(StrEnum):
    BOOKED = "booked"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass
class CallbackBooking:
    task: asyncio.Task[CallbackBookingEnum]
    response_authority: tuple[Any, int, int] | None


class CallbackDeliveryEnum(StrEnum):
    PENDING = "pending"
    PLAYING = "playing"
    FAILED = "failed"
    HEARD = "heard"


class CallbackCancelEnum(StrEnum):
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    FAILED = "failed"


class WordlessReasonEnum(StrEnum):
    EMPTY = "empty_transcript"
    JUNK = "junk_transcript"
    MISSING = "no_transcript"
    PHANTOM = "phantom_transcript"
    SELF_ECHO = "self_echo"


class ProvisionalReplyEnum(StrEnum):
    NONE = "none"
    DEFERRED = "deferred"
    REQUESTED = "requested"
    RETRACTED = "retracted"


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


@dataclass(frozen=True)
class DeferredCallbackNotice:
    origin: ReplyRequestOrigin
    line: str
    whisper: str
    answer_pending: bool


@dataclass
class CallbackResultNotice:
    terms: CallbackTerms
    caller_source: tuple[int, str] | None
    line: str
    whisper: str
    delivery: CallbackDeliveryEnum
    followup: DeferredCallbackNotice | None = None
    speech: tuple[SpokenLineKey, SynthesizedSpeech] | None = None

    @property
    def receipt(self) -> str:
        return self.terms.committed_key


@dataclass(frozen=True)
class CutClip:
    speech: SynthesizedSpeech
    text: str
    played_ms: int
    source: HeardSourceEnum
    origin: ResponseOrigin
    cut_at: float
    resumes: int


class ControlPlaneMixin(ABC):
    assistant_config: AssistantConfig
    provider_ws: Any
    state: ConversationState
    realtime: CascadeProvider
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
    _cp_last_filler_line: str | None = None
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
    _cp_send_lock: asyncio.Lock | None = None
    _caller_turn_lock: asyncio.Lock | None = None
    _cp_self_speech: str | None = None
    _cp_echo_reference: tuple[str, float] | None = None
    _cp_reply_text: str = ""
    _cp_route_repaired_turn: int = -1
    _cp_route_preparing_turn: int | None = None
    _cp_reply_reference: tuple[str, float] | None = None
    _cp_orphan_until: float = 0.0
    _cp_hold_until: float = 0.0
    _cp_hold_granted: bool = False
    _cp_caller_intent: CallerIntentEnum = CallerIntentEnum.UNKNOWN
    _cp_speech_in_flight: int = 0
    _cp_self_speech_aborted: bool = False
    _cp_cut_clip: CutClip | None = None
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
    _cp_inference_tasks: set[asyncio.Task] | None = None
    _words_task: asyncio.Task[Any] | None = None
    _cp_recent_sends: deque[tuple[str, float]] | None = None
    _cp_caller_turns: int = 0
    _cp_control_turn: int = -1
    _cp_warmed_lines_config: AssistantConfig | None = None
    _cp_callback_attempt: CallbackAttempt | None = None
    _cp_callback_ineligible: bool = False
    _cp_playback_lock: asyncio.Lock | None = None
    _cp_provider_task: asyncio.Task[None] | None = None
    _cp_playback_generation: int = 0
    _cp_injected_playback: SpeechPlayback | None = None
    _cp_cancelled_callback: str | None = None
    _cp_opted_out: str | None = None
    _cp_callback_request_sequence: int | None = None
    _cp_callback_lock: asyncio.Lock | None = None
    _cp_callback_booking: CallbackBooking | None = None
    _cp_callback_confirmation_ask: CallbackConfirmationAsk | None = None
    _cp_callback_ask_redriven: CallbackConfirmationAsk | None = None
    _cp_callback_readback: CallbackReadback | None = None
    _cp_callback_result_notice: CallbackResultNotice | None = None
    _cp_standing_whispers: list[StandingWhisper] | None = None
    _cp_introduction_generation: int | None = None
    _cp_confirmed_handoff_generation: int | None = None
    _cp_settled_tool_generation: int = 0
    _cp_resumed_after_cap: bool = False
    _cp_cap_cut_pending: bool = False
    _cp_cap_fragment: str = ""
    _cp_transcription: CallerTranscription | None = None
    _cp_uncertain_transcript_turn: int = -1
    _cp_control_failures: int = 0
    _reconnect_requested: bool = False
    _cp_recovery_lock: asyncio.Lock | None = None
    _cp_response_origins: dict[str | None, ResponseOrigin] | None = None
    _cp_answer_origin: ResponseOrigin | None = None
    _cp_active_response_id: str | None = None
    _cp_compensations: Counter | None = None
    _cp_kb_prefetch: KnowledgePrefetch | None = None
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
        return self._reflex_session_live and origin is not None and self._cp_response_origin_is_current(origin)

    def _cp_composed_input_pending(self) -> bool:
        return self.turn.awaiting_words

    def _cp_has_unheard_generation(self) -> bool:
        session = self.provider_ws
        if not isinstance(session, CascadeSession) or (reply := session.reply) is None:
            return False
        origin = (self._cp_response_origins or {}).get(reply.identity)
        return (
            session.current(reply)
            and reply.task is not None
            and not reply.task.done()
            and reply.completion_status is None
            and reply.control is None
            and not reply.output
            and origin is not None
            and origin.caller_source is not None
            and origin.purpose is ResponsePurposeEnum.ANSWER
            and not origin.audio_admitted
        )

    def _cp_hold_unheard_generation(self) -> bool:
        if not self._cp_has_unheard_generation():
            return False
        self.tape.note_speech(self.clock.now(), self._cp_caller_turns)
        self._cp_caller_transcript.speech_started()
        self.turn.awaiting_words = self.turn.caller_speaking = True
        self._cp_mark_activity()
        self._idle_reengaged = False
        return True

    async def _cp_admit_composed_reply(self, response_id: str, settled_at_request: bool) -> ReplyRequestOrigin | None:
        if (
            self._cp_composed_reply_is_current(response_id)
            and not self.turn.condemn_response
            and (settled_at_request or not self._cp_turn_settled())
        ):
            origin = self._cp_response_origins[response_id]
            sequence = last_caller_sequence(self.state.messages)
            origin.caller_source = (sequence, self.state.messages[sequence].content) if sequence is not None else None
            return ReplyRequestOrigin(origin.generation, origin.caller_turn)
        return None

    async def _cp_composed_route(self, response_id: str) -> ControlOutcome | None:
        if (
            not self.assistant_config.teammates
            or self._routed_this_utterance
            or self.state.waiting_for_initial_greeting
        ):
            return None
        session = self.provider_ws
        while session is self.provider_ws and self._cp_composed_reply_is_current(response_id):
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
            if session is not self.provider_ws or not self._cp_composed_reply_is_current(response_id):
                return None
            if outcome.failed:
                if outcome.deadline_expired and self._cp_confirmed_handoff_generation == self._cp_tool_generation():
                    return None
                return ControlOutcome(ControlAction.STAY, None, None, failed=True)
            if outcome.action is not ControlAction.ROUTE or outcome.intent in (
                CallerIntentEnum.HOLD,
                CallerIntentEnum.ASIDE,
            ):
                return None
            return ControlOutcome(ControlAction.ROUTE, outcome.target, None, intent=outcome.intent)
        return None

    def _cp_first_answer_unit(self, response_id: str, text: str) -> str:
        origin = (self._cp_response_origins or {}).get(response_id)
        if (
            origin is None
            or origin.generation != self._cp_introduction_generation
            or origin.purpose is not ResponsePurposeEnum.ANSWER
            or not self._cp_response_origin_is_current(origin)
        ):
            return text
        name = self.assistant_config.name
        cue = f"С вами {name}."
        cue_words = spoken_tokens(cue)
        for previous in self._cp_playback_origins():
            playback = previous.playback
            if previous.generation != origin.generation or not previous.introduces_speaker or playback is None:
                continue
            if playback.completed_prefixes and (
                playback.stopped_ms is None or playback.completed_prefixes[0][0] <= playback.stopped_ms
            ):
                return text
            if playback.words and spoken_tokens(playback.heard_text())[: len(cue_words)] == cue_words:
                return text
        spoken = f"{cue} {text}"
        if not spoken_tokens(name) or contains_speech_protocol(spoken, origin.tools.names):
            return text
        origin.introduces_speaker = True
        return spoken

    def _cp_composed_context(self, generation: int, anchored: Sequence[AnchoredItems]) -> list[dict]:
        return self._cp_conversation_context().project(
            self.state.messages,
            [whisper for whisper in self._cp_standing_whispers or [] if whisper.caller_turn == self._cp_caller_turns],
            generation,
            anchored,
        )

    async def _cp_composed_evidence(self) -> tuple[str, str] | None:
        query = self._cp_caller_question()
        if not self._cp_vector_store_id or not query or self.state.waiting_for_initial_greeting:
            return None
        found = await self._cp_kb_snippets(query)
        return query, found or "Доступных сведений для ответа нет"

    def _cp_composed_action_state(self) -> dict:
        readback = self._cp_current_callback_readback()
        booked = self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK)
        if readback is not None and readback.terms.committed_key == booked:
            readback = None
        caller_sequence = last_caller_sequence(self.state.messages)
        notice = self._cp_callback_result_notice
        return {
            "completed": {action.value: value for action, value in self._completed_side_actions.items()},
            "callback_in_flight": self._cp_callback_booking_in_flight(),
            "callback_request_open": (
                {
                    "opened_at_turn": len(
                        callback_transcript(self.state.messages[: self._cp_callback_request_sequence + 1])
                    )
                    - 1
                }
                if self._cp_callback_request_sequence is not None
                and not self._cp_callback_ineligible
                and (booked is None or readback is not None or self._cp_callback_confirmation_ask is not None)
                else None
            ),
            "callback_read_back": (
                {
                    "turn": len(callback_transcript(self.state.messages[: readback.after_sequence + 1])) - 1,
                    "line": readback.line,
                    "terms": {
                        "destination": CallbackDestinationEnum.ALTERNATE
                        if readback.terms.target_number is not None
                        else CallbackDestinationEnum.CURRENT_LINE,
                        "phone": readback.terms.target_number.lstrip("+")
                        if readback.terms.target_number is not None
                        else None,
                        "datetime_iso": None
                        if readback.terms.asap
                        else readback.terms.callback_dt.astimezone(ZoneInfo(CONFIG.TIMEZONE)).isoformat(),
                        "asap": readback.terms.asap,
                    },
                }
                if readback is not None
                else None
            ),
            "callback_awaiting_caller": (
                readback is not None and not self._cp_caller_after_readback(readback, caller_sequence)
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
            "reachable_specialists": [
                {"name": member.name, "scope": member.covers} for member in self._cp_available_teammates()
            ],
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

    def _cp_record_chat_cost(self, category: CostCategoryEnum, model: str, usage: RunUsage) -> None:
        if usage.unmeasured_requests:
            self._cp_record_vendor_cost(category, model, {}, {}, False)
            if not (usage.input_tokens or usage.output_tokens):
                return
        task = asyncio.create_task(
            CostService.record_chat_completion(
                self.assistant_config.workspace_id,
                self._cp_cost_call_id,
                category,
                model,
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

    def _cp_mark_turn_answered(self, turn_index: int, response: ResponseOrigin | None) -> None:
        self.debt.mark_answered(turn_index, response)
        if turn_index == self._cp_last_accepted_turn:
            self._cp_last_accepted_answered = True
        if turn_index == self._cp_caller_turns:
            self.debt.settle()
            self._cp_caller_transcript.settle()
            if (
                self.state.waiting_for_initial_greeting
                and response is not None
                and response.completion_status is CompletionStatusEnum.COMPLETED
            ):
                self.state.waiting_for_initial_greeting = False
                self._cp_remember_whisper(self._cp_greeting_follow_up_whisper())

    def _cp_reopen_answer(self, caller_turn: int) -> None:
        self.debt.reopen(caller_turn, self.clock.now())
        if caller_turn == self._cp_last_accepted_turn:
            self._cp_last_accepted_answered = False

    def _cp_recover_interrupted_answer(self, origin: ResponseOrigin) -> None:
        if origin.caller_source is not None or origin.caller_turn == self._cp_last_accepted_turn:
            self._cp_reopen_answer(origin.caller_turn)
            self._cp_owed_before_onset = True
        elif self.state.waiting_for_initial_greeting:
            self.debt.forget_answer()
            self.debt.settle()
            self.debt.resume_wait(self.clock.now())

    def _cp_observe_commit(self, text: str) -> None:
        if contains_tool_result_tag(text) or contains_spoken_json_object(text):
            self._cp_compensate(CompensationEnum.INVARIANT_MACHINERY_COMMITTED, f"tail={text[-60:]!r}")

    @property
    def _cp_caller_speaking(self) -> bool:
        if self.turn.caller_speaking:
            return True
        return self.caller_turn.state in (CallerTurnState.SPEAKING, CallerTurnState.ENDPOINTING) and (
            not self.caller_turn.listening_through_own_speech
        )

    @property
    def _cp_caller_voice_active(self) -> bool:
        if self.turn.caller_speaking:
            return True
        return self.caller_turn.voice_active

    @abstractmethod
    def _cp_tool_generation(self) -> int: ...

    @abstractmethod
    async def _cp_prewarm_tools(self, target_config: AssistantConfig) -> None: ...

    @property
    @abstractmethod
    def _cp_tool_dispatcher(self) -> ToolDispatcher: ...

    @abstractmethod
    async def _cp_record_tool_message(self, message: MessageInput) -> None: ...

    def _cp_readback_delivered_at(self, sequence: int) -> float | None:
        if not 0 <= sequence < len(self.state.messages) or self.state.messages[sequence].interrupted:
            return None
        return next(
            (
                origin.playback.queued_until
                for origin in self._cp_playback_origins()
                if origin.history_sequence == sequence and origin.audio_admitted and origin.playback is not None
            ),
            None,
        )

    def _cp_tool_readback_evidence(self, source: tuple[int, str] | None) -> ReadbackEvidence:
        messages = self.state.messages
        sequence = source[0] if source is not None else None
        started_at = (
            self._cp_conversation_context().caller_started_at.get(sequence)
            if source is not None
            and 0 <= sequence < len(messages)
            and messages[sequence].speaker is SpeakerEnum.CALLER
            and messages[sequence].content == source[1]
            else None
        )
        rows = [
            (index, row)
            for index, row in enumerate(messages[:sequence] if sequence is not None else ())
            if row.speaker is SpeakerEnum.ASSISTANT and row.kind is MessageKindEnum.SPEECH
        ][-READBACK_WINDOW_TURNS:]
        speech = []
        for index, row in rows:
            speech.append(ReadbackSpeech(row.content, self._cp_readback_delivered_at(index)))
        return ReadbackEvidence(started_at, tuple(speech))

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
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        source = origin.caller_source if origin is not None else None

        def readback() -> ReadbackEvidence:
            return self._cp_tool_readback_evidence(source)

        await self._cp_record_tool_message(
            MessageBuilder.tool_call_message(tool_name, orjson.dumps(arguments).decode())
        )
        for execute in (dispatcher.execute_integration_tool, dispatcher.execute_mcp_tool):
            if not is_current():
                return None
            outcome = await execute(tool_name, arguments, generation, is_current, readback)
            if outcome is not None:
                await self._cp_record_tool_message(MessageBuilder.tool_result_message(tool_name, outcome.text))
                self._cp_conversation_context().remember_tool_result(self._cp_history_length(), outcome.text)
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

    async def _cp_on_session_updated(self) -> None:
        self._cp_prewarm_spoken_lines()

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
            RECONNECT_BRIDGE_LINE,
            self._cp_spoken_line(SpokenLineEnum.GOODBYE),
            PROVIDER_STALLED_LINE,
            ESCALATE_LINE,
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

    def _cp_mark_activity(self) -> None:
        self.clock.mark_activity()

    def _cp_elapsed_silence(self) -> float:
        return self.clock.elapsed_silence()

    def _cp_hold_through_playback(self) -> None:
        deadline = self.turn.playback_end_monotonic(self._cp_bytes_per_ms)
        deadline = max(deadline, self._cp_queued_audio_until())
        self.clock.hold_audible_until(deadline, 0.0)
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
        system_message: str,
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

    async def _cp_push_session(self, ws: Any, system_message: str) -> None:
        generation = self._cp_tool_generation()
        self._cp_conversation_context().participants[generation] = ConversationParticipant(
            self.assistant_config.assistant_id,
            self.assistant_config.name,
        )
        await self._cp_push_session_update(ws, self._cp_session_policy(system_message))
        if generation == self._cp_tool_generation():
            self._cp_settled_tool_generation = generation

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
        await asyncio.shield(self._cp_queue_audio_history(message, origin))

    async def _cp_amend_interrupted_history(self, origin: ResponseOrigin | None) -> None:
        if origin is None:
            return
        self._cp_recover_interrupted_history(origin, self.clock.now())

    def _cp_record_delivered_interruption(self, origin: ResponseOrigin | None, offset: int | None) -> None:
        if origin is None or not origin.audio_admitted:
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
        origin.audio_admitted = True
        if origin.playback is None:
            origin.playback = SpeechPlayback(rate, queued_until=self._cp_queued_audio_until())
        origin.item_id = item_id
        origin.playback.sent(pcm, self.clock.now())

    def _cp_record_heard_audio(self, source: HeardSourceEnum) -> None:
        turn = self.state.turn_latency.mark_first_audio(self.clock.now(), source)
        if turn is not None:
            record_turn(turn)

    def _cp_on_audio_unit_done(self, response: dict) -> None:
        origin = (self._cp_response_origins or {}).get(response.get("response_id"))
        if origin is None or not self._cp_response_origin_is_current(origin) or self.turn.release_failed:
            return
        playback = origin.playback
        if (
            playback is None
            or playback.stopped_ms is not None
            or origin.item_id != response["item_id"]
            or self.turn.is_audio_dropped(origin.item_id)
            or playback.sent_bytes * response["sample_rate"] != response["audio_bytes"] * playback.sample_rate
        ):
            return
        divisor = playback.sample_rate * PCM16_BYTES_PER_SAMPLE
        end_ms = (playback.sent_bytes * 1000 + divisor - 1) // divisor
        if not playback.completed_prefixes or end_ms > playback.completed_prefixes[-1][0]:
            playback.completed_prefixes.append((end_ms, response["text"]))

    def _cp_on_playback_position(self, item_id: str | None, played_ms: int, stopped: bool) -> None:
        if type(played_ms) is not int or played_ms < 0 or not isinstance(item_id, str):
            return
        self.tape.note_played(self.clock.now(), self._cp_caller_turns, item_id, played_ms, stopped)
        self.turn.on_playback_position(item_id, played_ms)
        if not item_id:
            return
        for origin in self._cp_playback_origins():
            playback = origin.playback
            if origin.item_id != item_id or playback is None:
                continue
            played_ms += playback.position_offset_ms
            if played_ms > playback.sent_bytes * 1000 // (playback.sample_rate * PCM16_BYTES_PER_SAMPLE):
                continue
            first_stop = stopped and playback.confirmed_stop_ms is None
            if stopped:
                if playback.confirmed_stop_ms is not None:
                    played_ms = min(played_ms, playback.confirmed_stop_ms)
                playback.confirmed_stop_ms = played_ms
            elif (
                playback.confirmed_stop_ms is not None
                or not origin.recovery_started
                or playback.stopped_ms is None
                or played_ms >= playback.stopped_ms
            ):
                continue
            playback.stopped_ms = played_ms
            if stopped and played_ms < playback.sent_bytes * 1000 // (playback.sample_rate * PCM16_BYTES_PER_SAMPLE):
                if self._cp_injected_playback is playback:
                    self._cp_stop_self_speech()
                if self._cp_cut_clip is not None and self._cp_cut_clip.origin is origin:
                    self._cp_cut_clip = replace(self._cp_cut_clip, played_ms=played_ms)
                if origin.purpose is ResponsePurposeEnum.ANSWER and self._cp_response_origin_is_current(origin):
                    if item_id == self.turn.last_assistant_item:
                        self.turn.discard_active()
                    if origin.caller_turn or self.state.waiting_for_initial_greeting:
                        if self.debt.answered_by is origin:
                            self._cp_reopen_answer(origin.caller_turn)
                        elif first_stop and not self._cp_turn_settled():
                            self.debt.settle()
                            self.debt.resume_wait(self.clock.now())
                self._cp_recover_interrupted_history(origin, None)
            if origin.recovery_started and origin.history is not None:
                self._cp_queue_audio_history(origin.history, origin)

    def _cp_playback_origins(self) -> Iterator[ResponseOrigin]:
        yield from (self._cp_response_origins or {}).values()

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
        if not origin.audio_admitted:
            return
        playback = origin.playback
        previous_stop = playback.stopped_ms if playback is not None else None
        if playback is not None and stopped_at is not None:
            playback.stop(stopped_at)
        if origin.recovery_started:
            if playback is not None and playback.stopped_ms != previous_stop and origin.history is not None:
                self._cp_queue_audio_history(origin.history, origin)
            return
        origin.recovery_started = True
        message = origin.history or MessageBuilder.assistant_message("", self.state.response_start_offset_ms)
        self._cp_queue_audio_history(replace(message, content="", interrupted=True), origin)
        if playback is None:
            return
        pcm = bytes(playback.pcm)
        playback.pcm.clear()
        if playback.words or not pcm:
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
        usage = ClipTranscriptionUsage()
        try:
            if self._cp_leg_echo_free_input and playback.stopped_ms is not None and playback.confirmed_stop_ms is None:
                await self.clock.wait(TIMEOUTS.AUDIO_DRAIN_GRACE)
            pcm = pcm[: playback.heard_limit_ms() * rate * PCM16_BYTES_PER_SAMPLE // 1000]
            if len(pcm) < rate * PCM16_BYTES_PER_SAMPLE * MIN_RECOVERY_AUDIO_SECONDS:
                self._cp_compensate(CompensationEnum.TRANSCRIPT_RECOVERY_BRIEF, f"heard_ms={playback.stopped_ms or 0}")
                return
            async with contextlib.aclosing(transcribe_clip(pcm, rate, usage)) as segments:
                async for finalized in segments:
                    words.extend(finalized)
                    if words and origin.history is not None and origin.playback is playback:
                        playback.words = tuple(words)
                        self._cp_queue_audio_history(origin.history, origin)
        except Exception:
            logger.warning(
                f"{self._cp_label} - interrupted speech recognition failed; usage unknown; "
                f"clip_ms={len(pcm) * 1000 // (rate * PCM16_BYTES_PER_SAMPLE)} "
                f"sent_ms={usage.sent_bytes * 1000 // (rate * PCM16_BYTES_PER_SAMPLE)} "
                f"send_finished={usage.send_finished} finalized_words={len(words)}",
                exc_info=True,
            )
        finally:
            if usage.submitted_bytes:
                self._cp_record_vendor_cost(
                    CostCategoryEnum.TRANSCRIPT_RECOVERY,
                    STREAMING_STT_MODEL,
                    {Unit.INPUT_AUDIO_SECOND: stt_billed_seconds(usage.sent_bytes / (rate * PCM16_BYTES_PER_SAMPLE))},
                    {
                        "submitted_bytes": usage.submitted_bytes,
                        "sent_bytes": usage.sent_bytes,
                        "send_finished": usage.send_finished,
                        "finalized_words": len(words),
                    },
                    usage.completed,
                )

    @abstractmethod
    def _cp_injected_message(self, text: str) -> MessageInput: ...

    @abstractmethod
    def _cp_reserve_audio_history(self, message: MessageInput, origin: ResponseOrigin) -> Coroutine[Any, Any, None]: ...

    def _cp_queue_audio_history(self, message: MessageInput, origin: ResponseOrigin) -> asyncio.Task[None]:
        if origin.recovery_started:
            playback = origin.playback
            text = playback.heard_text() if playback is not None else ""
            message = replace(message, content=visible_response_text(text, origin.tools.names), interrupted=True)
        if origin.history_sequence is None:
            message = replace(message, turn=TurnPlacementEnum.NEW_TURN)
        write = self._cp_reserve_audio_history(message, origin)
        if origin.history_sequence is not None:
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
    async def _cp_commit_caller_turn(
        self,
        text: str,
        placement: TurnPlacementEnum,
        started_at: float | None,
        revision: bool,
    ) -> None: ...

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

    async def _cp_drop_caller_turn(self, reason: WordlessReasonEnum) -> None:
        owed_before = self._cp_owed_before_onset and not self._cp_last_accepted_answered
        caller_turn = self._cp_caller_turns
        playback_generation = self._cp_playback_generation
        if self.state.waiting_for_initial_greeting and self.realtime.can_adopt_current_input(
            self.provider_ws, self._cp_active_response_id
        ):
            self._cp_retire_response()
            self._cp_pending_reply = None
            self._cp_sent_reply = None
            self.debt.resume_wait(self.clock.now())
        await self._cp_void_provisional_turn(reason)
        if caller_turn != self._cp_caller_turns or playback_generation != self._cp_playback_generation:
            return
        self._cp_owed_before_onset = False
        cut = self._cp_take_cut_clip()
        if cut is not None and cut.source is not HeardSourceEnum.FILLER:
            self._cp_track_caller_side_task(
                asyncio.create_task(self._cp_resume_cut_clip(cut, caller_turn, playback_generation))
            )
            return
        if owed_before and not self._cp_call_over:
            self._cp_owed_before_onset = True
            await self._cp_redrive_owed_reply()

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
            self._cp_mark_turn_answered(self._cp_caller_turns, None)
            caller_turn = self._cp_caller_turns
            playback_generation = self._cp_playback_generation
            await self._cp_run_caller_intents(self.caller_turn.reply_finished())
        await self._cp_discard_queued_playback()
        for intent in discarded:
            await send_truncate(ws, intent, self._cp_label, self.realtime.send)
        await self._cp_amend_interrupted_history(origin)
        if caller_turn != self._cp_caller_turns or playback_generation != self._cp_playback_generation:
            return
        cut = self._cp_take_cut_clip()
        if cut is not None and cut.source is not HeardSourceEnum.FILLER:
            self._cp_track_caller_side_task(
                asyncio.create_task(self._cp_resume_cut_clip(cut, caller_turn, playback_generation))
            )
            return
        if owed_before and not self._cp_call_over:
            self._cp_owed_before_onset = True
            await self._cp_redrive_owed_reply()

    async def _cp_redrive_owed_reply(self) -> None:
        async with self._caller_turn_lock:
            origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
            if (
                not self._cp_owed_before_onset
                or self._cp_last_accepted_answered
                or (
                    origin is not None
                    and origin.audio_admitted
                    and not origin.recovery_started
                    and self.realtime.owns_response_timeout(self.provider_ws, self._cp_active_response_id)
                )
                or self._cp_route_repaired_turn == self._cp_caller_turns
                or self._cp_call_over
                or self._cp_ending
                or self._cp_swap_settling
                or self._cp_session_suspended
                or self._cp_words_owed
                or self.caller_turn.provisional_pending
                or self.caller_turn.state is not CallerTurnState.LISTENING
            ):
                return
            self._cp_owed_before_onset = False
            self._cp_compensate(CompensationEnum.OWED_REPLY_REDRIVEN, f"turn={self._cp_caller_turns}")
            self._cp_words_owed = False
            self._cp_last_accepted_turn = self._cp_caller_turns
            self.debt.reopen(self._cp_caller_turns, self.clock.now())
            self._cp_owe_the_caller()
            if (
                self.assistant_config.teammates
                and not self._routed_this_utterance
                and (self._control_task is None or self._cp_control_turn != self._cp_caller_turns)
            ):
                self._launch_control_decision(list(self.state.messages), TurnPlacementEnum.OPEN_TURN)
            self.caller_turn.reply_started()
            await self._cp_run_caller_intents([RequestReply(False)])

    def _cp_take_cut_clip(self) -> CutClip | None:
        cut, self._cp_cut_clip = self._cp_cut_clip, None
        if cut is None or self.clock.now() - cut.cut_at > CLIP_RESUME_WINDOW_S:
            return None
        return cut

    async def _cp_resume_cut_clip(self, cut: CutClip, caller_turn: int, playback_generation: int) -> None:
        if caller_turn != self._cp_caller_turns or playback_generation != self._cp_playback_generation:
            return
        if cut.resumes >= CLIP_RESUME_LIMIT:
            self._cp_compensate(CompensationEnum.CLIP_RESUME_SKIPPED, f"cut_ms={cut.played_ms} reason=limit")
            return
        if self._cp_leg_echo_free_input:
            playback = cut.origin.playback
            cut = replace(cut, played_ms=(playback.confirmed_stop_ms or 0) if playback is not None else 0)
        if cut.played_ms * self._cp_audio_rate * PCM16_BYTES_PER_SAMPLE // 1000 >= len(cut.speech.data):
            self._cp_compensate(CompensationEnum.CLIP_RESUME_SKIPPED, f"cut_ms={cut.played_ms} reason=nothing_left")
            return
        if cut.origin.retired or cut.origin.generation != self._cp_tool_generation():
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
        ws = self.provider_ws
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        discarded = self.turn.discard_reply()
        self._cp_mark_turn_answered(turn, None)
        await self._cp_discard_queued_playback()
        for intent in discarded:
            await send_truncate(ws, intent, self._cp_label, self.realtime.send)
        await self._cp_amend_interrupted_history(origin)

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
        self._cp_replay.settled(None)
        await self._cp_drop_wordless_caller_turn(WordlessReasonEnum.MISSING)

    async def _cp_release_words_now(self) -> None:
        if not self.turn.awaiting_words:
            return
        self.turn.awaiting_words = False
        self._cancel_words_wait()
        await self._cp_release_patience_now()

    def _cp_note_sent(self, kind: str) -> None:
        if self._cp_recent_sends is None:
            self._cp_recent_sends = deque(maxlen=RECENT_PROVIDER_EVENTS)
        self._cp_recent_sends.append((kind, self.clock.now()))

    def _cp_recent_traffic(self, events: Sequence[tuple[str, float]] | None) -> str:
        now = self.clock.now()
        return ", ".join(f"{kind}@{at - now:+.1f}s" for kind, at in (events or ()))

    @property
    def _cp_caller_transcript(self) -> CallerTranscription:
        if self._cp_transcription is None:
            self._cp_transcription = CallerTranscription(self.realtime.transcript_scope)
        return self._cp_transcription

    async def _cp_ingest_caller_transcript(self, event: dict) -> None:
        input_session = self.provider_ws
        input_origin = self._cp_reply_request_origin()
        transcript = event.get("transcript") or ""
        cursor = self._cp_caller_transcript
        source = (event["item_id"], event.get("content_index", 0)) if event.get("item_id") else None
        if cursor.revises_a_closed_item(source):
            logger.info(f"{self._cp_label} - ignored a late revision of closed caller item {source}")
            return
        fresh_item = source is None or source != cursor.open_source
        owns_input = self._cp_replay.is_current_input(source[0] if source else None)
        superseded_provisional = (
            fresh_item
            and source is not None
            and not owns_input
            and self._cp_replay.is_last_provisional_input(source[0])
        )
        settlement = (
            self._cp_replay.settled(source[0] if source else None)
            if fresh_item
            else ReplaySettlement(None, None, False, False, None)
        )
        if settlement is None:
            logger.info(f"{self._cp_label} - ignored transcription outside its admitted input {source}")
            return
        unbacked = fresh_item and settlement.consumed_speech_seconds is None
        speech_ms = None if settlement.available_speech_seconds is None else settlement.available_speech_seconds * 1000
        words_owed = owns_input and self._cp_words_owed
        outran_words = owns_input and self._cp_onset_outran_words
        if owns_input:
            self._cp_words_owed = self._cp_onset_outran_words = False
            self._cp_reply_awaits_words = False
            self._cancel_words_wait()
        incomplete = bool(event.get("incomplete"))
        if not is_meaningful_transcript(transcript) and not incomplete:
            if transcript:
                logger.info(f"{self._cp_label} - skipped junk transcript {transcript!r}")
            if owns_input and self.turn.awaiting_words and self._cp_has_unheard_generation():
                self._cp_owed_before_onset = False
                await self._cp_release_words_now()
                return
            reason = WordlessReasonEnum.JUNK if transcript else WordlessReasonEnum.EMPTY
            if words_owed:
                await self._cp_drop_wordless_caller_turn(reason)
            elif owns_input:
                await self._cp_drop_caller_turn(reason)
            return
        messages = self.state.messages
        heard_so_far = transcript
        if owns_input and self.caller_turn.provisional_pending:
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
        if reissued_without_a_commit or (
            delta.ambiguous
            and cursor.repeats_the_span(transcript)
            and transcript_outruns_forwarded_speech(transcript, speech_ms or 0.0)
        ):
            logger.info(
                f"{self._cp_label} - reissued transcript {transcript[:60]!r}: {len(transcript)} chars for "
                f"{speech_ms or 0.0:.0f} ms of forwarded speech, committed={not unbacked}, words_owed={words_owed}"
            )
            if words_owed:
                await self._cp_drop_wordless_caller_turn(WordlessReasonEnum.PHANTOM)
            elif owns_input:
                await self._cp_drop_caller_turn(WordlessReasonEnum.PHANTOM)
            return
        if delta.ambiguous:
            if not owns_input:
                return
            self._cp_on_caller_speech()
            cursor.reject(transcript)
            self.tape.note_reject(self.clock.now(), self._cp_caller_turns, transcript)
            self._cp_uncertain_transcript_turn = self._cp_caller_turns
            self._cp_mark_turn_answered(self._cp_caller_turns, None)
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
        echo = self._cp_is_self_echo(transcript, settlement.provisional)
        if not is_meaningful_transcript(transcript) or echo:
            if echo and cursor.open_span == cursor.consumed:
                cursor.accept(heard_so_far, transcript, source)
                cursor.settle()
            if owns_input:
                await self._cp_drop_caller_turn(WordlessReasonEnum.SELF_ECHO if echo else WordlessReasonEnum.JUNK)
            return
        forwarded_ms = speech_ms
        if cursor.extends_open_span(transcript, source):
            forwarded_ms = (speech_ms or 0.0) + self._cp_open_span_forwarded_ms
        if fresh_item and transcript_outruns_forwarded_speech(transcript, forwarded_ms):
            logger.info(
                f"{self._cp_label} - phantom transcript {transcript[:60]!r}: "
                f"{len(transcript)} chars for {forwarded_ms:.0f} ms of forwarded speech, "
                f"words_owed={words_owed}"
            )
            if words_owed:
                await self._cp_drop_wordless_caller_turn(WordlessReasonEnum.PHANTOM)
            elif owns_input:
                await self._cp_drop_caller_turn(WordlessReasonEnum.PHANTOM)
            return
        placement = cursor.placement(transcript, source)
        if placement is TurnPlacementEnum.OPEN_TURN and cursor.open_text == transcript:
            if owns_input:
                await self._cp_drop_caller_turn(WordlessReasonEnum.PHANTOM)
            return
        cursor.accept(heard_so_far, transcript, source)
        self._cp_open_span_forwarded_ms = (settlement.consumed_speech_seconds or 0.0) * 1000 + (
            self._cp_open_span_forwarded_ms if placement is TurnPlacementEnum.OPEN_TURN else 0.0
        )
        if not owns_input:
            if (
                superseded_provisional
                and self.caller_turn.voice_active
                and self.caller_turn.provisional_pending
                and self._cp_provisional_reply is ProvisionalReplyEnum.DEFERRED
            ):
                self.caller_turn.void_provisional_turn()
                self._cp_provisional_reply = ProvisionalReplyEnum.NONE
            origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
            if (
                fresh_item
                and source is not None
                and (settlement.consumed_speech_seconds or 0) > 0
                and origin is not None
                and origin.caller_source is not None
                and origin.purpose is ResponsePurposeEnum.ANSWER
                and not origin.audio_admitted
                and self.turn.awaiting_words
            ):
                await self._cp_discard_held_reply(origin, True)
            self._cp_last_accepted_answered = False
            self._cp_owed_before_onset = True
            await self._cp_commit_caller_turn(transcript, placement, settlement.started_at, not fresh_item)
            if fresh_item and source is not None and (settlement.consumed_speech_seconds or 0) > 0:
                self._cp_adopt_input_knowledge(
                    input_session,
                    input_origin,
                    source,
                    self._cp_caller_question() or transcript,
                    True,
                )
            return
        spoke_over_injected_line = self._idle_nudge_in_flight
        confirming_provisional = self.caller_turn.provisional_pending
        deferred_reply = confirming_provisional and self._cp_provisional_reply is ProvisionalReplyEnum.DEFERRED
        endpoint_uncertain = self.caller_turn.committed_reason is EndpointReasonEnum.CAP
        response_id = self._cp_active_response_id
        origin = (self._cp_response_origins or {}).get(response_id)
        can_adopt_input = (origin is None or origin.caller_source is None) and (
            not self.state.waiting_for_initial_greeting
            or self.realtime.can_adopt_current_input(self.provider_ws, response_id)
        )
        replace_reply = origin is not None and not origin.retired and origin.caller_source is not None
        if origin is not None and not origin.retired and not can_adopt_input:
            self._cp_retire_response()
            self._cp_pending_reply = None
            self._cp_sent_reply = None
            discarded = self.turn.discard_reply()
            self.turn.on_response_done()
            await self._cp_discard_queued_playback()
            for intent in discarded:
                await send_truncate(input_session, intent, self._cp_label, self.realtime.send)
        await self._cp_confirm_provisional_turn()
        transcript, placement = self._cp_rejoin_a_cut_fragment(messages, transcript, placement)
        self._cp_note_cap_fragment(transcript)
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
            and can_adopt_input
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
            if (self.debt.answered_turn == current_origin[1] and not confirming_provisional) or (
                self.turn.audio_forwarded
            ):
                self._cp_last_accepted_answered = True
        if outran_words:
            self._cp_note_caller_onset()
        if spoke_over_injected_line:
            await self._cp_discard_queued_playback()
        await self._cp_commit_caller_turn(transcript, placement, settlement.started_at, not fresh_item)
        if not replace_reply:
            await self._cp_answer_an_orphan_turn()
        self._launch_control_decision(list(self.state.messages), placement)
        question = self._cp_caller_question() or transcript
        self._cp_adopt_input_knowledge(input_session, input_origin, source, question, False)
        self._cp_launch_kb_prefetch(question)
        if self.turn.on_caller_transcript(transcript):
            self._launch_patience_release()
        await self._cp_release_words_now()
        if deferred_reply or replace_reply:
            await self._cp_run_caller_intent(RequestReply(endpoint_uncertain))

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
                    if current() and not turn.is_audio_dropped(item):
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

    def _cp_next_filler_line(self) -> str:
        index = 0 if self._cp_last_filler_line is None else TOOL_FILLER_LINES.index(self._cp_last_filler_line) + 1
        return TOOL_FILLER_LINES[index % len(TOOL_FILLER_LINES)]

    def _launch_patience_release(self) -> None:
        if self._patience_task is not None and not self._patience_task.done():
            self._patience_task.cancel()
        self._patience_task = asyncio.create_task(self._patience_release())

    async def _patience_release(self) -> None:
        await self.clock.wait(PATIENCE_HOLD_MS / 1000 + PATIENCE_RELEASE_SLACK_SECONDS)
        await self._cp_release_patience_now()

    @property
    def _cp_waiting_for_caller_resolution(self) -> bool:
        return self.caller_turn.voice_through_own_speech or self.caller_turn.provisional_pending

    def _cp_gate_response_audio(self, item_id: str | None, delta: str) -> list[Intent] | None:
        gated = self.turn.gate_audio(item_id, delta)
        if gated is None and not self.turn.audio_forwarded and self._cp_waiting_for_caller_resolution:
            return self.turn.hold_audio(item_id, delta)
        return gated

    async def _cp_release_patience_now(self) -> bool:
        if not self.turn.audio_forwarded and self._cp_waiting_for_caller_resolution:
            return False
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        if origin is not None and not self._cp_response_origin_is_current(origin):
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
            if current and (origin is None or origin.completion_status is CompletionStatusEnum.COMPLETED):
                self.debt.note_produced()
            if (
                current
                and origin is not None
                and origin.completion_status
                in (
                    CompletionStatusEnum.CANCELLED,
                    CompletionStatusEnum.FAILED,
                    CompletionStatusEnum.INCOMPLETE,
                    CompletionStatusEnum.UNKNOWN,
                )
            ):
                self._cp_recover_interrupted_history(origin, None)
            elif (
                current
                and (
                    origin is None
                    or (
                        not origin.dispatched_tool
                        and not origin.recovery_started
                        and origin.completion_status in (None, CompletionStatusEnum.COMPLETED)
                    )
                )
                and (
                    origin is None
                    or origin.purpose is ResponsePurposeEnum.ANSWER
                    or self._cp_route_repaired_turn == origin.caller_turn
                )
            ):
                self._cp_mark_turn_answered(self._cp_caller_turns, origin)
            for intent in released:
                if current and isinstance(intent, CommitText):
                    self._cp_observe_commit(intent.text)
                    self._cp_reply_text = intent.text
            return current
        return False

    async def _cp_finish_response(self, response: dict) -> None:
        completion = self.realtime.completion(response)
        response_id = completion.response_id
        origin = (self._cp_response_origins or {}).get(response_id) if response_id is not None else None
        if origin is None:
            logger.warning(f"{self._cp_label} - ignoring completion without an owned response: {response_id!r}")
            with contextlib.suppress(Exception):
                await self._cp_record_response_usage(completion)
            return
        if origin.completion_status is not None:
            return
        output_items = completion.output
        current = self._cp_response_origin_is_current(origin)
        origin.completion_status = completion.status
        origin.failure = completion.failure
        if not current:
            try:
                if not origin.audio_admitted and origin.playback is None:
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
        if completion.status in (CompletionStatusEnum.COMPLETED, CompletionStatusEnum.FAILED):
            origin.control = completion.control
            if completion.control is not None and origin.purpose is ResponsePurposeEnum.ANSWER:
                self._cp_caller_intent = completion.control.intent
        generation = origin.generation
        turn = self.turn
        caller_turn = self._cp_caller_turns

        def current_response() -> bool:
            return (
                self.turn is turn
                and caller_turn == self._cp_caller_turns
                and not self._cp_call_over
                and self._cp_response_origin_is_current(origin)
            )

        self.turn.mark_provider_event("response.done")
        produced = False
        verdict = TurnVerdictEnum.COMPLETE
        response_text = ""
        try:
            out = await process_response_output(
                completion,
                lambda call: self._cp_spawn_tool_call(call, generation),
            )
            if not current_response():
                await self._cp_record_interrupted_response_history(completion.output, origin)
                return
            origin.dispatched_tool = out.dispatched_tool
            if out.dispatched_tool and self.debt.answered_by is origin:
                self._cp_reopen_answer(origin.caller_turn)
            response_text = out.text
            heard = self.turn.audio_reaches_caller()
            verdict = out.verdict(heard)
            if out.speech_cut:
                logger.info(
                    f"{self._cp_label} - response {completion.status}: "
                    f"reason={completion.cancellation} error={completion.error!r}"
                )
                if self.debt.answered_by is origin:
                    self._cp_reopen_answer(origin.caller_turn)
                if origin.playback is not None and self.turn.releasing_audio is None:
                    self._cp_recover_interrupted_history(origin, None)
            if verdict is TurnVerdictEnum.EMPTY:
                logger.info(
                    f"{self._cp_label} - empty response: status={completion.status} "
                    f"cancellation={completion.cancellation} error={completion.error!r} "
                    f"items={completion.item_shapes} text_chars={len(out.text)} heard={heard}"
                )
            if (
                self.turn.releasing_audio is None
                and not self.turn.release_failed
                and not origin.recovery_started
                and (origin.purpose is ResponsePurposeEnum.ANSWER or self._cp_route_repaired_turn == origin.caller_turn)
                and out.answered_the_caller(self.turn.audio_forwarded)
            ):
                self._cp_mark_turn_answered(origin.caller_turn, origin)
            produced = out.produced_real_turn(heard)
            if produced and (self.turn.audio_forwarded or out.dispatched_tool):
                self.debt.note_produced()
            interrupted = self.turn.was_interrupted()
            committable = out.text if heard and not self.turn.was_interrupted() and not out.speech_cut else ""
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
        if not current_response():
            return
        self._cp_spawn_control_tail(produced, verdict, response_text)

    @abstractmethod
    def _cp_opening_line(self) -> str | None: ...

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
        if self.caller_turn.state not in (CallerTurnState.LISTENING, CallerTurnState.SELF_SPEAKING):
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
        await self._cp_run_caller_intents([RequestReply(False)])

    async def _cp_confirm_provisional_turn(self) -> None:
        async with self._caller_turn_lock:
            if self.caller_turn.provisional_pending:
                self._cp_orphan_until = 0.0
            await self._cp_run_caller_intents(self.caller_turn.confirm_provisional_turn())

    async def _cp_void_provisional_turn(self, reason: WordlessReasonEnum) -> None:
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
        else:
            self._cp_provisional_reply = ProvisionalReplyEnum.NONE
        if active is None or not held:
            if self.turn.held_deltas:
                self._cp_track_caller_side_task(asyncio.create_task(self._cp_release_patience_now()))
            return
        await self._cp_discard_held_reply(active, False)

    async def _cp_discard_held_reply(self, origin: ResponseOrigin, awaiting_words: bool) -> None:
        origin.retired = True
        self._cp_active_response_id = None
        ws = self.provider_ws
        discarded = self.turn.discard_reply()
        self.turn.awaiting_words = awaiting_words
        self.turn.on_response_done()
        for intent in discarded:
            await send_truncate(ws, intent, self._cp_label, self.realtime.send)

    async def _cp_yield_own_speech(self) -> None:
        active = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        if (
            active is not None
            and active.completion_status is CompletionStatusEnum.COMPLETED
            and active.control is not None
            and active.control.action in (ControlAction.STAY, ControlAction.END)
            and not active.control.actions
            and self._cp_response_origin_is_current(active)
            and self._cp_self_speech is None
            and not any(self._cp_playback_may_be_audible(origin) for origin in self._cp_playback_origins())
        ):
            return
        self._cp_stop_self_speech()
        self.clock.release_audible()
        if active is not None and active.provisional:
            self._cp_stop_superseded_playback(active)
            await self._cp_discard_queued_playback()
            return
        if (
            active is not None
            and active.purpose is ResponsePurposeEnum.ANSWER
            and self._cp_response_origin_is_current(active)
            and self._cp_playback_may_be_audible(active)
        ):
            self._cp_recover_interrupted_answer(active)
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

    def _cp_bind_caller_input(self, identity: str) -> None:
        self._cp_replay.bind_input(identity)

    def _cp_resume_caller_input(self, session: Any) -> None:
        if session is self.provider_ws and self.caller_turn.voice_active:
            self.caller_turn.void_provisional_turn()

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
                await self._cp_run_caller_intent(request or RequestReply(False))
            return bool(committed)

    def _cp_init_caller_turns(self) -> None:
        self.caller_turn = CallerTurnEngine(
            clock=self.clock.now,
            echo_free_input=self._cp_leg_echo_free_input,
            reference_voice=False,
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

    async def _cp_send_reply_request(self, ws: Any, command: dict) -> bool:
        if self.turn.awaiting_words and self._cp_has_unheard_generation():
            return False
        if self.caller_turn.provisional_pending:
            self._cp_provisional_reply = ProvisionalReplyEnum.DEFERRED
            return False
        armed = self._cp_reply_awaits_words
        self._cp_arm_words_hold()
        sent = await self._cp_send_provider(ws, command)
        if not sent:
            self._cp_reply_awaits_words = armed
        if sent and self.caller_turn.provisional_pending:
            self._cp_provisional_reply = ProvisionalReplyEnum.REQUESTED
        return sent

    def _cp_cancel_caller_turn_tasks(self) -> None:
        self._cp_pending_reply = None
        for task in self._caller_side_tasks or ():
            if not task.done():
                task.cancel()

    async def _cp_caller_turns_reply_started(self) -> None:
        async with self._caller_turn_lock:
            self.caller_turn.reply_started()

    async def _cp_caller_vad_event(self, event: VadEvent) -> None:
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
        self.tape.note_playout(self.clock.now(), self._cp_caller_turns, active)
        async with self._caller_turn_lock:
            engine = self.caller_turn
            if active:
                engine.playout_started()
                return
            intents = engine.playout_finished()
            self._cp_reply_reference = (self._cp_reply_text, self.clock.now() + SELF_ECHO_TAIL_SECONDS)
            await self._cp_run_caller_intents(intents)
        await self._cp_redrive_owed_reply()

    async def _cp_tick_caller_turns(self) -> None:
        async with self._caller_turn_lock:
            await self._cp_run_caller_intents(self.caller_turn.tick())

    async def _cp_caller_turns_frame(self, pcm: bytes, rate: int) -> None:
        async with self._caller_turn_lock:
            await self._cp_run_caller_intents(self.caller_turn.caller_audio(pcm, rate))

    async def _cp_caller_turns_reply_finished(self) -> None:
        async with self._caller_turn_lock:
            await self._cp_run_caller_intents(self.caller_turn.reply_finished())

    async def _cp_caller_turns_self_speech(self, speaking: bool) -> None:
        async with self._caller_turn_lock:
            if speaking:
                self.caller_turn.self_speech_started()
                return
            await self._cp_run_caller_intents(self.caller_turn.self_speech_finished())
        await self._cp_redrive_owed_reply()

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
                self._cp_replay.committed(intent.provisional, intent.started_at)
                if not self._cp_session_suspended:
                    await self._cp_send_provider(self.provider_ws, {"type": "input_audio_buffer.commit"})
                self._cp_words_owed = True
                if not intent.provisional:
                    self._cp_count_caller_turn(intent.reason, intent.rescores)
                    self._cp_cap_cut_pending = intent.reason is EndpointReasonEnum.CAP
                    record_caller_turn(intent)
            case ConfirmCallerTurn():
                self._cancel_pending_control()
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
                if intent.endpoint_uncertain:
                    self._cp_compensate(CompensationEnum.ENDPOINT_UNCERTAIN, f"turn={self._cp_caller_turns}")
                    command = endpoint_uncertain_command()
                else:
                    command = {"type": "response.create"}
                await self._cp_send_reply_request(self.provider_ws, command)
            case NotifyCallerSpeaking():
                if intent.speaking:
                    self._cp_note_caller_onset()
                    await self._cp_leg_speech_started()
                elif self.turn.caller_speaking or not self.caller_turn.listening_through_own_speech:
                    await self._cp_leg_speech_stopped()
            case StopSelfSpeech():
                if await self._cp_abort_self_speech():
                    self.clock.release_audible()
            case ResetCallerVoiceSource():
                await self._cp_reset_caller_voice_source()
            case ProvisionalTurnLapsed():
                self._cp_orphan_until = self.clock.now() + ORPHAN_TRANSCRIPT_WINDOW_MS / 1000
                self._cp_replay.reject_latest_commit()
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
        if payload.get("type") == "response.create":
            active = (self._cp_response_origins or {}).get(self._cp_active_response_id)
            if (
                active is not None
                and active.failure is not None
                and (active.generation, active.caller_turn) == (self._cp_tool_generation(), self._cp_caller_turns)
            ):
                return False
        if payload.get("type") == "response.create" and self._cp_route_repaired_turn == self._cp_caller_turns:
            if self.debt.answered_turn == self._cp_caller_turns or payload != route_recovery_command():
                return False
            self.debt.continuation_expected = True
        origin = None
        if payload.get("type") == "response.create":
            if (opening_line := self._cp_cut_opening_line()) and not self.realtime.has_pending_caller_input(ws):
                request = payload.get("response") or {}
                payload = {
                    **payload,
                    "response": {**request, "opening_line": opening_line},
                }
            origin = ReplyRequestOrigin(self._cp_tool_generation(), self._cp_caller_turns)
            self._cp_pending_reply = origin
        try:
            if payload.get("type") == "input_audio_buffer.commit":
                self._cp_route_repaired_turn = -1
                self._cp_sent_reply = None
            if origin is not None and ws is self.provider_ws:
                self._cp_replay.requested()
                self._cp_sent_reply = (ws, origin)
                self.turn.mark_response_requested()
                self.tape.note_request(self.clock.now(), self._cp_caller_turns)
            await self.realtime.send(ws, payload)
            self._cp_note_sent(str(payload.get("type")))
        finally:
            if origin is not None and self._cp_pending_reply is origin:
                self._cp_pending_reply = None
        return True

    async def _cp_negotiate_caller_voice_source(
        self,
        voice_events: bool,
        echo_free_input: bool,
        reference_voice: bool,
    ) -> None:
        if not voice_events:
            raise RuntimeError("Cascade requires media-leg caller voice events")
        self.caller_turn.echo_free_input = echo_free_input
        self.caller_turn.reference_voice = reference_voice

    @abstractmethod
    async def _cp_leg_speech_started(self) -> None: ...

    @property
    @abstractmethod
    def _cp_call_direction(self) -> CallDirectionEnum: ...

    @property
    @abstractmethod
    def _cp_leg_echo_free_input(self) -> bool: ...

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

    async def _cp_open_session(self, ws: Any) -> None:
        opening_line = self._cp_opening_line() or None
        await self._cp_push_session(ws, self.system_message)
        if opening_line is not None:
            await self._cp_trigger_opening_line(ws, opening_line)

    async def _cp_trigger_opening_line(self, ws: Any, message: str) -> None:
        logger.info(f"{self._cp_label} - triggering opening line: {message[:100]}")
        self.state.waiting_for_initial_greeting = True
        self._cp_owe_the_caller()
        await self._cp_send_provider(ws, trigger_response())

    async def _cp_push_active_config(self) -> None:
        if self.provider_ws is not None:
            await self._cp_push_session(self.provider_ws, self.system_message)

    @abstractmethod
    async def _cp_apply_escalate(self) -> None: ...

    @abstractmethod
    async def _cp_send_audio_chunk(self, pcm: bytes, rate: int, item_id: str | None) -> bool: ...

    @abstractmethod
    async def _cp_dispatch_provider_event(self, raw_message: str | bytes | dict) -> None: ...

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
        if self._cp_kb_prefetch is not None and self._cp_kb_prefetch.caller_source is not None:
            self._cp_drop_kb_prefetch()
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        if (
            origin is not None
            and origin.playback is not None
            and (origin.completion_status is None or self._cp_playback_may_be_audible(origin))
        ):
            self._cp_retire_response()
        ws = self.provider_ws
        self.provider_ws = None
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()
        task = self._cp_provider_task
        if task is not None and task is not asyncio.current_task():
            _, pending = await asyncio.wait({task}, timeout=TIMEOUTS.PROVIDER_DRAIN_TIMEOUT)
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
        if self._cp_route_repaired_turn == self._cp_caller_turns and self._cp_stop_self_speech():
            await self._cp_discard_queued_playback()
        await self._cp_provider_availability_changed()
        if old is not None:
            with contextlib.suppress(Exception):
                await old.close()

    async def _cp_connect_fresh_session(self) -> Any:
        return await self.realtime.open_session(self)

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
            f"{self._cp_label} - reopening conversation ({self.debt.reconnects}/{LIMITS.MAX_CONSECUTIVE_RECONNECTS})"
        )
        self._cp_session_suspended = True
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
            self._cp_caller_turns > 0
            or self.state.waiting_for_initial_greeting
            or self.debt.owed
            or self.debt.remedy_attempted
        )

    def _cp_last_caller_row_unanswered(self) -> bool:
        return (
            last_caller_sequence(self.state.messages) is not None
            and self.debt.answered_turn < self._cp_last_accepted_turn
        )

    def _cp_conversation_awaits_a_reply(self) -> bool:
        return self._cp_last_caller_row_unanswered() or not self._cp_caller_turns

    async def _cp_resume_in_a_fresh_session(self) -> None:
        previous = self.provider_ws
        reply = previous.reply if isinstance(previous, CascadeSession) else None
        request_origin = self._cp_reply_request_origin()
        request = None
        receipt_boundary = (
            reply.anchored[-1].after_rows if reply is not None and reply.anchored else self._cp_history_length()
        )
        if (
            reply is not None
            and self._cp_composed_reply_is_current(reply.identity)
            and not reply.cancelled
            and not self._cp_turn_settled()
            and reply.configuration == previous.configuration
            and reply.anchored == tuple(previous.anchored)
            and not any(row.action_outcome is not None for row in self.state.messages[receipt_boundary:])
        ):
            request = copy.deepcopy(reply.request)
            if reply.origin != request_origin:
                request.pop("answer_instructions", None)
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
            if self._cp_reply_owed() and (opening_line is None or not self._cp_spoken_this_turn()):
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
        for origin in (self._cp_response_origins or {}).values():
            origin.retired = True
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
            await self._cp_push_session(ws, self.system_message)
            if self._cp_call_over:
                await ws.close()
                return
            self.provider_ws = ws
            self._cp_transcription = None
            if opening_line is not None:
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
                async with self._cp_sending():
                    if (
                        ws is self.provider_ws
                        and not self._cp_call_over
                        and not self._cp_ending
                        and not self._cp_caller_voice_active
                        and self._cp_reply_owed()
                        and (not isinstance(ws, CascadeSession) or ws.reply is None)
                    ):
                        command = {"type": "response.create"}
                        if self._cp_route_repaired_turn == self._cp_caller_turns:
                            command = route_recovery_command()
                        elif (
                            request is not None
                            and request_origin == self._cp_reply_request_origin()
                            and isinstance(ws, CascadeSession)
                            and reply.configuration == ws.configuration
                            and reply.anchored == tuple(previous.anchored)
                            and not ws.anchored
                            and not any(
                                row.action_outcome is not None for row in self.state.messages[receipt_boundary:]
                            )
                        ):
                            command["response"] = request
                        with contextlib.suppress(Exception):
                            await self._cp_send_provider_sequence(ws, command)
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

    def _cp_remember_whisper(self, text: str) -> None:
        if self._cp_standing_whispers is None:
            self._cp_standing_whispers = []
        self._cp_standing_whispers.append(StandingWhisper(text, len(self.state.messages), self._cp_caller_turns))

    async def _cp_whisper(self, ws: Any, text: str) -> bool:
        self._cp_remember_whisper(text)
        return ws is not None and ws.state.name == "OPEN"

    async def _cp_on_reopen_failure(self) -> None:
        self.state.finalized = True

    def _cp_stop_self_speech(self) -> bool:
        self._cp_playback_generation += 1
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
        for previous in self._cp_playback_origins():
            if (
                previous.completion_status is not None
                and previous.playback is not None
                and not self._cp_playback_may_be_audible(previous)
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
        if (
            self._cp_callback_ask_redriven is not None
            and self._cp_callback_ask_redriven is self._cp_callback_confirmation_ask
            and self._cp_owes_callback_question()
        ):
            self._cp_response_origins[response_id].purpose = ResponsePurposeEnum.CONTROL
        if self._cp_caller_speaking:
            self.turn.condemn_response = True
        if (
            self._cp_caller_turns == self.debt.answered_turn
            and not (self.caller_turn.state is CallerTurnState.AWAITING_REPLY)
            and not provisional
            and not self.state.waiting_for_initial_greeting
            and not self._cp_swap_settling
            and not self.debt.continuation_expected
        ):
            self.turn.condemn_response = True
        self.debt.continuation_expected = False
        if self._cp_reply_awaits_words:
            self._cp_reply_awaits_words = False
            self.turn.awaiting_words = True
            self._launch_words_wait(response_id)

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
                return False
            return self._cp_created_response_is_current(response_id)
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
        if self._cp_route_repaired_turn == self._cp_caller_turns and not self.debt.continuation_expected:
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
        attempt, self._cp_callback_attempt = self._cp_callback_attempt, None
        if attempt is not None and attempt.action is SideActionEnum.CANCEL_CALLBACK:
            self._cp_callback_readback = None
        self.state.waiting_for_initial_greeting = False
        self._cp_on_caller_turn()
        self._cp_last_accepted_turn = self._cp_caller_turns
        self._cp_last_accepted_answered = False

    def _cp_on_caller_turn(self) -> None:
        self._cp_caller_turns += 1
        self._cp_caller_intent = CallerIntentEnum.UNKNOWN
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
                and self._cp_route_repaired_turn != caller_turn
                and generation == self._cp_tool_generation()
                and (
                    self._cp_response_origin_is_current(origin)
                    if origin is not None
                    else caller_turn == self._cp_caller_turns
                )
            )

        return is_current

    def _cp_playback_may_be_audible(self, origin: ResponseOrigin) -> bool:
        playback = origin.playback
        return playback is not None and (
            playback.queued_until > self.clock.now()
            or (
                self.caller_turn.listening_through_own_speech
                and playback.queued_until + TIMEOUTS.AUDIO_DRAIN_GRACE > self.clock.now()
            )
        )

    def _cp_stop_superseded_playback(self, kept: ResponseOrigin | None) -> None:
        for previous in self._cp_playback_origins():
            if previous is not kept and previous.playback is not None and self._cp_playback_may_be_audible(previous):
                self._cp_recover_interrupted_history(previous, self.clock.now())

    def _cp_retire_response(self) -> ResponseOrigin | None:
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        self._cp_stop_superseded_playback(origin)
        if origin is not None:
            origin.retired = True
            if origin.playback is not None and (
                origin.completion_status is None or self._cp_playback_may_be_audible(origin)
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
            audible
            and origin is not None
            and origin.purpose is ResponsePurposeEnum.ANSWER
            and self._cp_response_origin_is_current(origin)
            and self.debt.answered_by is origin
        ):
            self._cp_recover_interrupted_answer(origin)
        if (
            origin is not None
            and not origin.retired
            and self.turn.audio_forwarded
            and not self.turn.audio_suppressed
            and origin.history is None
        ):
            origin.history = replace(
                MessageBuilder.assistant_message("", audio_offset_ms=self.state.response_start_offset_ms),
                turn=TurnPlacementEnum.NEW_TURN,
            )
        self._cp_retire_response()
        self._cp_caller_turns += 1
        self._cp_caller_intent = CallerIntentEnum.UNKNOWN
        self._cancel_pending_control()
        self.clock.release_audible()
        self._cp_mark_activity()
        self._idle_reengaged = False
        return origin if audible else None

    async def _maybe_recover_dead_turn(
        self,
        produced: bool,
        control_acted: bool,
        verdict: TurnVerdictEnum,
        side_acted: bool,
    ) -> None:
        ctx = CompletionContext(
            now=self.clock.now(),
            verdict=verdict,
            produced=produced,
            caller_turn=self._cp_caller_turns,
            suppressed=(
                control_acted or self._cp_swap_settling or not self._reflex_session_live or self._cp_caller_speaking
            ),
            route_repaired=self._cp_route_repaired_turn == self._cp_caller_turns,
            caller_engaged=self._cp_caller_voice_active or self.caller_turn.provisional_pending,
            side_acted=side_acted,
            response_in_flight=self.turn.response_in_flight,
            tool_in_flight=self.tool_runner.has_in_flight,
        )
        match self.debt.decide_on_completion(ctx):
            case CompletionActionEnum.REDRIVE_ROUTE:
                await self._cp_redrive_answer(self.provider_ws, route_recovery_command())
            case CompletionActionEnum.REDRIVE_CANCELLED:
                self._cp_compensate(
                    CompensationEnum.PROVIDER_CANCELLED_RESPONSE,
                    f"redrive={self.debt.cancelled_redrives} pending={self._cp_pending_caller_text()!r}",
                )
                await self._cp_redrive_answer(self.provider_ws, {"type": "response.create"})
            case CompletionActionEnum.TERMINATE:
                self._cp_compensate(CompensationEnum.DEAD_TURN_ESCALATED, "native_reply_terminal_failure")
                await self._cp_recover_unresponsive_session(False)
            case CompletionActionEnum.ESCALATE:
                self._cp_compensate(CompensationEnum.DEAD_TURN_ESCALATED, f"pending={self._cp_pending_caller_text()!r}")
                await self._cp_escalate_unresponsive_session()
            case CompletionActionEnum.REPROMPT:
                pending = self._cp_pending_caller_text()
                self._cp_compensate(CompensationEnum.DEAD_TURN_REPROMPT, f"turn_empty pending={pending!r}")
                await self._cp_redrive_answer(self.provider_ws, dead_turn_recovery_command())
            case CompletionActionEnum.NONE:
                return
            case _:
                raise AssertionError("Unhandled native completion decision")

    def _cp_terminal_reply_delivered(self) -> bool:
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        return bool(
            origin is not None
            and self._cp_response_origin_is_current(origin)
            and not self.debt.continuation_expected
            and not origin.recovery_started
            and not self.turn.release_failed
            and origin.completion_status is CompletionStatusEnum.COMPLETED
            and origin.history is not None
            and not origin.history.interrupted
            and origin.control is not None
            and origin.control.action is ControlAction.END
            and not origin.control.actions
            and not self._cp_owes_callback_question()
            and not self._cp_callback_attempt_needs_reply()
            and (
                self._cp_callback_result_notice is None
                or self._cp_callback_result_notice.delivery is CallbackDeliveryEnum.HEARD
            )
        )

    async def _maybe_idle_reengage(self, elapsed_silence: float, silence_timeout: float) -> None:
        if (
            self._idle_reengaged
            or not self._reflex_session_live
            or self._cp_caller_voice_active
            or self._cp_waiting_for_caller_resolution
        ):
            return
        if self._cp_owns_response_timeout() or (self._cp_turn_settled() and self._cp_terminal_reply_delivered()):
            return
        holding = self._cp_holding
        nudge_at = TIMEOUTS.HOLD_REASSURE_AT if holding else silence_timeout - TIMEOUTS.IDLE_REENGAGE_LEAD
        if nudge_at < TIMEOUTS.IDLE_REENGAGE_MIN_SILENCE or elapsed_silence < nudge_at:
            return
        self._idle_reengaged = True
        if not holding and self._cp_reply_owed():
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
                await self._cp_tick_input_channels()
                await self._cp_tick_caller_turns()
                if self._cp_caller_speaking:
                    continue
                elapsed_silence = self._cp_elapsed_silence()
                silence_timeout = LIMITS.HOLD_SILENCE_TIMEOUT if self._cp_holding else LIMITS.SILENCE_TIMEOUT
                if elapsed_silence >= silence_timeout and not self._cp_reply_owed():
                    await self._cp_speak_farewell()
                    await self._cp_end_for_silence(silence_timeout)
                    break
                await self._maybe_idle_reengage(elapsed_silence, silence_timeout)
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception(f"{self._cp_label} - silence monitor failed")

    async def _cp_speak_farewell(self) -> None:
        if not self._reflex_session_live or (self._cp_turn_settled() and self._cp_terminal_reply_delivered()):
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

    def _cp_is_self_echo(self, transcript: str, provisional: bool) -> bool:
        if self.caller_turn.echo_free_input or not provisional:
            return False
        if is_self_echo(transcript, self._cp_self_speech or self._cp_recent_line()):
            return True
        return any(
            is_self_echo(transcript, spoken) or echoes_our_words(transcript, spoken)
            for spoken in self._cp_reply_references()
        )

    def _cp_reply_references(self) -> list[str]:
        spoken: list[str] = []
        if self._cp_reply_text and self.caller_turn.own_speech_open:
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
    ) -> bool:
        pcm = speech.data
        if self._cp_playback_lock is None:
            self._cp_playback_lock = asyncio.Lock()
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
            if source is HeardSourceEnum.FILLER and text == self._cp_last_filler_line:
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
            playback = SpeechPlayback(
                rate,
                position_offset_ms=offset * 1000 // (rate * PCM16_BYTES_PER_SAMPLE),
                sent_bytes=offset,
                queued_until=self._cp_queued_audio_until(),
                words=speech.words,
            )
            playback.pcm.extend(speech.data[: min(offset, rate * PCM16_BYTES_PER_SAMPLE * MAX_RECOVERY_AUDIO_SECONDS)])
            if origin is not None:
                if self._cp_response_origins is None:
                    self._cp_response_origins = {}
                if resuming:
                    self._cp_response_origins.pop(origin.item_id, None)
                origin.item_id = f"injected_{uuid4().hex}"
                self._cp_response_origins[origin.item_id] = origin
                origin.playback = playback
                origin.recovery_started = False
                origin.completion_status = None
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
                        if self._cp_playback_stopped or playback.confirmed_stop_ms is not None or not current():
                            return False
                        piece = data[start : start + chunk]
                        if not await self._cp_send_audio_chunk(
                            piece, rate, origin.item_id if origin is not None else None
                        ):
                            return False
                        if origin is not None:
                            origin.audio_admitted = True
                        if first_chunk:
                            first_chunk = False
                            if source is HeardSourceEnum.FILLER and text in TOOL_FILLER_LINES:
                                self._cp_last_filler_line = text
                            if current() and not self._cp_playback_stopped:
                                self._cp_record_heard_audio(source)
                        playback.sent(piece, self.clock.now())
                        sent_seconds += len(piece) / (rate * PCM16_BYTES_PER_SAMPLE)
                        if message is not None and origin is not None and origin.history_sequence is None:
                            self._cp_commit_aside(replace(message, content=""), origin)
                        if self._cp_playback_stopped or not current():
                            return False
                        self.clock.hold_audible_until(playback.queued_until, TIMEOUTS.IDLE_ECHO_TAIL)
                        delay = started + sent_seconds - self._cp_playback_lead_seconds - self.clock.now()
                        if delay > 0:
                            await self.clock.wait(delay)
                    return True

                completed = await send(pcm)
                if completed and current():
                    while current() and not self._cp_playback_stopped:
                        remaining = playback.queued_until - self.clock.now()
                        if remaining <= 0:
                            break
                        await self.clock.wait(remaining)
                    if current() and not self._cp_playback_stopped and not self._cp_leg_echo_free_input:
                        if (
                            origin is not None
                            and source is HeardSourceEnum.NOTICE
                            and text == ROUTE_UNAVAILABLE_LINE
                            and self._cp_route_repaired_turn == origin.caller_turn
                        ):
                            self._cp_mark_turn_answered(origin.caller_turn, origin)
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
                if origin is not None:
                    origin.completion_status = (
                        CompletionStatusEnum.COMPLETED if completed else CompletionStatusEnum.CANCELLED
                    )
                if sent_seconds and message is not None and origin is not None:
                    playback.stop(self.clock.now())
                    played_ms = playback.played_ms(self.clock.now())
                    delivered = (
                        playback.sent_bytes == len(speech.data)
                        and played_ms >= len(speech.data) * 1000 // (rate * PCM16_BYTES_PER_SAMPLE)
                        and (completed or not self._cp_leg_echo_free_input or playback.confirmed_stop_ms == played_ms)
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
                if self._cp_injected_playback is playback:
                    if sent_seconds:
                        self._cp_echo_reference = (text, self.clock.now() + SELF_ECHO_TAIL_SECONDS)
                    self._cp_self_speech = None
                    self._cp_injected_playback = None
                    await self._cp_caller_turns_self_speech(False)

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

    async def _cp_request_readback(self, tool_name: str, arguments: dict, missing: tuple[str, ...]) -> None:
        await self._cp_whisper(self.provider_ws, readback_whisper(tool_name, arguments, list(missing)))

    async def _cp_redrive_answer(self, ws: Any, command: dict) -> None:
        provider_ws = self.provider_ws
        if (
            ws is None
            or (provider_ws is not None and ws is not provider_ws)
            or self._cp_call_over
            or self._cp_ending
            or self._cp_caller_voice_active
        ):
            return
        if self.debt.answered_turn == self._cp_caller_turns and not self.debt.continuation_expected:
            self._cp_compensate(
                CompensationEnum.INVARIANT_REMEDY_ON_ANSWERED,
                f"pending={self._cp_pending_caller_text()!r}",
            )
            self.debt.settle()
            return
        with contextlib.suppress(Exception):
            await self._cp_send_provider(ws, command)

    async def _cp_synthesize_reengagement(self, text: str) -> SynthesizedSpeech | None:
        generation = self._cp_playback_generation
        self._cp_speech_in_flight += 1
        try:
            speech = await self._cp_synthesize_line(text, self.assistant_config)
            return speech if generation == self._cp_playback_generation else None
        finally:
            self._cp_speech_in_flight -= 1

    async def _cp_synthesize_line(self, text: str, config: AssistantConfig) -> SynthesizedSpeech | None:
        if not has_speakable_content(text):
            logger.info(f"{self._cp_label} - nothing to say in {text!r}, not synthesized")
            return None
        notice = self._cp_callback_result_notice
        notice_key = self._cp_spoken_line_key(text, config) if notice is not None and text == notice.line else None
        if notice is not None and notice.speech is not None and notice.speech[0] == notice_key:
            self._cp_tape_line(text, notice.speech[1])
            return replace(notice.speech[1])
        key = self._cp_prepared_line_key(text, config)
        if key is not None and (prepared := SPOKEN_LINES.get(key)) is not None:
            self._cp_tape_line(text, prepared)
            return prepared
        short_line = len(text) <= TTS_SHORT_LINE_MAX_CHARS
        usage = BufferedSynthesisUsage()
        try:
            speech = await synthesize_timed_line(
                text,
                config.voice.value,
                config.amplua.value,
                sample_rate=self._cp_audio_rate,
                timeout=TTS_INJECTED_TIMEOUT_SECONDS if short_line else TTS_ANSWER_TIMEOUT_SECONDS,
                usage=usage,
            )
        except Exception:
            logger.exception(f"{self._cp_label} - injected-line synth failed")
            return None
        finally:
            for index, attempt in enumerate(usage.attempts, 1):
                self._cp_record_vendor_cost(
                    CostCategoryEnum.SPEECH_SYNTHESIS,
                    SYNTHESIS_MODEL,
                    {Unit.SYNTHESIS_REQUEST: synthesis_requests(text)},
                    {
                        "attempt": index,
                        "submitted_characters": attempt.submitted_characters,
                        "received_bytes": attempt.received_bytes,
                    },
                    attempt.completed,
                )
        if key is not None:
            SPOKEN_LINES.put(key, speech)
        if notice is not None and notice_key is not None and notice is self._cp_callback_result_notice:
            notice.speech = (notice_key, speech)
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
        playback_generation = self._cp_playback_generation
        pcm = await self._cp_synthesize_reengagement(text)
        if (
            pcm is None
            or generation != self._cp_tool_generation()
            or playback_generation != self._cp_playback_generation
        ):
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
        return (await self._cp_play_injected(text, pcm, turns_before, source, purpose))[1]

    async def _cp_play_injected(
        self,
        text: str,
        pcm: SynthesizedSpeech,
        turns_before: int,
        source: HeardSourceEnum,
        purpose: ResponsePurposeEnum,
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
            played = await self._cp_play_pcm(pcm, self._cp_audio_rate, text, origin, source)
            return origin, played
        finally:
            self._cp_speech_in_flight -= 1

    def _cp_drop_kb_prefetch(self) -> None:
        if self._cp_kb_prefetch is not None and not self._cp_kb_prefetch.task.done():
            self._cp_kb_prefetch.task.cancel()
        self._cp_kb_prefetch = None

    def _cp_adopt_input_knowledge(
        self,
        session: object,
        origin: ReplyRequestOrigin,
        source: tuple[str, int] | None,
        query: str,
        superseded: bool,
    ) -> None:
        if not isinstance(session, CascadeSession) or source is None or source[1] != 0:
            return
        caller_source = None
        if superseded:
            sequence = last_caller_sequence(self.state.messages)
            if (
                sequence is None
                or source != self._cp_caller_transcript.open_source
                or self.state.messages[sequence].content != self._cp_caller_transcript.open_text
            ):
                return
            caller_source = (source[0], sequence)
        prepared = session.take_input_knowledge(source[0], origin, query, superseded)
        if prepared is not None:
            self._cp_drop_kb_prefetch()
            self._cp_kb_prefetch = replace(
                prepared,
                origin=self._cp_reply_request_origin(),
                caller_source=caller_source,
            )

    def _cp_prepare_input_knowledge(
        self,
        session: object,
        transcript: str,
        prepared: KnowledgePrefetch | None,
    ) -> KnowledgePrefetch | None:
        if (
            session is not self.provider_ws
            or self.state.waiting_for_initial_greeting
            or not self._cp_vector_store_id
            or not is_meaningful_transcript(transcript)
        ):
            if prepared is not None:
                prepared.task.cancel()
            return None
        if self.state.messages and self.state.messages[-1].speaker is SpeakerEnum.CALLER:
            transcript = "\n".join(filter(None, (self._cp_caller_question(), transcript)))
        if prepared is not None:
            if prepared.matches(session, self._cp_reply_request_origin(), self._cp_vector_store_id, transcript):
                return prepared
            prepared.task.cancel()
        return self._cp_prepare_knowledge(transcript)

    def _cp_prepare_knowledge(self, query: str) -> KnowledgePrefetch | None:
        store_id = self._cp_vector_store_id
        if not store_id or not query:
            return None
        task = asyncio.create_task(self._cp_search_with_cost(store_id, query))
        self._cp_keep_inference(task)
        return KnowledgePrefetch(self.provider_ws, self._cp_reply_request_origin(), store_id, query, task)

    def _cp_kb_matches(self, prepared: KnowledgePrefetch, query: str) -> bool:
        origin = self._cp_reply_request_origin()
        if prepared.caller_source is not None:
            identity, sequence = prepared.caller_source
            if (
                self._cp_caller_transcript.open_source != (identity, 0)
                or sequence != last_caller_sequence(self.state.messages)
                or not prepared.task.done()
                or prepared.task.cancelled()
                or prepared.task.exception() is not None
            ):
                return False
            origin = replace(origin, caller_turn=prepared.origin.caller_turn)
        return prepared.matches(self.provider_ws, origin, self._cp_vector_store_id, query)

    def _cp_launch_kb_prefetch(self, transcript: str) -> None:
        if self._cp_kb_prefetch is not None and self._cp_kb_matches(self._cp_kb_prefetch, transcript):
            return
        self._cp_drop_kb_prefetch()
        self._cp_kb_prefetch = self._cp_prepare_knowledge(transcript)

    async def _cp_search_with_cost(self, store_id: str, query: str) -> str:
        try:
            found = await get_knowledge_backend().search(store_id, " ".join(query.splitlines()))
        except Exception, asyncio.CancelledError:
            self._cp_record_vendor_cost(
                CostCategoryEnum.KB_RETRIEVAL,
                KNOWLEDGE_SEARCH_MODEL,
                {},
                {"store_id": store_id, "completed": False},
                False,
            )
            raise
        self._cp_record_kb_cost(0, 0)
        return found

    def _cp_record_kb_cost(self, input_tokens: int, output_tokens: int) -> None:
        task = asyncio.create_task(
            CostService.record_chat_completion(
                self.assistant_config.workspace_id,
                self._cp_cost_call_id,
                CostCategoryEnum.KB_RETRIEVAL,
                KNOWLEDGE_SEARCH_MODEL,
                input_tokens,
                output_tokens,
                file_search_requests=1,
            )
        )
        self._cp_track_cost(task)

    async def _cp_kb_snippets(self, query: str) -> str:
        self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.SEARCH_STARTED)
        try:
            return await self._cp_kb_snippets_lookup(query)
        finally:
            self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.SEARCH_DONE)

    async def _cp_kb_snippets_lookup(self, query: str) -> str:
        self._cp_launch_kb_prefetch(query)
        prepared = self._cp_kb_prefetch
        if prepared is None:
            return ""
        try:
            async with asyncio.timeout(KB_SEARCH_DEADLINE):
                found = await asyncio.shield(prepared.task)
            return found if self._cp_kb_prefetch is prepared and self._cp_kb_matches(prepared, query) else ""
        except asyncio.CancelledError:
            if prepared.task.cancelled():
                return ""
            raise
        except TimeoutError:
            logger.warning(f"{self._cp_label} - timed out waiting for prefetched KB search")
            return KB_SEARCH_UNAVAILABLE
        except Exception:
            logger.exception(f"{self._cp_label} - prefetched KB search failed")
            return KB_SEARCH_UNAVAILABLE

    def _cp_side_action_current(self, ws: Any, origin: tuple[int, int]) -> bool:
        return (
            ws is self.provider_ws
            and origin == (self._cp_tool_generation(), self._cp_caller_turns)
            and not self._cp_caller_voice_active
            and not (self.caller_turn.provisional_pending)
            and not self._cp_call_over
            and self._reflex_session_live
        )

    def _cp_forget_callback_request(self) -> None:
        self._cp_callback_request_sequence = None
        self._cp_callback_confirmation_ask = None
        self._cp_callback_readback = None
        if self._cp_callback_attempt is not None:
            self._cp_callback_attempt.awaiting_caller = False

    def _cp_callback_attempt_needs_reply(self) -> bool:
        attempt = self._cp_callback_attempt
        return (
            attempt is not None
            and attempt.awaiting_caller
            and attempt.sequence == last_caller_sequence(self.state.messages)
        )

    async def _cp_resolve_callback(
        self,
        proposed_action: Literal[SideActionEnum.SCHEDULE_CALLBACK, SideActionEnum.CANCEL_CALLBACK],
        answer_pending: bool,
        terminal_action: ControlAction,
        extracted: ExtractedCallback | None,
    ) -> bool:
        origin = (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)
        match proposed_action:
            case SideActionEnum.SCHEDULE_CALLBACK:
                scheduling = True
            case SideActionEnum.CANCEL_CALLBACK:
                scheduling = False
                await self._cp_await_callback_booking()
            case _:
                assert_never(proposed_action)
        booked = self._cp_callback_result_notice
        request = self._cp_callback_request_sequence

        def current() -> bool:
            return self._cp_side_action_current(origin[0], origin[1:])

        if not current():
            return False
        caller_sequence = last_caller_sequence(self.state.messages)
        if caller_sequence is None or (
            self._cp_callback_attempt is not None and self._cp_callback_attempt.sequence == caller_sequence
        ):
            return False
        transcript = tuple(self.state.messages[: caller_sequence + 1] if scheduling else self.state.messages)
        speech = callback_transcript(transcript)
        if extracted is not None and not callback_output_valid(extracted, speech):
            extracted = None
        if extracted is not None and extracted.request_state is CallbackRequestEnum.WITHDRAWN:
            first = self._cp_first_withdrawal_sequence(booked, caller_sequence)
            if not self._cp_withdrawal_applies(extracted, speech, first):
                return False
        elif not scheduling and booked is None and request is None:
            return False
        if scheduling:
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
                return await self._cp_callback_notice(
                    CALLBACK_INELIGIBLE_LINE,
                    CALLBACK_INELIGIBLE_WHISPER,
                    answer_pending,
                )
        attempt = self._cp_callback_attempt = CallbackAttempt(proposed_action, caller_sequence, False)
        if not current() or (not scheduling and request != self._cp_callback_request_sequence):
            return False
        if booked is not self._cp_callback_result_notice:
            notice = self._cp_callback_result_notice
            return scheduling and notice is not None and await self._cp_deliver_callback_result(notice, answer_pending)
        if extracted is None:
            if not scheduling:
                return booked is not None and await self._cp_play_reengagement(
                    CALLBACK_CANCEL_FAILED_LINE,
                    HeardSourceEnum.NOTICE,
                    ResponsePurposeEnum.CONTROL,
                )
            logger.info(f"{self._cp_label} - callback extraction unusable; request kept, no booking change")
            moving = self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is not None
            retry = terminal_action is ControlAction.STAY and not answer_pending
            line = CALLBACK_MOVE_UNVERIFIED_LINE if moving else CALLBACK_UNVERIFIED_LINE
            if retry:
                line = CALLBACK_MOVE_RETRY_LINE if moving else CALLBACK_RETRY_LINE
            spoken = await self._cp_callback_notice(
                line,
                CALLBACK_MOVE_TIME_WHISPER if moving else CALLBACK_UNVERIFIED_WHISPER,
                answer_pending,
            )
            if (
                retry
                and spoken
                and current()
                and self._cp_callback_attempt is attempt
                and self._cp_callback_result_notice is booked
            ):
                attempt.awaiting_caller = True
            return False
        if extracted.request_state in (CallbackRequestEnum.ABSENT, CallbackRequestEnum.WITHDRAWN):
            if scheduling:
                logger.info(
                    f"{self._cp_label} - schedule_callback resolved as {extracted.request_state}; nothing to book"
                )
                self._cp_forget_callback_request()
            if extracted.request_state is CallbackRequestEnum.ABSENT or (scheduling and booked is not None):
                return False
            if booked is None:
                self._cp_forget_callback_request()
                return await self._cp_callback_notice(
                    CALLBACK_WITHDRAWN_LINE,
                    CALLBACK_WITHDRAWN_WHISPER,
                    answer_pending,
                )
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
            return await self._cp_callback_notice(
                self._cp_spoken_line(SpokenLineEnum.CALLBACK_CANCELLED),
                CALLBACK_CANCELLED_WHISPER,
                answer_pending,
            )
        if not scheduling:
            if booked is not None:
                return False
            async with db_context() as db:
                allowed, _ = await can_workspace_make_calls(db, self.assistant_config.workspace_id)
            if not current():
                return False
            if not allowed:
                self._cp_callback_ineligible = True
                return await self._cp_callback_notice(
                    CALLBACK_INELIGIBLE_LINE,
                    CALLBACK_INELIGIBLE_WHISPER,
                    answer_pending,
                )
        return await self._cp_settle_callback_terms(extracted, transcript, answer_pending, origin, attempt)

    async def _cp_settle_callback_terms(
        self,
        extracted: ExtractedCallback,
        transcript: Sequence[MessageInput],
        answer_pending: bool,
        authority: tuple[Any, int, int],
        attempt: CallbackAttempt,
    ) -> bool:
        attempt.action = SideActionEnum.SCHEDULE_CALLBACK
        if extracted.request_state is CallbackRequestEnum.ACTIVE:
            self._cp_callback_readback = None
        terms = self._cp_callback_terms(extracted)
        readback = self._cp_confirmed_callback_readback(extracted, transcript, terms)
        if readback is not None:
            terms = readback.terms
        match terms:
            case CallbackGapEnum.NO_TIME:
                attempt.awaiting_caller = True
                booked = self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is not None
                return await self._cp_callback_notice(
                    CALLBACK_TIME_LINE,
                    CALLBACK_MOVE_TIME_WHISPER if booked else CALLBACK_FAILED_WHISPER,
                    answer_pending,
                )
            case CallbackGapEnum.NO_NUMBER:
                attempt.awaiting_caller = True
                repeat_line = self._cp_spoken_line(
                    SpokenLineEnum.CALLBACK_NUMBER_REPEAT_DTMF
                    if self._cp_supports_dtmf
                    else SpokenLineEnum.CALLBACK_NUMBER_REPEAT
                )
                booked = self._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is not None
                return await self._cp_callback_notice(
                    repeat_line,
                    CALLBACK_MOVE_TIME_WHISPER if booked else CALLBACK_FAILED_WHISPER,
                    answer_pending,
                )
        committed_key = terms.committed_key
        notice = self._cp_callback_result_notice
        if notice is not None and notice.receipt == committed_key:
            sequence = attempt.sequence
            if (
                sequence is not None
                and extracted.request_state is CallbackRequestEnum.ACTIVE
                and self._cp_callback_consent_sequence(extracted, transcript) == sequence
                and notice.caller_source != (sequence, transcript[sequence].content)
            ):
                notice.caller_source = (sequence, transcript[sequence].content)
                if notice.delivery is not CallbackDeliveryEnum.HEARD:
                    return False
                notice.line = (
                    f"Да, перезвоним {callback_readback_time(notice.terms)}."
                    if notice.terms.callback_dt > utcnow()
                    else "Заявка на перезвон уже принята."
                )
                notice.delivery = CallbackDeliveryEnum.PENDING
                return await self._cp_deliver_callback_result(notice, answer_pending)
            return False
        if readback is None:
            cited = self._cp_callback_consent_sequence(extracted, transcript)
            retained = self._cp_callback_readback_before(transcript, cited)
            started = self._cp_conversation_context().caller_started_at.get(cited)
            delivered = self._cp_readback_delivered_at(retained.after_sequence) if retained is not None else None
            if (
                retained is not None
                and extracted.request_state is CallbackRequestEnum.CONFIRMED
                and retained.terms.committed_key == committed_key
                and cited is not None
                and cited > retained.after_sequence
                and started is not None
                and delivered is not None
                and started < delivered
            ):
                attempt.awaiting_caller = True
                return True
            self._cp_callback_readback = None
            self._cp_compensate(CompensationEnum.CALLBACK_READBACK_REQUIRED, f"turn={self._cp_caller_turns}")
            self._cp_note_callback_confirmation_owed(terms, extracted)
            return False
        notes = extracted.notes or readback.notes
        booking = self._cp_admit_callback(terms, notes, authority)
        try:
            outcome = await asyncio.shield(booking.task)
        finally:
            booking.response_authority = None
        match outcome:
            case CallbackBookingEnum.SKIPPED:
                return False
            case CallbackBookingEnum.FAILED:
                if not self._cp_side_action_current(authority[0], authority[1:]):
                    return False
                return await self._cp_callback_notice(
                    CALLBACK_UNAVAILABLE_LINE,
                    CALLBACK_FAILED_WHISPER,
                    answer_pending,
                )
            case CallbackBookingEnum.BOOKED:
                pass
            case _ as unreachable:
                assert_never(unreachable)
        if not self._cp_side_action_current(authority[0], authority[1:]):
            return False
        notice = self._cp_callback_result_notice
        if notice is None or notice.receipt != committed_key:
            return False
        return await self._cp_deliver_callback_result(notice, answer_pending)

    async def _cp_deliver_callback_result(self, notice: CallbackResultNotice, answer_pending: bool) -> bool:
        ws = self.provider_ws
        origin = (self._cp_tool_generation(), self._cp_caller_turns)
        playback_generation = self._cp_playback_generation
        while (
            notice is self._cp_callback_result_notice
            and notice.delivery in (CallbackDeliveryEnum.PENDING, CallbackDeliveryEnum.FAILED)
            and self._cp_side_action_current(ws, origin)
            and playback_generation == self._cp_playback_generation
            and not self._cp_waiting_for_caller_resolution
        ):
            if notice.delivery is CallbackDeliveryEnum.FAILED and not self.debt.take_remedy():
                return False
            notice.delivery = CallbackDeliveryEnum.PLAYING
            try:
                spoken = await self._cp_callback_notice(
                    notice.line,
                    notice.whisper,
                    answer_pending
                    or self._cp_deferred_callback_notice_now() is not None
                    or self._cp_owes_callback_question(),
                )
                if spoken:
                    notice.delivery = CallbackDeliveryEnum.HEARD
                    return True
            finally:
                if notice.delivery is CallbackDeliveryEnum.PLAYING:
                    notice.delivery = CallbackDeliveryEnum.FAILED
        return False

    def _cp_dictated_callback_number(self, spoken: str | None) -> str | None:
        number = extracted_callback_number(spoken)
        if number is None:
            return None
        said = [m.content for m in self.state.messages if m.speaker is SpeakerEnum.CALLER]
        if digits_the_caller_said(number, said):
            return number
        logger.warning(f"{self._cp_label} - callback number {number} was never spoken aloud in this call — refusing it")
        return None

    async def _cp_callback_notice(self, line: str, whisper: str, answer_pending: bool) -> bool:
        origin = self._cp_reply_request_origin()
        notice = self._cp_callback_result_notice
        spoken = await self._cp_play_reengagement(line, HeardSourceEnum.NOTICE, ResponsePurposeEnum.CONTROL)
        if origin != self._cp_reply_request_origin() or (
            notice is not None and notice is not self._cp_callback_result_notice
        ):
            return spoken
        if spoken and not answer_pending:
            self._cp_mark_turn_answered(origin.caller_turn, None)
        if not spoken:
            line = {
                CALLBACK_RETRY_LINE: CALLBACK_UNVERIFIED_LINE,
                CALLBACK_MOVE_RETRY_LINE: CALLBACK_MOVE_UNVERIFIED_LINE,
            }.get(line, line)
        notice = self._cp_callback_result_notice
        if spoken:
            told = CALLBACK_TOLD_SUFFIX
        elif notice is not None and notice.delivery is not CallbackDeliveryEnum.HEARD:
            if notice.line != line:
                notice.followup = DeferredCallbackNotice(origin, line, whisper, answer_pending)
            told = CALLBACK_PENDING_SUFFIX
        else:
            told = CALLBACK_NOT_TOLD_SUFFIX.format(line=line)
        await self._cp_whisper(self.provider_ws, f"{whisper}{told}")
        return spoken

    def _cp_deferred_callback_notice_now(self) -> DeferredCallbackNotice | None:
        notice = self._cp_callback_result_notice
        if (
            notice is not None
            and notice.followup is not None
            and notice.followup.origin == self._cp_reply_request_origin()
        ):
            return notice.followup
        return None

    def _cp_note_callback_request(self, actions: list[SideActionEnum]) -> None:
        if SideActionEnum.SCHEDULE_CALLBACK in actions and self._cp_callback_request_sequence is None:
            self._cp_callback_request_sequence = last_caller_sequence(self.state.messages)

    def _cp_callback_terms(self, extracted: ExtractedCallback) -> CallbackTerms | CallbackGapEnum:
        callback_dt = parse_local_future_iso(extracted.datetime_iso, CONFIG.TIMEZONE)
        asap = extracted.datetime_iso is None and extracted.asap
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
                booked = self._cp_callback_result_notice
                target_number = booked.terms.target_number if booked is not None else None
            case _:
                assert_never(extracted.destination)
        if extracted.destination is CallbackDestinationEnum.ALTERNATE and target_number is None:
            return CallbackGapEnum.NO_NUMBER
        when = CALLBACK_ASAP_KEY if asap else callback_dt.isoformat()
        return CallbackTerms(callback_dt, asap, target_number, f"{when}|{target_number or ''}")

    def _cp_admit_callback(
        self,
        terms: CallbackTerms,
        notes: str | None,
        authority: tuple[Any, int, int] | None,
    ) -> CallbackBooking:
        admitted_sequence = last_caller_sequence(self.state.messages)
        caller_source = (
            (admitted_sequence, self.state.messages[admitted_sequence].content)
            if admitted_sequence is not None
            else None
        )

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
                attempt = self._cp_callback_attempt
                if attempt is not None and attempt.sequence == admitted_sequence:
                    attempt.awaiting_caller = False
                self._cp_cancelled_callback = None
                local_dt = terms.callback_dt.astimezone(ZoneInfo(CONFIG.TIMEZONE))
                when = f"{local_dt:%d.%m в %H:%M}" + (f", номер {terms.target_number}" if terms.target_number else "")
                self._cp_callback_result_notice = CallbackResultNotice(
                    terms,
                    caller_source,
                    callback_scheduled_line(
                        local_dt,
                        datetime.now(local_dt.tzinfo),
                        terms.target_number is not None,
                        moving,
                    ),
                    CALLBACK_DONE_WHISPER.format(when=when),
                    CallbackDeliveryEnum.PENDING,
                )
                return CallbackBookingEnum.BOOKED

        booking = self._cp_callback_booking = CallbackBooking(asyncio.create_task(book()), authority)
        return booking

    async def _cp_await_callback_booking(self) -> None:
        booking = self._cp_callback_booking
        if booking is not None and not booking.task.done():
            await asyncio.wait({booking.task})

    def _cp_callback_booking_in_flight(self) -> bool:
        booking = self._cp_callback_booking
        return booking is not None and not booking.task.done()

    def _cp_first_withdrawal_sequence(self, booked: CallbackResultNotice | None, caller_sequence: int) -> int:
        if booked is None:
            request = self._cp_callback_request_sequence
            return caller_sequence if request is None else request
        if booked.caller_source is None:
            return caller_sequence
        sequence, content = booked.caller_source
        if self.state.messages[sequence].content != content:
            return sequence
        return sequence + 1

    def _cp_withdrawal_applies(
        self,
        extracted: ExtractedCallback,
        transcript: Sequence[MessageInput],
        first: int,
    ) -> bool:
        if extracted.request_state is not CallbackRequestEnum.WITHDRAWN or extracted.request_turn is None:
            return False
        withdrawal = transcript[extracted.request_turn]
        return any(self.state.messages[i] is withdrawal for i in range(first, len(self.state.messages)))

    async def _cp_drop_booked_callback(self, booked: CallbackResultNotice, turn: int) -> CallbackCancelEnum:
        if self._cp_callback_lock is None:
            self._cp_callback_lock = asyncio.Lock()
        caller_source = booked.caller_source
        async with self._cp_callback_lock:
            if booked is not self._cp_callback_result_notice or booked.caller_source != caller_source:
                return CallbackCancelEnum.SKIPPED
            self._cp_callback_attempt = CallbackAttempt(
                SideActionEnum.CANCEL_CALLBACK,
                last_caller_sequence(self.state.messages),
                False,
            )
            if not await self._cp_drop_callback():
                return CallbackCancelEnum.FAILED
            self._cp_callback_result_notice = None
            self._cp_cancelled_callback = booked.receipt
            self._cp_forget_callback_request()
            self._cp_compensate(CompensationEnum.CALLBACK_CANCELLED, f"turn={turn}")
            return CallbackCancelEnum.CANCELLED

    async def _cp_reconcile_withdrawal_at_hangup(self, booked: CallbackResultNotice) -> bool:
        caller_sequence = last_caller_sequence(self.state.messages)
        if caller_sequence is None:
            return False
        caller_source = booked.caller_source
        first = self._cp_first_withdrawal_sequence(booked, caller_sequence)
        if caller_sequence < first:
            return False
        transcript = callback_transcript(self.state.messages)
        extracted = None
        for origin in reversed(tuple((self._cp_response_origins or {}).values())):
            if origin.purpose is not ResponsePurposeEnum.ANSWER or (
                origin.generation,
                origin.caller_turn,
            ) != (self._cp_tool_generation(), self._cp_caller_turns):
                continue
            if (
                caller_sequence is not None
                and origin.caller_source == (caller_sequence, self.state.messages[caller_sequence].content)
                and origin.completion_status in (CompletionStatusEnum.COMPLETED, CompletionStatusEnum.FAILED)
                and origin.control is not None
                and any(
                    action in (SideActionEnum.SCHEDULE_CALLBACK, SideActionEnum.CANCEL_CALLBACK)
                    for action in origin.control.actions
                )
                and (proposed := origin.control.callback) is not None
                and callback_output_valid(proposed, transcript)
            ):
                extracted = proposed
            break
        if extracted is None:
            extracted = await self._cp_extract_callback_time(transcript)
        if (
            extracted is None
            or booked.caller_source != caller_source
            or not self._cp_withdrawal_applies(extracted, transcript, first)
        ):
            return False
        if await self._cp_drop_booked_callback(booked, self._cp_caller_turns) is not CallbackCancelEnum.CANCELLED:
            return False
        logger.info(f"{self._cp_label} - the caller withdrew the callback before hanging up → row dropped")
        return True

    async def _cp_commit_consented_callback(self) -> bool:
        await self._cp_await_callback_booking()
        booked = self._cp_callback_result_notice
        if booked is not None:
            await self._cp_reconcile_withdrawal_at_hangup(booked)
            return False
        attempt = self._cp_callback_attempt
        if attempt is not None and attempt.sequence == last_caller_sequence(self.state.messages):
            return False
        readback = self._cp_current_callback_readback()
        if (
            self._cp_callback_request_sequence is None
            or self._side_action_value(SideActionEnum.OPT_OUT) is not None
            or self._cp_callback_ineligible
            or readback is None
        ):
            return False
        caller_sequence = last_caller_sequence(self.state.messages)
        if caller_sequence is None or caller_sequence <= readback.after_sequence:
            return False
        snapshot = tuple(self.state.messages)
        consent_boundary = len(snapshot)
        extracted = None
        origins = tuple((self._cp_response_origins or {}).values())
        for origin in reversed(origins):
            if (
                origin.purpose is not ResponsePurposeEnum.ANSWER
                or (origin.generation, origin.caller_turn) != (self._cp_tool_generation(), self._cp_caller_turns)
                or origin.completion_status not in (CompletionStatusEnum.COMPLETED, CompletionStatusEnum.FAILED)
                or origin.control is None
                or origin.control.failed
                or origin.caller_source is None
            ):
                continue
            if SideActionEnum.SCHEDULE_CALLBACK in origin.control.actions:
                if origin.caller_source != (caller_sequence, snapshot[caller_sequence].content):
                    break
                proposed = origin.control.callback
                transcript = callback_transcript(snapshot)
                if (
                    proposed is None
                    or not callback_output_valid(proposed, transcript)
                    or self._cp_confirmed_callback_readback(proposed, snapshot, self._cp_callback_terms(proposed))
                    is None
                ):
                    return False
                if transcript[proposed.request_turn] is snapshot[caller_sequence]:
                    extracted = proposed
                    break
            start = 0
            for previous in reversed(origins):
                if previous.caller_turn < origin.caller_turn and previous.caller_source is not None:
                    sequence, content = previous.caller_source
                    start = sequence
                    if sequence < len(snapshot) and snapshot[sequence].content == content:
                        start += 1
                    break
            consent_boundary = min(start, origin.caller_source[0])
            break
        if not any(
            message.speaker is SpeakerEnum.CALLER
            for message in snapshot[readback.after_sequence + 1 : consent_boundary]
        ):
            return False
        if extracted is None:
            extracted = await self._cp_extract_callback_time(snapshot)
        readback = (
            self._cp_confirmed_callback_readback(extracted, snapshot, self._cp_callback_terms(extracted))
            if extracted is not None
            else None
        )
        if readback is None:
            return False
        consent = callback_transcript(snapshot)[extracted.request_turn]
        if not any(message is consent for message in snapshot[:consent_boundary]):
            return False
        async with db_context() as db:
            allowed, reason = await can_workspace_make_calls(db, self.assistant_config.workspace_id)
        if not allowed:
            logger.info(f"{self._cp_label} - confirmed callback not booked, workspace cannot place calls: {reason}")
            self._cp_callback_ineligible = True
            return False
        booking = self._cp_admit_callback(readback.terms, extracted.notes or readback.notes, None)
        outcome = await asyncio.shield(booking.task)
        if outcome is not CallbackBookingEnum.BOOKED:
            return False
        self._cp_compensate(CompensationEnum.CALLBACK_BOOKED_ON_HANGUP, f"turn={self._cp_caller_turns}")
        return True

    async def _cp_settle_consented_callback(self) -> None:
        try:
            await self._cp_await_tail()
            await self._cp_commit_consented_callback()
        except Exception:
            logger.exception(f"{self._cp_label} - consented callback could not be settled at hang-up")

    def _cp_current_callback_readback(self) -> CallbackReadback | None:
        readback = self._cp_callback_readback
        if readback is None or not 0 <= readback.after_sequence < len(self.state.messages):
            return None
        row = self.state.messages[readback.after_sequence]
        if row.speaker is not SpeakerEnum.ASSISTANT or row.interrupted or row.content != readback.line:
            return None
        return readback

    def _cp_callback_readback_before(
        self,
        messages: Sequence[MessageInput],
        sequence: int | None,
    ) -> CallbackReadback | None:
        readback = self._cp_current_callback_readback()
        if readback is None or sequence is None or sequence <= readback.after_sequence:
            return None
        for index in range(sequence - 1, readback.after_sequence, -1):
            row = messages[index]
            if row.speaker is not SpeakerEnum.ASSISTANT or row.kind is not MessageKindEnum.SPEECH:
                continue
            if (
                row.interrupted
                or row is not self.state.messages[index]
                or row.content != readback.line
                or self._cp_readback_delivered_at(readback.after_sequence) is None
            ):
                return None
            return replace(readback, after_sequence=index, line=row.content)
        return readback

    def _cp_confirmed_callback_readback(
        self,
        extracted: ExtractedCallback,
        messages: Sequence[MessageInput],
        terms: CallbackTerms | CallbackGapEnum,
    ) -> CallbackReadback | None:
        if extracted.request_state is not CallbackRequestEnum.CONFIRMED or not isinstance(terms, CallbackTerms):
            return None
        sequence = self._cp_callback_consent_sequence(extracted, messages)
        readback = self._cp_callback_readback_before(messages, sequence)
        if (
            readback is None
            or terms.committed_key != readback.terms.committed_key
            or not self._cp_caller_after_readback(readback, sequence)
            or readback.terms.callback_dt <= utcnow()
        ):
            return None
        first_reply = None
        in_reply = True
        timed_assent = False
        for index in range(readback.after_sequence + 1, len(messages)):
            row = messages[index]
            if row.kind is not MessageKindEnum.SPEECH or not is_meaningful_transcript(row.content):
                continue
            if row.speaker is not SpeakerEnum.CALLER:
                in_reply = False
                continue
            if in_reply and timed_assent:
                return None
            if first_reply is None:
                first_reply = index
            opening = re.match(r"\W*(нет|не|пожалуйста|мне|нам)\b", row.content, re.IGNORECASE)
            if opening is None or not self._cp_caller_after_readback(readback, index):
                continue
            words = spoken_tokens(row.content)
            if "не" in words:
                command = [w for w in words if w not in {"нет", "пожалуйста", "мне", "нам"}]
                match command:
                    case ["не", ("звоните" | "перезвоните" | "перезванивайте")]:
                        return None
                    case ["не", ("надо" | "нужно"), ("звонить" | "перезванивать")]:
                        return None
            if not in_reply:
                continue
            if words == ["нет"]:
                return None
            if words[0] != "нет" or not any(w.isdecimal() for w in words):
                continue
            if first_reply != index or index != sequence or terms.asap:
                return None
            assent = re.fullmatch(
                r"\s*(?:нет\s+(?:возражений|проблем)[\s,.!…–—-]+)+(?:пере)?звоните\s+в\s+([\w\s]+?)[\s.!…]*",
                row.content,
                re.IGNORECASE,
            )
            if assent is None:
                return None
            local = terms.callback_dt.astimezone(ZoneInfo(CONFIG.TIMEZONE))
            hour = spoken_tokens(assent[1])
            if local.minute or (hour != [str(local.hour)] and not (local.hour > 12 and hour == [str(local.hour - 12)])):
                return None
            timed_assent = True
        return readback

    def _cp_callback_consent_sequence(
        self,
        extracted: ExtractedCallback,
        messages: Sequence[MessageInput],
    ) -> int | None:
        transcript = callback_transcript(messages)
        if extracted.request_turn is None or not 0 <= extracted.request_turn < len(transcript):
            return None
        consent = transcript[extracted.request_turn]
        return next((index for index, message in enumerate(messages) if message is consent), None)

    def _cp_caller_after_readback(self, readback: CallbackReadback, sequence: int | None) -> bool:
        started_at = self._cp_conversation_context().caller_started_at.get(sequence)
        delivered_at = self._cp_readback_delivered_at(readback.after_sequence)
        return (
            sequence is not None
            and sequence > readback.after_sequence
            and started_at is not None
            and delivered_at is not None
            and started_at >= delivered_at
        )

    def _cp_note_callback_confirmation_owed(self, terms: CallbackTerms, extracted: ExtractedCallback) -> None:
        request = self._cp_callback_request_sequence
        readback = self._cp_current_callback_readback()
        if (
            request is None
            or self._cp_caller_intent is CallerIntentEnum.HOLD
            or (readback is not None and readback.terms.committed_key == terms.committed_key)
        ):
            return
        spoken = {"datetime": callback_readback_time(terms)}
        if terms.target_number is not None:
            spoken["phone"] = dictated_form(extracted.phone, terms.target_number)
        self._cp_callback_confirmation_ask = CallbackConfirmationAsk(
            self._cp_caller_turns,
            request,
            terms,
            extracted.notes,
            spoken,
        )

    async def _cp_ask_owed_callback_confirmation(self, caller_turn: int) -> bool:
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
            if self._cp_caller_intent is not CallerIntentEnum.QUESTION:
                self._cp_mark_turn_answered(caller_turn, None)
            await self._cp_whisper(ws, f"{pending} Собеседнику уже задан вопрос: «{adopted.line}». {rest}")
            return True
        if self._cp_callback_ask_redriven is ask:
            return False
        self._cp_compensate(CompensationEnum.CALLBACK_CONFIRMATION_REQUESTED, f"turn={caller_turn}")
        logger.info(f"{self._cp_label} - callback terms need confirmation; asking the caller")
        authority = (self._cp_tool_generation(), caller_turn)
        playback_generation = self._cp_playback_generation
        line = callback_confirmation_line(ask.spoken, moving)
        speech = await self._cp_synthesize_reengagement(line)
        if not self._cp_side_action_current(ws, authority) or playback_generation != self._cp_playback_generation:
            return False
        if speech is not None:
            quiet = await self._cp_floor_stayed_ours(
                caller_turn,
                self._cp_orphan_until,
                True,
                max(0.0, -self._cp_elapsed_silence()),
            )
            if (
                not quiet
                or not self._cp_side_action_current(ws, authority)
                or playback_generation != self._cp_playback_generation
            ):
                return False
            origin, _ = await self._cp_play_injected(
                line,
                speech,
                caller_turn,
                HeardSourceEnum.NOTICE,
                ResponsePurposeEnum.CONTROL,
            )
            if origin is not None and origin.history_sequence is not None and origin.playback is not None:
                self._cp_callback_readback = CallbackReadback(ask.terms, ask.notes, origin.history_sequence, line)
            delivered = self._cp_current_callback_readback() is not None
            if delivered:
                self._cp_callback_confirmation_ask = None
            if not self._cp_side_action_current(ws, authority) or playback_generation != self._cp_playback_generation:
                return delivered
            if delivered:
                if self._cp_caller_intent is not CallerIntentEnum.QUESTION:
                    self._cp_mark_turn_answered(caller_turn, None)
                self.debt.continuation_expected = False
                await self._cp_whisper(ws, f"{pending} Собеседнику уже задан вопрос: «{line}». {rest}")
                return True
        notice = self._cp_callback_result_notice
        if notice is not None and notice.delivery is not CallbackDeliveryEnum.HEARD:
            await self._cp_whisper(ws, f"{pending}{CALLBACK_PENDING_SUFFIX}")
            command = control_reply_command()
        else:
            self._cp_callback_ask_redriven = ask
            await self._cp_whisper(ws, f"{pending}{CALLBACK_READBACK_RECOVERY_SUFFIX.format(line=line)}")
            command = {"type": "response.create", "response": {"tool_choice": "none", "control_line": line}}
        self.debt.continuation_expected = True
        self._cp_owe_the_caller()
        await self._cp_redrive_answer(ws, command)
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
            playback = next(
                (origin.playback for origin in self._cp_playback_origins() if origin.history_sequence == index), None
            )
            return (
                CallbackReadback(ask.terms, ask.notes, index, row.content) if exact and playback is not None else None
            )
        return None

    def _side_action_committed(self, action: SideActionEnum, value: str) -> bool:
        return self._completed_side_actions.get(action) == value

    def _side_action_value(self, action: SideActionEnum) -> str | None:
        return self._completed_side_actions.get(action)

    @property
    def _completed_side_actions(self) -> dict[SideActionEnum, str]:
        return {
            action: value
            for action, value in (
                (
                    SideActionEnum.SCHEDULE_CALLBACK,
                    self._cp_callback_result_notice.receipt if self._cp_callback_result_notice else None,
                ),
                (SideActionEnum.CANCEL_CALLBACK, self._cp_cancelled_callback),
                (SideActionEnum.OPT_OUT, self._cp_opted_out),
            )
            if value is not None
        }

    async def _cp_extract_callback_time(self, messages: Sequence[MessageInput]) -> ExtractedCallback | None:
        transcript = callback_transcript(messages)
        prompt = callback_prompt(transcript)
        if len(prompt.encode()) > LIMITS.CALLBACK_EXTRACT_BYTES:
            logger.warning(f"{self._cp_label} - callback context exceeds its bound; extraction withheld")
            return None
        attempts: list[RequestUsage | None] = []

        class CallbackUsageModel(WrapperModel):
            async def request(
                self,
                messages: list[ModelMessage],
                model_settings: ModelSettings | None,
                model_request_parameters: ModelRequestParameters,
            ) -> ModelResponse:
                index = len(attempts)
                attempts.append(None)
                response = await self.wrapped.request(messages, model_settings, model_request_parameters)
                attempts[index] = response.usage
                return response

        try:
            async with asyncio.timeout(CALLBACK_EXTRACT_DEADLINE):
                result = await callback_extract_agent.run(
                    prompt,
                    deps=CallbackDeps(current_time=current_business_time(), transcript=transcript),
                    model=CallbackUsageModel(callback_extract_agent.model),
                )
        except Exception:
            logger.exception(f"{self._cp_label} - callback time extraction failed")
            return None
        finally:
            for index, usage in enumerate(attempts, 1):
                if usage is not None and (usage.input_tokens or usage.output_tokens):
                    self._cp_record_chat_cost(
                        CostCategoryEnum.TIME_PARSING,
                        CALLBACK_MODEL,
                        RunUsage(
                            requests=1,
                            input_tokens=usage.input_tokens,
                            output_tokens=usage.output_tokens,
                            cache_read_tokens=usage.cache_read_tokens,
                        ),
                    )
                else:
                    self._cp_record_vendor_cost(
                        CostCategoryEnum.TIME_PARSING,
                        CALLBACK_MODEL,
                        {},
                        {"attempt": index},
                        False,
                    )
        return result.output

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
        if not self.assistant_config.teammates:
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
        self._control_task = self._start_control(messages)
        self._cp_control_turn = self._cp_caller_turns

    def _start_control(self, messages: list[MessageInput]) -> asyncio.Task[ControlOutcome]:
        context = (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)
        return asyncio.create_task(self._run_control(messages, context))

    async def _run_control(
        self,
        messages: list[MessageInput],
        context: tuple[Any, int, int],
    ) -> ControlOutcome:
        waiter = asyncio.current_task()

        def is_current() -> bool:
            return (
                not waiter.cancelling()
                and not self._cp_call_over
                and self._reflex_session_live
                and context == (self.provider_ws, self._cp_tool_generation(), self._cp_caller_turns)
            )

        classify = asyncio.create_task(self._cp_classify(messages, is_current))
        self._cp_keep_inference(classify)
        outcome = await asyncio.shield(classify)
        if is_current():
            self._cp_note_control_health(outcome)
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
            logger.warning(f"{self._cp_label} - admitted inference failed", exc_info=error)

    async def _cp_classify(self, messages: list[MessageInput], is_current: Callable[[], bool]) -> ControlOutcome:
        if not is_current():
            return ControlOutcome(ControlAction.STAY, None, None)
        scope = covered_zone(self.assistant_config.specialty, self.assistant_config.description)
        outcome = await decide_route(
            messages,
            self._cp_available_teammates(),
            self.assistant_config.name,
            scope,
            is_current,
        )
        attempts = [(outcome.fallback_model or TEAM_MODEL, outcome.usage)]
        if outcome.fallback_model:
            attempts.insert(0, (TEAM_MODEL, outcome.primary_usage))
        for model, usage in attempts:
            if usage is not None:
                self._cp_record_chat_cost(CostCategoryEnum.CONTROL_PLANE, model, usage)
            elif outcome.failed or outcome.fallback_model:
                self._cp_record_vendor_cost(CostCategoryEnum.CONTROL_PLANE, model, {}, {}, False)
        return outcome

    def _cp_available_teammates(self) -> list[TeammateRef]:
        return self.assistant_config.teammates if self.transfer_count < LIMITS.MAX_TRANSFERS_PER_CALL else []

    def _cp_note_control_health(self, outcome: ControlOutcome) -> None:
        if not outcome.failed:
            self._cp_control_failures = 0
            return
        self._cp_control_failures += 1
        if self._cp_control_failures == CONTROL_OUTAGE_THRESHOLD:
            self._cp_compensate(CompensationEnum.CONTROL_PLANE_OUTAGE, f"consecutive={self._cp_control_failures}")
            logger.error(
                f"{self._cp_label} - control plane has failed {self._cp_control_failures} turns running: "
                "this call can no longer select a specialist"
            )

    def _cancel_pending_control(self) -> None:
        if self._control_task is not None and not self._control_task.done():
            self._control_task.cancel()
        self._control_task = None

    def _cp_reset_pending_control(self) -> None:
        self._cancel_pending_control()
        self._cp_settled_tool_generation = self._cp_tool_generation()
        self._routed_this_utterance = False

    def _cp_spawn_control_tail(
        self,
        produced: bool,
        verdict: TurnVerdictEnum,
        response_text: str,
    ) -> None:
        origin = (self._cp_response_origins or {}).get(self._cp_active_response_id)
        if self._cp_tail_lock is None:
            self._cp_tail_lock = asyncio.Lock()
        self._cp_tail_task = asyncio.create_task(
            self._cp_run_control_tail(
                self._cp_caller_turns,
                produced,
                verdict,
                response_text,
                origin,
                self._cp_tool_generation(),
                self.provider_ws,
            )
        )

    async def _cp_run_control_tail(
        self,
        caller_turn: int,
        produced: bool,
        verdict: TurnVerdictEnum,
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
                await self._cp_apply_control_tail(produced, verdict, response_text, origin)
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

    def _cp_owe_the_caller(self) -> None:
        self.debt.owe_caller(self.clock.now())

    async def _cp_tick_response_debt(self) -> None:
        try:
            await self._cp_settle_response_debt()
        except Exception:
            logger.exception(f"{self._cp_label} - response-debt tick failed")

    async def _cp_tick_input_channels(self) -> None:
        return

    def _cp_debt_state(self, ctx: TickContext, owed_since: float) -> str:
        fields = {
            "quiet_ms": int((ctx.now - quiet_since(owed_since, ctx)) * 1000),
            "owed_ms": int((ctx.now - owed_since) * 1000),
            "after": self.turn.last_provider_event_kind or "none",
            "in_flight": self.turn.response_in_flight,
            "tool": ctx.tool_in_flight,
            **self.debt.snapshot(),
        }
        return " ".join(f"{key}={value}" for key, value in fields.items())

    def _cp_owns_response_timeout(self) -> bool:
        booking = self._cp_callback_booking
        return self.realtime.owns_response_timeout(self.provider_ws, self._cp_active_response_id) or bool(
            booking is not None
            and booking.response_authority is not None
            and booking.response_authority[0] is self.provider_ws
            and booking.response_authority[1:] == (self._cp_tool_generation(), self._cp_caller_turns)
            and not self._cp_call_over
            and self._reflex_session_live
        )

    def _cp_tick_context(self) -> TickContext:
        return TickContext(
            now=self.clock.now(),
            quiet_deadline=TIMEOUTS.PROVIDER_QUIET_DEADLINE,
            last_audio_out=self.turn.last_audio_out_monotonic,
            last_provider_event=self.turn.last_provider_event_monotonic,
            last_response_request=self.turn.last_response_request_monotonic,
            self_speaking=self._cp_self_speech is not None,
            session_live=self.provider_ws is not None and not self.state.finalized,
            busy=bool(
                self._cp_caller_voice_active
                or self._cp_waiting_for_caller_resolution
                or self._cp_ending
                or self._cp_swap_settling
                or self._cp_speech_in_flight
                or self._cp_owns_response_timeout()
            ),
            tool_in_flight=self.tool_runner.has_in_flight,
        )

    def _cp_decide_tick(self) -> tuple[TickActionEnum, TickContext, float]:
        owed_since = self.debt.owed_since
        ctx = self._cp_tick_context()
        return self.debt.decide_on_tick(ctx), ctx, owed_since

    async def _cp_settle_response_debt(self) -> None:
        if not self.debt.owed:
            return
        ws = self.provider_ws
        action, ctx, owed_since = self._cp_decide_tick()
        if action in QUIET_ACTIONS:
            logger.warning(f"{self._cp_label} - provider quiet: {self._cp_debt_state(ctx, owed_since)}")
        match action:
            case TickActionEnum.FILLER:
                self._cp_compensate(CompensationEnum.RESPONSE_OWED, "tool_in_flight")
                await self._cp_play_reengagement(
                    self._cp_next_filler_line(),
                    HeardSourceEnum.FILLER,
                    ResponsePurposeEnum.CONTROL,
                )
            case TickActionEnum.REMEDY:
                self._cp_compensate(CompensationEnum.RESPONSE_OWED, "first_remedy")
                await self._cp_redrive_answer(
                    ws,
                    dead_turn_recovery_command(),
                )
            case TickActionEnum.ESCALATE:
                await self._cp_escalate_unresponsive_session()

    async def _cp_escalate_unresponsive_session(self) -> None:
        await self._cp_recover_unresponsive_session(not self._cp_terminal_reply_delivered())

    async def _cp_recover_unresponsive_session(self, allow_reconnect: bool) -> None:
        ws = self.provider_ws
        origin = (self._cp_tool_generation(), self._cp_caller_turns)
        playback_generation = self._cp_playback_generation
        notice = self._cp_callback_result_notice

        def current() -> bool:
            return (
                ws is self.provider_ws
                and origin == (self._cp_tool_generation(), self._cp_caller_turns)
                and playback_generation == self._cp_playback_generation
                and not self._reconnect_requested
                and not self._cp_call_over
                and not self._cp_ending
                and not self.state.monitoring
                and not self._cp_caller_voice_active
                and not self._cp_waiting_for_caller_resolution
                and notice is self._cp_callback_result_notice
            )

        if self._cp_recovery_lock is None:
            self._cp_recovery_lock = asyncio.Lock()
        async with self._cp_recovery_lock:
            if not current():
                return
            if allow_reconnect and self.debt.can_reconnect:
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
            ledger = self._cp_tool_dispatcher.ledger
            outcomes = {outcome.status for outcome in ledger.replays.values()}
            if ledger.pending or IntegrationOutcomeStatusEnum.UNKNOWN in outcomes:
                line = PROVIDER_STALLED_UNKNOWN_LINE
            elif IntegrationOutcomeStatusEnum.ACCEPTED in outcomes:
                line = PROVIDER_STALLED_ACCEPTED_LINE
            elif IntegrationOutcomeStatusEnum.CONFIRMED in outcomes or self._cp_callback_result_notice is not None:
                line = PROVIDER_STALLED_CONFIRMED_LINE
            else:
                line = PROVIDER_STALLED_LINE
            pcm = await self._cp_synthesize_reengagement(line)
            if not current():
                return
            if pcm is not None:
                await self._cp_play_prepared_reengagement(
                    line,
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
        produced: bool,
        verdict: TurnVerdictEnum,
        response_text: str,
        origin: ResponseOrigin | None,
    ) -> None:
        if self.state.monitoring or (origin is not None and not self._cp_response_origin_is_current(origin)):
            return
        caller_turn = self._cp_caller_turns
        generation = self._cp_tool_generation()
        ws = self.provider_ws
        request = self._cp_sent_reply
        playback_generation = self._cp_playback_generation

        def current(allow_provisional: bool) -> bool:
            return (
                caller_turn == self._cp_caller_turns
                and generation == self._cp_tool_generation()
                and ws is self.provider_ws
                and request is self._cp_sent_reply
                and not (self._cp_end_superseded_by_caller() if allow_provisional else self._cp_caller_voice_active)
                and not self._cp_call_over
                and (origin is None or self._cp_response_origin_is_current(origin))
            )

        decision = origin.control if origin is not None and self._cp_response_origin_is_current(origin) else None
        if not current(True):
            return
        if decision is not None and decision.failed:
            await self._cp_keep_current_assistant()
            return
        if (
            origin is not None
            and origin.purpose is ResponsePurposeEnum.CONTROL
            and self._cp_callback_ask_redriven is not None
            and self._cp_callback_ask_redriven is self._cp_callback_confirmation_ask
            and decision is not None
        ):
            decision = ControlOutcome(ControlAction.STAY, None, None, intent=self._cp_caller_intent)
        resolved_decision = decision
        terminal_origin = (
            origin if decision is not None and decision.action is ControlAction.END and response_text else None
        )
        answer_pending = (decision is not None and decision.answer_pending) or terminal_origin is not None
        if (
            decision is not None
            and decision.action is ControlAction.END
            and (answer_pending or response_text)
            and (
                verdict is not TurnVerdictEnum.COMPLETE
                or not produced
                or self.debt.answered_turn != caller_turn
                or self.turn.release_failed
                or (response_text and (terminal_origin is None or self.debt.answered_by is not terminal_origin))
            )
        ):
            decision = replace(decision, action=ControlAction.STAY)
        if self._cp_caller_voice_active:
            if decision is not None and decision.action is ControlAction.END and not decision.actions:
                await self._apply_end_decision(decision, terminal_origin)
            return
        action_state = self._cp_composed_action_state()
        confirmation = action_state["callback_confirmation"]
        if (
            decision is not None
            and decision.action is ControlAction.STAY
            and (not decision.actions)
            and (decision.intent is CallerIntentEnum.OTHER)
            and (not produced)
            and (not response_text)
            and self._cp_deferred_callback_notice_now() is None
            and not self._cp_owes_callback_question()
            and (action_state["callback_awaiting_caller"] or (confirmation is not None and confirmation["delivered"]))
        ):
            self._cp_mark_turn_answered(caller_turn, None)
            return
        if decision is not None and (
            decision.intent is CallerIntentEnum.ASIDE or (decision.intent is CallerIntentEnum.HOLD)
        ):
            if decision.intent is CallerIntentEnum.HOLD:
                self._cp_grant_hold()
                self._cp_mark_turn_answered(caller_turn, None)
            else:
                await self._cp_hold_aside()
            return
        control_acted = decision is not None and decision.acted
        acted_side = False
        notice = self._cp_callback_result_notice
        previous_ask = self._cp_callback_confirmation_ask
        for action in resolved_decision.actions if resolved_decision is not None else []:
            if not current(False):
                return
            acted_side = await self._cp_dispatch_side_action(action, resolved_decision) or acted_side
            if not current(False):
                return
        if not current(False):
            return
        if decision is not None and notice is not None and notice is self._cp_callback_result_notice:
            acted_side = await self._cp_deliver_callback_result(notice, answer_pending) or acted_side
            if not current(False):
                return
        notice = self._cp_callback_result_notice
        if (
            notice is not None
            and notice.delivery is CallbackDeliveryEnum.FAILED
            and self.debt.remedy_attempted
            and playback_generation == self._cp_playback_generation
            and not self._cp_waiting_for_caller_resolution
            and not self.state.monitoring
        ):
            await self._cp_recover_unresponsive_session(False)
            return
        deferred = self._cp_deferred_callback_notice_now()
        notice = self._cp_callback_result_notice
        if (
            decision is not None
            and deferred is not None
            and notice is not None
            and notice.delivery is CallbackDeliveryEnum.HEARD
        ):
            notice.followup = None
            answer_pending = answer_pending or deferred.answer_pending
            acted_side = await self._cp_callback_notice(deferred.line, deferred.whisper, answer_pending)
            if not current(False):
                return
        if decision is not None and not self.state.finalized and not self._cp_ending:
            if caller_turn != self._cp_caller_turns:
                return
            if SideActionEnum.OPT_OUT in decision.actions:
                await self._cp_apply_end()
            else:
                control_acted = await self._apply_control_decision(decision, terminal_origin)
        if not current(False):
            return
        if decision is not None and not control_acted and caller_turn == self._cp_caller_turns:
            await self._cp_release_patience_now()
            if not current(False):
                return
            if acted_side and not answer_pending:
                self._cp_mark_turn_answered(caller_turn, None)
                if decision.action is ControlAction.STAY and self._cp_callback_request_sequence is None:
                    control_acted = await self._apply_end_decision(decision, None)
                    if not current(False):
                        return
        if self.turn.releasing_audio is not None and self._cp_playback_lock is not None:
            async with self._cp_playback_lock:
                pass
            if not current(False):
                return
        if self.turn.release_failed:
            produced = False
            if verdict is TurnVerdictEnum.COMPLETE:
                verdict = TurnVerdictEnum.EMPTY
        if (
            decision is not None
            and decision.intent is CallerIntentEnum.QUESTION
            and self._cp_owes_callback_question()
            and self.debt.answered_turn != caller_turn
            and not self.turn.response_in_flight
            and self._cp_callback_confirmation_ask is not previous_ask
        ):
            self.debt.resume_wait(self.clock.now())
            await self._cp_whisper(
                ws, "Сначала ответь на отдельный вопрос собеседника. Время и номер уточнит платформа."
            )
            if current(False) and await self._cp_send_provider(ws, control_reply_command()):
                return
            if not current(False):
                return
        asked = decision is not None and await self._cp_ask_owed_callback_confirmation(caller_turn)
        if not current(False) or (asked and self.debt.answered_turn == caller_turn):
            return
        if asked and origin is not None and origin.purpose is ResponsePurposeEnum.CONTROL:
            produced = False
        if (
            decision is not None
            and answer_pending
            and (acted_side or asked)
            and (not control_acted)
            and (not produced)
            and (not self.turn.response_in_flight)
            and (self.debt.answered_turn != caller_turn)
        ):
            self.debt.resume_wait(self.clock.now())
            if await self._cp_send_provider(ws, control_reply_command()) or not current(False):
                return
        await self._maybe_recover_dead_turn(
            produced,
            control_acted,
            verdict,
            side_acted=acted_side,
        )

    async def _cp_keep_current_assistant(self) -> bool:
        caller_turn = self._cp_caller_turns
        ws = self.provider_ws
        generation = self._cp_tool_generation()

        def current() -> bool:
            return (
                ws is self.provider_ws
                and generation == self._cp_tool_generation()
                and caller_turn == self._cp_caller_turns
                and not self._cp_caller_voice_active
                and self._reflex_session_live
                and not self._cp_call_over
            )

        if not current():
            return False
        if self._cp_route_repaired_turn == caller_turn:
            return True
        self._cp_route_repaired_turn = caller_turn
        self.debt.continuation_expected = False
        self._cp_retire_response()
        await self._cp_supersede_playback()
        if not current():
            return False
        self.turn.suppress_audio()
        played = await self._cp_play_reengagement(
            ROUTE_UNAVAILABLE_LINE,
            HeardSourceEnum.NOTICE,
            ResponsePurposeEnum.CONTROL,
        )
        if not current():
            return True
        if played:
            self._cp_mark_turn_answered(caller_turn, None)
            self.debt.continuation_expected = False
            if ws is not None:
                await self._cp_inject_context(ws, f"{CONTEXT_PREFIX} {ROUTE_UNAVAILABLE_LINE}")
            return True
        self.debt.forget_answer()
        self._cp_owe_the_caller()
        if ws is not None:
            self.debt.continuation_expected = True
            await self._cp_send_provider(ws, route_recovery_command())
        return True

    async def _cp_dispatch_side_action(self, action: SideActionEnum, decision: ControlOutcome) -> bool:
        if action in (SideActionEnum.SCHEDULE_CALLBACK, SideActionEnum.CANCEL_CALLBACK):
            return await self._cp_resolve_callback(action, decision.answer_pending, decision.action, decision.callback)
        if action is SideActionEnum.OPT_OUT:
            return await self._cp_opt_out()
        assert_never(action)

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
        self._cp_opted_out = key
        self._cp_compensate(CompensationEnum.OPT_OUT, f"number={'known' if number else 'unknown'}")
        logger.info(f"{self._cp_label} - caller opted out of further calls → confirm")
        spoken = SpokenLineEnum.OPT_OUT_CONFIRM if number else SpokenLineEnum.OPT_OUT_ACKNOWLEDGED
        await self._cp_play_reengagement(
            self._cp_spoken_line(spoken),
            HeardSourceEnum.NOTICE,
            ResponsePurposeEnum.CONTROL,
        )
        return True

    async def _apply_control_decision(self, decision: ControlOutcome, terminal_origin: ResponseOrigin | None) -> bool:
        if decision.action == ControlAction.ROUTE and decision.target is not None:
            await self._apply_route(decision.target, decision.reason, decision.confidence)
        elif decision.action == ControlAction.END:
            return await self._apply_end_decision(decision, terminal_origin)
        elif decision.action == ControlAction.ESCALATE:
            await self._apply_escalate_decision()
        return decision.acted

    async def _cp_line_survived(self, text: str) -> bool:
        ws = self.provider_ws
        turns_before = self._cp_caller_turns
        origin = (self._cp_tool_generation(), turns_before)
        playback_generation = self._cp_playback_generation
        lapsed_before = self._cp_orphan_until
        played = await self._cp_play_reengagement(text, HeardSourceEnum.NOTICE, ResponsePurposeEnum.CONTROL)
        if playback_generation != self._cp_playback_generation:
            return False
        return (
            await self._cp_floor_stayed_ours(turns_before, lapsed_before, played, TIMEOUTS.ACTION_GRACE)
            and playback_generation == self._cp_playback_generation
            and self._cp_side_action_current(ws, origin)
        )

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
        grace = max(0.0, self.clock.playback_until + TIMEOUTS.ACTION_GRACE - self.clock.now())
        return await self._cp_floor_stayed_ours(turns_before, self._cp_orphan_until, True, grace)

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
            spoke_over_this_line = self.caller_turn.provisional_pending or self._cp_orphan_until > lapsed_before
            unresolved = self._cp_caller_voice_active or spoke_over_this_line
            if not wait_for_resolution:
                return not unresolved
            if self.clock.now() >= deadline and not unresolved:
                return True
            if self.clock.now() >= deadline + MANUAL_PROVISIONAL_WAIT_MS / 1000:
                return not unresolved
            await self.clock.wait(TIMEOUTS.SILENCE_CHECK_INTERVAL)

    def _cp_end_superseded_by_caller(self) -> bool:
        return self._cp_caller_voice_active and (
            self.caller_turn.echo_free_input
            or self.turn.caller_speaking
            or not self.caller_turn.voice_through_own_speech
            or self.debt.answered_turn != self._cp_caller_turns
        )

    async def _apply_end_decision(self, decision: ControlOutcome, terminal_origin: ResponseOrigin | None) -> bool:
        if self.state.finalized or self._cp_ending:
            return True
        if self._cp_end_superseded_by_caller():
            logger.info(f"{self._cp_label} - deferred END (caller mid-utterance)")
            return True
        request = self._cp_callback_request_sequence
        caller = last_caller_sequence(self.state.messages)
        pending_callback = (
            decision.action is ControlAction.END
            and self._cp_owes_callback_question()
            and not self._cp_callback_booking_in_flight()
            and request is not None
            and caller is not None
            and request < caller
        )
        if (
            (self._cp_owes_callback_question() and not pending_callback)
            or (
                self._cp_callback_result_notice is not None
                and self._cp_callback_result_notice.delivery is not CallbackDeliveryEnum.HEARD
            )
            or self._cp_composed_action_state()["callback_awaiting_caller"]
            or self._cp_callback_attempt_needs_reply()
        ):
            return False
        ws = self.provider_ws
        origin = (self._cp_tool_generation(), self._cp_caller_turns)
        playback_generation = self._cp_playback_generation
        answer_origin = terminal_origin or (self.debt.answered_by if decision.answer_pending else None)
        if decision.answer_pending and answer_origin is None:
            return False
        goodbye = (
            None if ws is None or self.debt.answered_turn == origin[1] else self._cp_spoken_line(SpokenLineEnum.GOODBYE)
        )
        synthesis = asyncio.create_task(self._cp_synthesize_reengagement(goodbye)) if goodbye is not None else None

        def superseded() -> bool:
            return (
                self.provider_ws is not ws
                or origin != (self._cp_tool_generation(), self._cp_caller_turns)
                or playback_generation != self._cp_playback_generation
                or self._cp_call_over
                or self._cp_ending
                or self.state.monitoring
                or self._cp_end_superseded_by_caller()
                or (answer_origin is not None and not self._cp_response_origin_is_current(answer_origin))
            )

        def answer_unsettled() -> bool:
            return (
                self._cp_callback_result_notice is not None
                and self._cp_callback_result_notice.delivery is not CallbackDeliveryEnum.HEARD
            ) or (
                answer_origin is not None
                and (
                    self.debt.answered_turn != answer_origin.caller_turn
                    or self.debt.answered_by is not answer_origin
                    or answer_origin.recovery_started
                    or self.turn.release_failed
                )
            )

        try:
            if superseded():
                return True
            if answer_unsettled():
                return False
            model = decision.fallback_model or ENDING_MODEL
            usage = RunUsage()
            try:
                ending = await check_call_ending(list(self.state.messages), usage, model)
            finally:
                if usage.requests:
                    self._cp_record_chat_cost(CostCategoryEnum.CONTROL_PLANE, model, usage)
            if superseded():
                return True
            if answer_unsettled():
                return False
            if ending is None or not ending.finished:
                if decision.action is ControlAction.END:
                    self._cp_compensate(
                        CompensationEnum.END_UNCONFIRMED,
                        f"turn={self._cp_caller_turns} "
                        f"question_pending={ending.question_pending if ending is not None else None} "
                        f"caller_closes={ending.caller_closes if ending is not None else None}",
                    )
                if ending is not None and ending.question_pending:
                    resolved = await self._cp_floor_stayed_ours(origin[1], self._cp_orphan_until, True, 0.0)
                    if superseded():
                        return True
                    if answer_unsettled():
                        return False
                    self.debt.forget_answer()
                    self._cp_last_accepted_answered = False
                    if not resolved:
                        self.debt.resume_wait(self.clock.now())
                        return False
                    if self.debt.take_remedy():
                        await self._cp_redrive_answer(
                            ws,
                            {
                                "type": "response.create",
                                "response": {
                                    "answer_instructions": (
                                        "Проверка завершения обнаружила неотвеченный вопрос. "
                                        "Ответь на него или честно объясни отсутствие данных; intent=question. "
                                        "Не повторяй прощание вместо ответа."
                                        + (
                                            " Собеседник завершает разговор: после ответа или честного объяснения "
                                            "отсутствия данных верни action=end."
                                            if ending.caller_closes
                                            else ""
                                        )
                                    ),
                                },
                            },
                        )
                    else:
                        await self._cp_recover_unresponsive_session(False)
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
            if not superseded():
                if answer_unsettled():
                    return False
                if pending_callback:
                    if self._cp_callback_request_sequence != request:
                        return False
                    self._cp_forget_callback_request()
                await self._cp_apply_end()
            return True
        finally:
            if synthesis is not None:
                synthesis.cancel()
                await asyncio.gather(synthesis, return_exceptions=True)

    def _cp_owes_callback_question(self) -> bool:
        ask = self._cp_callback_confirmation_ask
        return (
            ask is not None
            and ask.caller_turn == self._cp_caller_turns
            and self._cp_callback_request_sequence is not None
            and not self._side_action_committed(SideActionEnum.SCHEDULE_CALLBACK, ask.terms.committed_key)
            and not self._cp_callback_ineligible
        )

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
        search_task = None
        if target_store and query:
            search_task = asyncio.create_task(self._cp_search_with_cost(target_store, query))
            self._cp_keep_inference(search_task)
        try:
            self._cp_route_preparing_turn = caller_turn
            try:
                async with asyncio.TaskGroup() as preparation:
                    preparation.create_task(self._cp_prewarm_tools(target_config))
                    floor = preparation.create_task(self._cp_prepare_route(caller_turn))
                survived = floor.result()
            except Exception:
                logger.exception(f"{self._cp_label} - handoff preparation failed")
                survived = False
            finally:
                self._cp_route_preparing_turn = None
            if not current():
                return
            if not survived:
                await self._cp_keep_current_assistant()
                return
            confirmation = self._cp_callback_confirmation_ask if self._cp_owes_callback_question() else None
            self._cp_on_caller_turn()
            adopted_turn = self._cp_caller_turns
            if self._cp_last_accepted_turn == caller_turn:
                self._cp_last_accepted_turn = adopted_turn
            if confirmation is not None:
                self._cp_callback_confirmation_ask = replace(confirmation, caller_turn=adopted_turn)
            self.clock.release_audible()
            self.transfer_count += 1
            self._cp_drop_kb_prefetch()
            try:
                await self._cp_swap(target_config, reason, confidence)
                self.tape.note_stage(self.clock.now(), self._cp_caller_turns, TurnStageEnum.SWAP_DONE)
            except Exception:
                logger.exception(
                    f"{self._cp_label} - handoff session update failed; recovering the active configuration"
                )
                self._cp_settled_tool_generation = self._cp_tool_generation()
                await self._cp_escalate_unresponsive_session()
                return
            generation = origin[0] + 1
            if (
                ws is not self.provider_ws
                or generation != self._cp_tool_generation()
                or target_config.assistant_id != self.assistant_config.assistant_id
                or self._reconnect_requested
                or self._cp_session_suspended
            ):
                return
            self._cp_confirmed_handoff_generation = generation
            if (
                search_task is not None
                and adopted_turn == self._cp_caller_turns
                and target_store == self._cp_vector_store_id
                and not self._cp_caller_voice_active
                and not self._cp_call_over
            ):
                self._cp_kb_prefetch = KnowledgePrefetch(
                    ws,
                    self._cp_reply_request_origin(),
                    target_store,
                    query,
                    search_task,
                )
                search_task = None
            logger.info(f"{self._cp_label} - *** CONTROL ROUTE -> {target_config.name} ***")
            if not self._cp_side_action_current(ws, (generation, adopted_turn)):
                logger.info(f"{self._cp_label} - skipped post-swap reply (handoff superseded)")
                return
            self._routed_this_utterance = True
            await self._cp_request_specialist_reply(ws, ReplyRequestOrigin(generation, adopted_turn))
        finally:
            if search_task is not None:
                search_task.cancel()
                await asyncio.gather(search_task, return_exceptions=True)

    async def _cp_prepare_route(self, caller_turn: int) -> bool:
        if caller_turn != self._cp_caller_turns or self._cp_caller_voice_active or self._cp_call_over:
            return False
        lapsed = self._cp_orphan_until
        self._cp_retire_response()
        await self._cp_supersede_playback()
        self.turn.suppress_audio()
        if caller_turn != self._cp_caller_turns or self._cp_caller_voice_active or self._cp_call_over:
            return False
        return await self._cp_floor_stayed_ours(caller_turn, lapsed, True, 0.0)

    async def _cp_request_specialist_reply(self, ws: Any, origin: ReplyRequestOrigin) -> None:
        async with self._cp_sending():
            if (
                not self._cp_side_action_current(ws, (origin.generation, origin.caller_turn))
                or self._cp_caller_speaking
                or self._reconnect_requested
                or self._cp_session_suspended
            ):
                return
            self.tape.note_stage(self.clock.now(), origin.caller_turn, TurnStageEnum.DESTINATION_REQUESTED)
            query = self._cp_pending_caller_text()
            if query and self._cp_vector_store_id:
                self._cp_launch_kb_prefetch(query)
            await self._cp_send_provider_sequence(
                ws,
                {
                    "type": "response.create",
                    "response": {
                        "instructions": (
                            "Если отвечаешь по существу, отдели первый полезный факт в собственный элемент sentences. "
                            "Начни с ответа: твоё имя добавит платформа. Например, цена за месяц — один элемент, включённые минуты — "
                            "следующий. Не разрывай условие, от которого зависит истинность ответа."
                        )
                    },
                },
            )
