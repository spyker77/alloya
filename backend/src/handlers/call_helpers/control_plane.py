import asyncio
import contextlib
import logging
from abc import ABC, abstractmethod
from collections import Counter
from datetime import datetime
from typing import Any

import orjson

from src.ai.agents.callback_extract_agent import CallbackDeps, ExtractedCallback, callback_extract_agent
from src.ai.agents.control_agent import ControlAction, SideActionEnum
from src.ai.control import ControlOutcome, decide_action
from src.ai.models import DEFAULT_AGENT_MODEL, DEFAULT_REALTIME_MODEL
from src.ai.prompt_assembler import RU_MONTHS, RU_WEEKDAYS_ACC, build_opening_directive
from src.config import CONFIG
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.compensation import CompensationEnum, record_compensation
from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS, build_vad_config
from src.handlers.call_helpers.messages import (
    MessageInput,
    caller_turn_placement,
    duplicates_last_caller,
    is_meaningful_transcript,
    is_self_echo,
    revises_transcript,
)
from src.handlers.call_helpers.provider import (
    connect_realtime_ws,
    is_recoverable_provider_error,
    is_transient_server_error,
    recoverable_error_should_reprompt,
    trigger_response,
)
from src.handlers.call_helpers.realtime_provider import RealtimeProvider
from src.handlers.call_helpers.response_output import (
    dead_turn_recovery_command,
    kb_dead_turn_recovery_command,
    kb_grounded_recovery_command,
    process_response_output,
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
from src.infrastructure.speechkit import synthesize_injected_line
from src.schemas.call import AssistantConfig, TeammateRef
from src.services.call import CallService
from src.services.cost_tracking import CostService
from src.services.knowledge_backends import get_knowledge_backend
from src.utils.time_utils import current_business_time, parse_local_future_iso

logger = logging.getLogger(__name__)

GOODBYE_LINE = "Спасибо за звонок, всего доброго!"  # injected (SpeechKit) when the caller ends the call
ESCALATE_LINE = "Секунду, соединяю вас с сотрудником — пожалуйста, не кладите трубку."
ESCALATE_UNAVAILABLE_LINE = "Сейчас никто из сотрудников не может ответить — но я постараюсь помочь."
ROUTE_UNAVAILABLE_LINE = "Специалист сейчас недоступен, но я постараюсь помочь."  # no gendered form
TRANSFER_NO_ANSWER_LINE = "Сотрудник сейчас не отвечает. Давайте продолжим, я постараюсь помочь."
IDLE_REENGAGE_LINE = "Вы ещё на связи? Я вас слушаю."
IDLE_FAREWELL_LINE = "Не слышу вас — если что, перезвоните. Всего доброго!"  # spoken before the silence hangup; neutral on WHY it's quiet
CALLBACK_FILLER_LINE = "Секунду, записываю время звонка."  # spoken WHILE the datetime is extracted off-band
TOOL_FILLER_LINES = (
    "Секунду, уточняю.",
    "Минутку, сейчас посмотрю.",
    "Сейчас проверю, секундочку.",
)
PROVIDER_STALLED_LINE = "Извините, связь прерывается. Пожалуйста, перезвоните чуть позже."
CALLBACK_CONFIRM_PREFIX = "Готово, перезвоним вам "  # the TIME is read back so a misheard «завтра в три» is catchable


def callback_scheduled_line(when: datetime, now: datetime) -> str:
    days_ahead = (when.date() - now.date()).days
    if days_ahead == 0:
        day = "сегодня"
    elif days_ahead == 1:
        day = "завтра"
    elif days_ahead < 7:
        day = f"в {RU_WEEKDAYS_ACC[when.weekday()]}, {when.day} {RU_MONTHS[when.month - 1]},"
    else:
        day = f"{when.day} {RU_MONTHS[when.month - 1]}"
    return f"{CALLBACK_CONFIRM_PREFIX}{day} в {when.hour}:{when:%M}."  # no leading zero — TTS reads «9:30», not «ноль девять»


CALLBACK_UNAVAILABLE_LINE = "Не получилось запланировать звонок — подскажите, пожалуйста, дату и время ещё раз."
CALLBACK_EXTRACT_DEADLINE = 6.0  # hard cap on the off-band datetime extraction (matches the KB budget)
KB_SEARCH_DEADLINE = 4.0
CONTEXT_PREFIX = "[КОНТЕКСТ — не от собеседника]:"  # marks injected facts so the model never reads them aloud
WHISPER_PREFIX = "[УКАЗАНИЕ СУПЕРВАЙЗЕРА — не от собеседника, учти это в следующем ответе]:"
RECONNECT_BRIDGE_LINE = "Одну секунду, пожалуйста."  # SpeechKit-injected while a fresh Yandex session opens
RECONNECT_SUMMARY_PREAMBLE = (  # folded into the reconnected session's system prompt to resume WITHOUT re-greeting
    "Связь с моделью на секунду прервалась и восстановлена. НЕ здоровайся заново, не представляйся и не упоминай "
    "сбой — просто продолжи разговор и ответь на ПОСЛЕДНЮЮ реплику собеседника. Краткая история разговора до сбоя:"
)


class ControlPlaneMixin(ABC):
    """Shared realtime-event core for the browser + telephony handlers: route/end/escalate control plane
    plus the paths that used to be maintained twice (greeting VAD arming, dead-turn re-prompt, recoverable errors).

    Why here and not as model tools: the Yandex realtime model can't be trusted to call tools reliably or be steered
    (forced tool_choice is advisory, `create_response: false` is IGNORED, input_audio_buffer.clear kills the session),
    so end/route/escalate and the builtin writes run off-band. `response.create` IS honoured — it drives the opening
    line, the post-swap reply and the dead-turn re-drive. KB retrieval stays native — file_search is a realtime tool on
    both legs — except when the model NARRATES the search instead of emitting it: that recovery retrieves server-side
    and injects the facts, because re-asking the model that just failed yields «нет информации» over a store holding the
    answer. This is a COMPENSATION layer with a REVISIT TRIGGER — if realtime tool-calling becomes reliable + steerable,
    more of it can move back on-model. Treat these as deliberate trade-offs, not quirks.

    Action behavioral contract — every off-band action here obeys it; reversibility tiers the confirmation style:
    - P1 commit-on-settle: hold the caller's LATEST value, commit once they've settled — never the first mention.
    - P2 read-back before irreversible writes; reversible actions (route soft-swap, KB read) get implicit grounding.
    - P3 two-stage ack: an instant filler ack (heard, not done) then a firm confirmation — never a silent gap.
    - P4 one confirmation per action: the control plane speaks it, so the model must not also claim it did it.
    - P5 settle keys off the control classifier + defer-if-speaking, not a fixed timer.
    """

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
    _cp_self_speech: str | None = None
    _cp_speech_in_flight: int = 0
    _cp_self_speech_aborted: bool = False
    _cp_greeting_vad_armed: bool = False
    _cp_caller_turns: int = 0
    _cp_playback_lock: asyncio.Lock | None = None
    _cp_playback_generation: int = 0
    _completed_side_actions: frozenset[tuple[SideActionEnum, str]] = frozenset()
    _pending_post_swap_reply: bool = False
    _post_swap_fallback_task: asyncio.Task[Any] | None = None
    _cp_settled_tool_generation: int = 0
    _empty_text_streak: int = 0
    _reconnect_count: int = 0
    _reconnect_requested: bool = False
    _cp_owed_since: float = 0.0
    _cp_session_acked: asyncio.Event | None = None
    _cp_remedy_attempted: bool = False
    _cp_denial_checked: bool = False
    _cp_denial_task: asyncio.Task | None = None
    _cp_correction_pending: bool = False
    _cp_answered_turn: int = -1
    _cp_response_turn: int = 0
    _cp_compensations: Counter | None = None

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
    def _cp_caller_speaking(self) -> bool:
        return self.turn.caller_speaking

    @abstractmethod
    def _cp_tool_generation(self) -> int: ...

    @abstractmethod
    async def _cp_prewarm_tools(self, target_config: AssistantConfig) -> None: ...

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
            self._cp_compensate(
                CompensationEnum.SESSION_ACK_FALLBACK,
                f"no_ack_in={TIMEOUTS.SESSION_UPDATED_ACK}s",
            )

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
    async def _cp_push_session_update(self, ws: Any, turn_detection: dict | None, system_message: str) -> None: ...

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

    async def _cp_ingest_caller_transcript(self, transcript: str) -> None:
        if not transcript:
            return
        if self._cp_is_self_echo(transcript):
            return
        if not is_meaningful_transcript(transcript):
            logger.info(f"{self._cp_label} - skipped junk transcript {transcript!r}")
            return
        messages = self.state.messages
        if messages and duplicates_last_caller(messages[-1], transcript):
            return
        spoke_over_injected_line = self._idle_nudge_in_flight
        placement = caller_turn_placement(messages[-1] if messages else None, transcript)
        self._cp_on_caller_turn()
        if spoke_over_injected_line:
            await self._cp_discard_queued_playback()
        await self._cp_commit_caller_turn(transcript, placement)
        self._launch_control_decision(list(self.state.messages))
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

    def _launch_patience_release(self) -> None:
        if self._patience_task is not None and not self._patience_task.done():
            self._patience_task.cancel()
        self._patience_task = asyncio.create_task(self._patience_release())

    async def _patience_release(self) -> None:
        await asyncio.sleep(PATIENCE_HOLD_MS / 1000 + PATIENCE_RELEASE_SLACK_SECONDS)
        released = self.turn.release_due()
        if released and not self._cp_call_over:
            await self._deliver_released_audio(released)
            for intent in released:
                if isinstance(intent, CommitText):
                    await self._cp_commit_assistant_turn(intent.text, intent.citations)

    async def _cp_arm_greeting_vad(self) -> None:
        if self._cp_greeting_vad_armed or not self.state.waiting_for_initial_greeting:
            return
        self._cp_greeting_vad_armed = True
        if self.provider_ws and not self.state.finalized:
            await self._cp_enable_caller_vad()

    def _cp_release_response_waiter(self) -> None:
        return None

    async def _cp_finish_response(self, response: dict) -> None:
        is_greeting = self.state.waiting_for_initial_greeting
        produced = False
        kb_query: str | None = None
        unverified_denial: str | None = None
        spoken_denial = ""
        try:
            output_items = response.get("response", {}).get("output", [])
            generation = self._cp_tool_generation()
            out = await process_response_output(
                output_items,
                self._cp_tools,
                lambda call: self._cp_spawn_tool_call(call, generation),
                log_id=self._cp_label,
            )
            kb_query = self._cp_kb_recovery_query(out.narrated_search)
            heard = self.turn.audio_reaches_caller()
            if out.narrated_search:
                self._cp_compensate(CompensationEnum.KB_NATIVE_SEARCH_SKIPPED, "narrated_not_executed")
            if out.answered_the_caller(heard):
                self._cp_answered_turn = self._cp_response_turn
            produced = out.produced_real_turn(heard)
            committable = out.committable_text(heard, self.turn.was_interrupted())
            self._cp_settle_correction(out, heard, committable)
            unverified_denial = self._cp_denial_to_verify(out, committable)
            spoken_denial = committable if unverified_denial else ""
            if committable and not self.turn.hold_commit(committable, out.citations or None):
                await self._cp_commit_assistant_turn(committable, out.citations or None)
            await self._cp_record_response_usage(response)
        except Exception:
            logger.exception(f"{self._cp_label} - error handling response.done")
        finally:
            self.state.last_response_heard = self.turn.audio_reaches_caller()
            self._cp_release_response_waiter()
            self.turn.on_response_done()
            if self.state.waiting_for_initial_greeting:
                await self._cp_arm_greeting_vad()
                self.state.waiting_for_initial_greeting = False
        self._cp_spawn_control_tail(is_greeting, produced, kb_query)
        if unverified_denial is not None:
            self._cp_denial_checked = True
            self._cp_spawn_denial_check(unverified_denial, spoken_denial)

    @abstractmethod
    def _cp_opening_line(self) -> str | None: ...

    async def _cp_open_session(self, ws: Any) -> None:
        opening_line = self._cp_opening_line()
        prompt = self.system_message
        if opening_line:
            prompt = f"{prompt}\n\n{build_opening_directive(opening_line)}"
        await self._cp_push_session_update(ws, None if opening_line else build_vad_config(), prompt)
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
        if self.provider_ws is not None:
            await self._cp_push_session_update(self.provider_ws, build_vad_config(), self.system_message)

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
    async def _cp_create_callback(self, callback_dt: datetime, notes: str | None) -> bool: ...

    @property
    def _cp_caller_number(self) -> str | None:
        return None  # telephony overrides with the caller's line; a browser call has no ANI

    @property
    def _cp_ending(self) -> bool:
        return False  # telephony overrides with hangup_state.requested; the playground has no separate hangup phase

    @property
    def _cp_can_escalate(self) -> bool:
        return False

    @property
    def _reflex_session_live(self) -> bool:
        return not self.state.finalized and not self._cp_ending and self.provider_ws is not None

    async def _cp_on_receive_fatal(self) -> None:
        return  # default (web): the browser-receive finally finalizes; telephony overrides to finalize_call_once()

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
                        break  # leave the dead socket's iterator; the reconnect below rebinds to a fresh one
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
                break  # socket closed with no reconnect pending → done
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

        await self._cp_play_reengagement(RECONNECT_BRIDGE_LINE)  # bridge the audio gap on the caller-facing leg

        old = self.provider_ws
        self.provider_ws = None  # drop forwarded caller audio until the fresh session is fully configured
        if old is not None:
            with contextlib.suppress(Exception):
                await old.close()

        self.turn = TurnEngine(self.clock.now)
        self._cp_reset_pending_control()  # a decision computed against the dead session must not apply on the fresh one
        self.state.waiting_for_initial_greeting = False
        self._idle_reengaged = False
        self._cp_owe_the_caller()

        try:
            ws_url, ws_headers = self.realtime.connection_params(DEFAULT_REALTIME_MODEL)
            ws = await connect_realtime_ws(ws_url, ws_headers)
            await self._cp_send_reconnect_config(ws, augmented)  # VAD on; NO greeting; summary folded in
            await self._cp_inject_call_facts(ws)  # provider_ws is still None here — inject into the fresh socket
            if pending:
                await self._cp_redrive_answer(ws, {"type": "response.create"}, pending)
            self.provider_ws = ws  # publish LAST — audio only reaches a fully-configured, re-driven session
        except Exception:
            logger.exception(f"{self._cp_label} - reconnect could not resume a fresh session → ending")
            await self._cp_on_reopen_failure()

    async def _cp_send_reconnect_config(self, ws: Any, system_message: str) -> None:
        await self._cp_push_session_update(ws, build_vad_config(), system_message)

    async def _cp_on_reopen_failure(self) -> None:
        self.state.finalized = True  # safe default end; telephony overrides to finalize_call_once()

    def _cp_stop_self_speech(self) -> bool:
        if self._cp_self_speech is None:
            return False
        self._cp_self_speech_aborted = True
        return True

    def _cp_note_response_started(self) -> None:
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
        side_acted: bool = False,
    ) -> None:
        if (
            is_greeting
            or produced
            or self._cp_answered_turn == self._cp_caller_turns
            or control_acted
            or self._cp_swap_settling
            or self._cp_remedy_attempted
            or not self._reflex_session_live
            or self._cp_caller_speaking
        ):
            return
        self._cp_remedy_attempted = True
        if kb_query is not None:
            self._cp_compensate(CompensationEnum.KB_DEAD_TURN, f"query={kb_query!r}")
            await self._cp_recover_narrated_search(self.provider_ws, kb_query)
            return
        if side_acted:
            return  # a side-action already spoke this turn → not a dead turn, no re-prompt
        pending = self._cp_pending_caller_text()
        self._cp_compensate(CompensationEnum.DEAD_TURN_REPROMPT, f"turn_empty pending={pending!r}")
        await self._cp_redrive_answer(self.provider_ws, dead_turn_recovery_command(), pending)

    async def _maybe_idle_reengage(self, elapsed_silence: float, silence_timeout: float) -> None:
        if self._idle_reengaged or not self._reflex_session_live or self._cp_caller_speaking:
            return
        nudge_at = silence_timeout - TIMEOUTS.IDLE_REENGAGE_LEAD
        if nudge_at < TIMEOUTS.IDLE_REENGAGE_MIN_SILENCE or elapsed_silence < nudge_at:
            return  # too short a timeout to leave room for a check-in, or not idle long enough yet
        self._idle_reengaged = True
        self._cp_compensate(CompensationEnum.IDLE_REENGAGE, f"silent={elapsed_silence:.0f}s")
        logger.info(f"{self._cp_label} - caller idle {elapsed_silence:.0f}s → re-engagement check-in")
        await self._cp_play_reengagement(IDLE_REENGAGE_LINE)

    async def _cp_silence_monitor_loop(self) -> None:
        silence_timeout = LIMITS.SILENCE_TIMEOUT
        self._cp_mark_activity()
        try:
            while not self._cp_call_over:
                await self.clock.wait(TIMEOUTS.SILENCE_CHECK_INTERVAL)
                if self._cp_call_over:
                    break
                if self._cp_caller_speaking:
                    continue  # never cut a caller mid-speech; the duration cap backstops a stale flag
                elapsed_silence = self._cp_elapsed_silence()
                if elapsed_silence >= silence_timeout:
                    await self._cp_speak_farewell()
                    await self._cp_end_for_silence(silence_timeout)
                    break
                await self._cp_tick_response_debt()
                await self._maybe_idle_reengage(elapsed_silence, silence_timeout)
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception(f"{self._cp_label} - silence monitor failed")

    async def _cp_speak_farewell(self) -> None:
        if not self._reflex_session_live:
            return
        logger.info(f"{self._cp_label} - silence hangup → spoken goodbye")
        await self._cp_play_reengagement(IDLE_FAREWELL_LINE)

    @property
    def _idle_nudge_in_flight(self) -> bool:
        return self._cp_self_speech is not None

    def _cp_is_self_echo(self, transcript: str) -> bool:
        return is_self_echo(transcript, self._cp_self_speech)

    async def _cp_play_pcm(self, pcm: bytes, rate: int, text: str) -> None:
        if self._cp_playback_lock is None:
            self._cp_playback_lock = asyncio.Lock()
        self._cp_playback_generation += 1
        generation = self._cp_playback_generation
        async with self._cp_playback_lock:
            if generation != self._cp_playback_generation:
                return  # an even newer clip claimed the wire while we waited — this one is stale
            self._cp_self_speech = text
            clip_seconds = len(pcm) / (rate * PCM16_BYTES_PER_SAMPLE)
            logger.info(f"{self._cp_label} - injected clip start: {clip_seconds:.1f}s, {text[:40]!r}")
            self.clock.hold_audible_for(clip_seconds + TIMEOUTS.IDLE_ECHO_TAIL)
            self._cp_self_speech_aborted = False
            chunk = int(rate * PCM16_BYTES_PER_SAMPLE * self._cp_chunk_seconds)
            try:
                started = self.clock.now()
                sent_seconds = 0.0
                for start in range(0, len(pcm), chunk):
                    if self._cp_playback_stopped or generation != self._cp_playback_generation:
                        break  # finalized, hanging up, the caller talked over us, or a newer clip pre-empted
                    piece = pcm[start : start + chunk]
                    await self._cp_send_audio_chunk(piece, rate)
                    sent_seconds += len(piece) / (rate * PCM16_BYTES_PER_SAMPLE)
                    delay = started + sent_seconds - self._cp_playback_lead_seconds - self.clock.now()
                    if delay > 0:
                        await self.clock.wait(delay)
                if generation == self._cp_playback_generation:
                    await self.clock.wait(TIMEOUTS.IDLE_ECHO_TAIL)  # hold the echo guard through the round-trip
            finally:
                if generation == self._cp_playback_generation:
                    self._cp_self_speech = None  # never clear a slot a newer clip already owns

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
        with contextlib.suppress(Exception):  # best-effort context, never worth failing a live call over
            await ws.send(orjson.dumps(item).decode())

    async def _cp_redrive_answer(self, ws: Any, command: dict, pending: str | None) -> None:
        if pending:
            await self._cp_inject_context(ws, f"{CONTEXT_PREFIX} собеседник ждёт ответа на свой вопрос: «{pending}»")
        with contextlib.suppress(Exception):
            await ws.send(orjson.dumps(command).decode())

    async def _cp_inject_call_facts(self, ws: Any) -> None:
        try:
            number = self._cp_caller_number
        except Exception:
            logger.exception(f"{self._cp_label} - caller-number lookup failed")
            return  # context is an optimisation; a reconnect must never die because a fact was unavailable
        if number:
            await self._cp_inject_context(ws, f"{CONTEXT_PREFIX} обратный звонок будет сделан на номер {number}.")

    async def _cp_play_reengagement(self, text: str) -> bool:
        turns_before = self._cp_caller_turns
        self._cp_speech_in_flight += 1
        try:
            try:
                pcm = await synthesize_injected_line(
                    text,
                    self.assistant_config.voice.value,
                    self.assistant_config.amplua.value,
                    sample_rate=self._cp_audio_rate,
                )
            except Exception:
                logger.exception(f"{self._cp_label} - injected-line synth failed")
                return False  # nothing was spoken → don't leave a phantom transcript line the caller never heard
            if self._cp_caller_turns != turns_before:
                return False  # the caller took the turn while we were synthesizing — speaking now talks over them
            await self._cp_commit_injected_line(text)
            await self._cp_play_pcm(pcm, self._cp_audio_rate, text)
            return True
        finally:
            self._cp_speech_in_flight -= 1

    async def _cp_recover_narrated_search(self, ws: Any, query: str) -> None:
        store_id = self._cp_vector_store_id
        snippets = ""
        if store_id and query:
            try:
                async with asyncio.timeout(KB_SEARCH_DEADLINE):
                    snippets = await get_knowledge_backend().search(store_id, query)
            except Exception:
                logger.exception(f"{self._cp_label} - off-band KB search failed")
        if not snippets:
            logger.warning(f"{self._cp_label} - KB recovery found NOTHING for {query!r} → asking the model to search")
            await self._cp_redrive_answer(ws, kb_dead_turn_recovery_command(), query)
            return
        logger.info(f"{self._cp_label} - KB recovery retrieved {len(snippets)} chars for {query!r} → grounded re-drive")
        with contextlib.suppress(Exception):
            await ws.send(orjson.dumps(kb_grounded_recovery_command(snippets, self._cp_spoken_this_turn())).decode())
        self._cp_owe_the_remedy()

    async def _cp_verify_denial(self, ws: Any, question: str, already_heard: str) -> None:
        if not self._reflex_session_live or self._cp_caller_speaking:
            return
        store_id = self._cp_vector_store_id
        snippets = ""
        try:
            async with asyncio.timeout(KB_SEARCH_DEADLINE):
                snippets = await get_knowledge_backend().search(store_id, question)
        except Exception:
            logger.exception(f"{self._cp_label} - denial verification search failed")
            return
        if not snippets:
            logger.info(f"{self._cp_label} - denial verified: the KB really has nothing for {question!r}")
            return
        if not self._reflex_session_live or self._cp_caller_speaking:
            logger.info(f"{self._cp_label} - denial correction dropped: the turn moved on while we searched")
            return
        self._cp_compensate(CompensationEnum.KB_UNSEARCHED_DENIAL, f"question={question!r}")
        logger.warning(
            f"{self._cp_label} - the model denied the KB but it holds {len(snippets)} chars for {question!r} "
            f"(heard={already_heard[:60]!r}) — counted, NOT corrected: a spoken turn cannot be retracted"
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
        return self._cp_pending_caller_text() or ""

    async def _cp_schedule_callback(self) -> bool:
        transcript = self._build_transcript_tail()
        if not transcript:
            return False
        extract_task = asyncio.create_task(self._cp_extract_callback_time(transcript))  # overlap with the filler
        await self._cp_play_reengagement(CALLBACK_FILLER_LINE)
        extracted = await extract_task
        # The caller speaks a LOCAL time; localize→UTC at this ingest edge (never via from_iso's machine-UTC default).
        callback_dt = parse_local_future_iso(extracted.datetime_iso, CONFIG.TIMEZONE) if extracted is not None else None
        if callback_dt is None:
            return await self._cp_play_reengagement(CALLBACK_UNAVAILABLE_LINE)
        if self._side_action_committed(SideActionEnum.SCHEDULE_CALLBACK, callback_dt.isoformat()):
            return False  # this exact time was already scheduled + confirmed — don't book a duplicate callback
        if not await self._cp_create_callback(callback_dt, extracted.notes):
            return await self._cp_play_reengagement(CALLBACK_UNAVAILABLE_LINE)
        self._mark_side_action_committed(SideActionEnum.SCHEDULE_CALLBACK, callback_dt.isoformat())
        now = datetime.now(callback_dt.tzinfo)
        return await self._cp_play_reengagement(callback_scheduled_line(callback_dt, now))

    def _side_action_committed(self, action: SideActionEnum, value: str) -> bool:
        return (action, value) in self._completed_side_actions

    def _mark_side_action_committed(self, action: SideActionEnum, value: str) -> None:
        self._completed_side_actions = self._completed_side_actions | {(action, value)}

    async def _cp_extract_callback_time(self, transcript: str) -> ExtractedCallback | None:
        try:
            async with asyncio.timeout(CALLBACK_EXTRACT_DEADLINE):
                result = await callback_extract_agent.run(
                    f"Расшифровка звонка:\n\n{transcript}",
                    deps=CallbackDeps(current_time=current_business_time()),  # anchor the extractor in LOCAL time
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
                )
        return result.output

    async def _recover_if_recoverable_error(self, error: Any) -> bool:
        if not is_recoverable_provider_error(error):
            if is_transient_server_error(error):
                return await self._escalate_transient_provider_error(error)
            return False
        if recoverable_error_should_reprompt(error):  # Yandex "Empty text"
            attempted_file_search = self.turn.leak_guard.file_search_narrated
            self.turn.leak_guard.reset()  # clear the crashed response's signal so the next turn starts fresh
            kb_query = self._cp_kb_recovery_query(attempted_file_search)
            logger.warning(
                f"{self._cp_label} - unusable provider response (narrated_search={attempted_file_search} "
                f"kb_query={kb_query!r} turns={self._cp_caller_turns}): {error}"
            )
            if kb_query is None:
                # Not a file_search crash → the sticky-empty-text ladder is intact: re-prompt now, reconnect at the cap.
                self._empty_text_streak += 1
                if self._empty_text_streak >= LIMITS.EMPTY_TEXT_RECONNECT_THRESHOLD:
                    return await self._escalate_empty_text_loop(error)
                self._cp_compensate(
                    CompensationEnum.EMPTY_TEXT_REPROMPT,
                    f"streak={self._empty_text_streak}",
                )
            await self._cp_apply_control_tail(
                self.state.waiting_for_initial_greeting,
                produced=False,
                kb_query=kb_query,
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
        self._cp_compensate(
            CompensationEnum.PROVIDER_TRANSIENT_RECONNECT,
            f"error={str(error)[:120]!r}",
        )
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
            return  # same utterance, already routed — ignore the remaining streamed increments
        if self._control_task is not None and not self._control_task.done():
            self._control_task.cancel()  # a newer increment/utterance supersedes an in-flight decision
        self._control_task = asyncio.create_task(self._run_control(messages))

    async def _run_control(self, messages: list[MessageInput]) -> ControlOutcome:
        outcome = await decide_action(
            messages,
            self.assistant_config.teammates,
            self.assistant_config.name,
            self.assistant_config.specialty,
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
                )
        return outcome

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

    def _cp_spawn_control_tail(self, is_greeting: bool, produced: bool, kb_query: str | None) -> None:
        if self._cp_tail_lock is None:
            self._cp_tail_lock = asyncio.Lock()
        self._cp_tail_task = asyncio.create_task(self._cp_run_control_tail(is_greeting, produced, kb_query))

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

    async def _cp_run_control_tail(self, is_greeting: bool, produced: bool, kb_query: str | None) -> None:
        async with self._cp_tail_lock:
            try:
                await self._cp_apply_control_tail(is_greeting, produced, kb_query)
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

    def _cp_response_debt_open(self, armed_at: float) -> bool:
        if self.turn.last_audio_out_monotonic > armed_at or self._cp_self_speech is not None:
            return False
        if self._cp_speech_in_flight:
            return False
        return not (self.state.finalized or self._cp_caller_speaking or self._cp_ending or self._cp_swap_settling)

    async def _cp_tick_response_debt(self) -> None:
        try:
            await self._cp_settle_response_debt()
        except Exception:
            logger.exception(f"{self._cp_label} - response-debt tick failed")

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
            self._cp_owed_since = 0.0  # PAID: the caller heard us
            return
        if ws is None or self.state.finalized:
            self._cp_owed_since = 0.0  # the leg is gone; there is no one left to owe
            return
        if self._cp_caller_speaking or self._cp_ending or self._cp_swap_settling or self._cp_speech_in_flight:
            return  # SUPPRESSED, not paid — dropping the debt here loses the turn the caller is still owed
        now = self.clock.now()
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
            await self._cp_play_reengagement(self._cp_next_filler_line())
            return
        if not self._cp_remedy_attempted:
            self._cp_remedy_attempted = True
            self._cp_compensate(CompensationEnum.RESPONSE_OWED, "first_remedy")
            await self._cp_redrive_answer(ws, dead_turn_recovery_command(), self._cp_pending_caller_text())
            return
        self._cp_owed_since = 0.0
        await self._cp_escalate_unresponsive_session()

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

    async def _cp_apply_control_tail(self, is_greeting: bool, produced: bool, kb_query: str | None) -> None:
        if self.state.monitoring:
            return  # a human has the caller; the AI does not get to speak, route or escalate over them
        if produced:
            self._empty_text_streak = 0  # the session answered → not stuck
            self._reconnect_count = 0
        decision = await self._resolve_pending_control()
        control_acted = decision is not None and decision.acted
        acted_side = False
        for action in decision.actions if decision is not None else []:
            if not self.state.finalized:
                acted_side = await self._cp_dispatch_side_action(action) or acted_side
        if decision is not None and not self.state.finalized and not self._cp_ending:
            await self._apply_control_decision(decision)
        await self._maybe_recover_dead_turn(is_greeting, produced, control_acted, kb_query, side_acted=acted_side)

    async def _cp_drain_side_actions(self) -> None:
        decision = await self._resolve_pending_control()
        for action in decision.actions if decision is not None else []:
            if not self.state.finalized:
                await self._cp_dispatch_side_action(action)

    async def _cp_dispatch_side_action(self, action: SideActionEnum) -> bool:
        executor = {
            SideActionEnum.SCHEDULE_CALLBACK: self._cp_schedule_callback,
        }.get(action)
        return await executor() if executor else False

    async def _apply_control_decision(self, decision: ControlOutcome) -> None:
        if decision.action == ControlAction.ROUTE and decision.target is not None:
            await self._apply_route(decision.target, decision.reason, decision.confidence)
        elif decision.action == ControlAction.END:
            await self._apply_end_decision()
        elif decision.action == ControlAction.ESCALATE:
            await self._apply_escalate_decision()

    async def _apply_end_decision(self) -> None:
        if self.state.finalized or self._cp_ending:
            return
        if self._cp_caller_speaking:
            logger.info(f"{self._cp_label} - deferred END (caller mid-utterance)")
            return
        logger.info(f"{self._cp_label} - CONTROL END → goodbye + hangup")
        if self.provider_ws is not None and not self.state.last_response_heard:
            await self._cp_play_reengagement(GOODBYE_LINE)
        await self._cp_apply_end()

    async def _apply_escalate_decision(self) -> None:
        if self.state.finalized or self._cp_ending:
            return
        if self._cp_caller_speaking:
            logger.info(f"{self._cp_label} - deferred ESCALATE (caller mid-utterance)")
            return
        if not self._cp_can_escalate:
            # Feasibility BEFORE the announcement: promising an operator we cannot reach is the false-confirm bug.
            logger.warning(f"{self._cp_label} - ESCALATE requested but this leg cannot transfer; staying")
            await self._cp_play_reengagement(ESCALATE_UNAVAILABLE_LINE)
            return
        logger.info(f"{self._cp_label} - CONTROL ESCALATE → announce + transfer")
        if self.provider_ws is not None:
            await self._cp_play_reengagement(ESCALATE_LINE)
        await self._cp_apply_escalate()

    async def _apply_route(
        self,
        teammate: TeammateRef,
        reason: str | None = None,
        confidence: float | None = None,
    ) -> None:
        if self._cp_caller_speaking:
            logger.info(f"{self._cp_label} - skipped route to {teammate.name} (caller mid-utterance)")
            return
        if self.transfer_count >= LIMITS.MAX_TRANSFERS_PER_CALL:
            logger.warning(f"{self._cp_label} - ROUTE refused: transfer cap ({LIMITS.MAX_TRANSFERS_PER_CALL}) reached")
            await self._cp_play_reengagement(ROUTE_UNAVAILABLE_LINE)
            return
        async with db_context() as db:
            target_config = await CallService(db).load_assistant_config(
                teammate.assistant_id, self.assistant_config.workspace_id
            )
        if target_config is None or target_config.team_id != self.assistant_config.team_id:
            logger.warning(f"{self._cp_label} - ROUTE refused: {teammate.name} is not on this team")
            await self._cp_play_reengagement(ROUTE_UNAVAILABLE_LINE)
            return
        self._cp_on_caller_turn()
        await asyncio.gather(self._cp_supersede_playback(), self._cp_prewarm_tools(target_config))
        self.clock.release_audible()  # the superseded tail was dropped at the carrier: it will never be heard
        await self._cp_swap(target_config, reason, confidence)
        self.transfer_count += 1
        self._routed_this_utterance = True
        logger.info(f"{self._cp_label} - *** CONTROL ROUTE -> {target_config.name} ***")
        self._pending_post_swap_reply = self.provider_ws is not None and not self._cp_caller_speaking
        if not self._pending_post_swap_reply:
            logger.info(f"{self._cp_label} - skipped post-swap response.create (caller speaking)")
        if self._post_swap_fallback_task is not None and not self._post_swap_fallback_task.done():
            self._post_swap_fallback_task.cancel()  # a prior swap's timer — supersede it
        # Armed even with no reply pending: it is also what bounds the steering freeze if no ack ever lands.
        self._post_swap_fallback_task = asyncio.create_task(self._post_swap_reply_fallback())

    async def _post_swap_reply_fallback(self) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await self.clock.wait(TIMEOUTS.SESSION_UPDATED_ACK)
            if self._pending_post_swap_reply:
                self._cp_compensate(
                    CompensationEnum.POST_SWAP_REPLY_FALLBACK,
                    "specialist_silent_after_swap",
                )
            await self._cp_fire_pending_post_swap_reply()  # no-op if session.updated already drove the reply

    async def _cp_fire_pending_post_swap_reply(self) -> None:
        self._cp_settled_tool_generation = self._cp_tool_generation()
        task = self._post_swap_fallback_task
        if task is not None and task is not asyncio.current_task():
            task.cancel()  # settled → the fallback timer has nothing left to bound
        if not self._pending_post_swap_reply:
            return
        self._pending_post_swap_reply = False
        if not self._reflex_session_live or self._cp_caller_speaking:
            return
        await self.provider_ws.send(orjson.dumps({"type": "response.create"}).decode())
