import asyncio
import contextlib
import logging
from abc import ABC, abstractmethod
from datetime import datetime
from time import monotonic
from typing import Any

import orjson

from src.ai.agents.callback_extract_agent import CallbackDeps, ExtractedCallback, callback_extract_agent
from src.ai.agents.control_agent import ControlAction, SideActionEnum
from src.ai.control import ControlOutcome, decide_action
from src.ai.models import DEFAULT_AGENT_MODEL, DEFAULT_REALTIME_MODEL, get_chat_model
from src.config import CONFIG
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.constants import (
    EMPTY_TEXT_RECONNECT_THRESHOLD,
    MAX_SESSION_RECONNECTS,
    MAX_TRANSFERS_PER_CALL,
    RECONNECT_SUMMARY_TURNS,
    TIMEOUTS,
)
from src.handlers.call_helpers.knowledge_retrieval import retrieve_kb_answer
from src.handlers.call_helpers.messages import MessageInput, is_self_echo
from src.handlers.call_helpers.provider import (
    connect_realtime_ws,
    is_recoverable_provider_error,
    recoverable_error_should_reprompt,
)
from src.handlers.call_helpers.response_output import dead_turn_recovery_command
from src.handlers.call_helpers.turn_engine import PCM16_BYTES_PER_SAMPLE, TurnEngine
from src.infrastructure.db import db_context
from src.infrastructure.speechkit import synthesize_speech
from src.schemas.call import AssistantConfig, TeammateRef
from src.services.call import CallService
from src.services.cost_tracking import CostService
from src.utils.time_utils import current_business_time, parse_local_future_iso

logger = logging.getLogger(__name__)

GOODBYE_LINE = "Спасибо за обращение, всего доброго!"  # injected (SpeechKit) when the caller ends the call
ESCALATE_LINE = "Секунду, соединяю вас с оператором, оставайтесь на линии."  # announced before an escalate transfer
ESCALATE_UNAVAILABLE_LINE = "Сейчас не могу соединить с оператором, но постараюсь помочь."  # no gendered form
ROUTE_UNAVAILABLE_LINE = "Подключить специалиста не получилось, но постараюсь помочь."  # no gendered form
TRANSFER_NO_ANSWER_LINE = "Сотрудник сейчас не отвечает. Давайте продолжим, я постараюсь помочь."
IDLE_REENGAGE_LINE = "Вы всё ещё на связи? Могу ли чем-то помочь?"  # single check-in a LEAD before the hangup
IDLE_FAREWELL_LINE = "Не слышу вас — если что, перезвоните. Всего доброго!"  # spoken before the silence hangup; neutral on WHY it's quiet
KB_FILLER_LINE = "Секунду, посмотрю."  # spoken WHILE off-band KB retrieval runs, so a KB turn isn't dead air
KB_UNAVAILABLE_LINE = "Уточню это и вернусь к вам."  # spoken if off-band KB retrieval fails, so the turn isn't dead
CALLBACK_FILLER_LINE = "Секунду, оформлю обратный звонок."  # spoken WHILE the datetime is extracted off-band
CALLBACK_SCHEDULED_LINE = "Готово, перезвоним вам в назначенное время."  # spoken only after the callback is created
CALLBACK_UNAVAILABLE_LINE = "Не получилось записать звонок, уточните, пожалуйста, дату и время."  # no valid time
CALLBACK_EXTRACT_DEADLINE = 6.0  # hard cap on the off-band datetime extraction (matches the KB budget)
CONTEXT_PREFIX = "[КОНТЕКСТ — не от собеседника]:"  # marks injected facts so the model never reads them aloud
WHISPER_PREFIX = "[УКАЗАНИЕ СУПЕРВАЙЗЕРА — не от собеседника, учти это в следующем ответе]:"
RECONNECT_BRIDGE_LINE = "Секунду, восстанавливаю связь."  # SpeechKit-injected while a fresh Yandex session opens
RECONNECT_SUMMARY_PREAMBLE = (  # folded into the reconnected session's system prompt to resume WITHOUT re-greeting
    "Связь с моделью на секунду прервалась и восстановлена. НЕ здоровайся заново, не представляйся и не упоминай "
    "сбой — просто продолжи разговор и ответь на ПОСЛЕДНЮЮ реплику собеседника. Краткая история разговора до сбоя:"
)


class ControlPlaneMixin(ABC):
    """Shared realtime-event core for the browser + telephony handlers: route/end/escalate control plane
    plus the recovery paths that used to be maintained twice (dead-turn re-prompt, recoverable errors).

    Why here and not as model tools: the Yandex realtime model can't be trusted to call tools reliably or be steered
    (forced tool_choice / response.create ignored, input_audio_buffer.clear kills the session), so end/route/escalate,
    the builtin writes, and KB retrieval run off-band instead. This is a COMPENSATION layer with a REVISIT TRIGGER —
    if realtime tool-calling becomes reliable + steerable, some of it (the KB search-decision first) can move back
    on-model. Treat these as deliberate trade-offs, not quirks.

    Action behavioral contract — every off-band action here obeys it; reversibility tiers the confirmation style:
    - P1 commit-on-settle: hold the caller's LATEST value, commit once they've settled — never the first mention.
    - P2 read-back before irreversible writes; reversible actions (route soft-swap, KB read) get implicit grounding.
    - P3 two-stage ack: an instant filler ack (heard, not done) then a firm confirmation — never a silent gap.
    - P4 one confirmation per action: the control plane speaks it, so the model must not also claim it did it.
    - P5 settle keys off the control classifier + defer-if-speaking, not a fixed timer.
    """

    assistant_config: AssistantConfig
    provider_ws: Any
    state: Any
    realtime: Any
    system_message: str
    turn: TurnEngine
    clock: ConversationClock
    transfer_count: int = 0
    _cp_label: str
    _cp_cost_call_id: Any
    _cp_audio_rate: int
    _cp_chunk_seconds: float
    _cp_playback_lead_seconds: float
    _dead_turn_recovered: bool = False
    _control_task: asyncio.Task[Any] | None = None
    _cp_tail_task: asyncio.Task[Any] | None = None
    _cp_tail_lock: asyncio.Lock | None = None
    _last_control_caller_msg: str | None = None
    _routed_this_utterance: bool = False
    _idle_reengaged: bool = False
    _cp_self_speech: str | None = None
    _cp_self_speech_aborted: bool = False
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

    @property
    @abstractmethod
    def _cp_caller_speaking(self) -> bool: ...

    @abstractmethod
    def _cp_tool_generation(self) -> int: ...

    @abstractmethod
    async def _cp_prewarm_tools(self, target_config: AssistantConfig) -> None: ...

    @property
    def _cp_swap_settling(self) -> bool:
        return self._cp_tool_generation() != self._cp_settled_tool_generation

    def _cp_mark_activity(self) -> None:
        self.clock.mark_activity()

    def _cp_elapsed_silence(self) -> float:
        return self.clock.elapsed_silence()

    @abstractmethod
    async def _cp_swap(
        self,
        target_config: AssistantConfig,
        reason: str | None = None,
        confidence: float | None = None,
    ) -> None: ...

    @abstractmethod
    async def _cp_drain_playback(self) -> None: ...

    @abstractmethod
    async def _cp_apply_end(self) -> None: ...

    @abstractmethod
    async def _cp_apply_escalate(self) -> None: ...

    @abstractmethod
    async def _cp_persist_assistant_line(self, text: str) -> None: ...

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
    def _cp_can_reconnect(self) -> bool:
        return False  # web + telephony override True; a leg that can't reconnect ends after the empty-text cap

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
                break  # socket closed with no reconnect pending → done
            if not self.state.finalized:
                await self._cp_reconnect_session()

    async def _cp_reconnect_session(self) -> None:
        self._reconnect_requested = False
        self._reconnect_count += 1
        self._empty_text_streak = 0
        logger.warning(
            f"{self._cp_label} - reconnecting realtime session ({self._reconnect_count}/{MAX_SESSION_RECONNECTS})"
        )

        pending = self._cp_pending_caller_text()
        augmented = self.reconnect_system_message(self.system_message)

        await self._cp_play_reengagement(RECONNECT_BRIDGE_LINE)  # bridge the audio gap on the caller-facing leg

        old = self.provider_ws
        self.provider_ws = None  # drop forwarded caller audio until the fresh session is fully configured
        if old is not None:
            with contextlib.suppress(Exception):
                await old.close()

        self.turn = TurnEngine()
        self._cp_reset_pending_control()  # a decision computed against the dead session must not apply on the fresh one
        self.state.waiting_for_initial_greeting = False
        self._dead_turn_recovered = False
        self._idle_reengaged = False

        try:
            ws_url, ws_headers = self.realtime.connection_params(DEFAULT_REALTIME_MODEL)
            ws = await connect_realtime_ws(ws_url, ws_headers)
            await self._cp_send_reconnect_config(ws, augmented)  # VAD on; NO greeting; summary folded in
            await self._cp_inject_call_facts(ws)  # provider_ws is still None here — inject into the fresh socket
            if pending:
                await self._drive_caller_turn(ws, pending)  # re-drive the unanswered caller turn so the model resumes
            self.provider_ws = ws  # publish LAST — audio only reaches a fully-configured, re-driven session
        except Exception:
            logger.exception(f"{self._cp_label} - reconnect could not resume a fresh session → ending")
            await self._cp_on_reopen_failure()

    async def _drive_caller_turn(self, ws: Any, text: str) -> None:
        item = {
            "type": "conversation.item.create",
            "item": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]},
        }
        await ws.send(orjson.dumps(item).decode())
        await ws.send(orjson.dumps({"type": "response.create"}).decode())

    async def _cp_send_reconnect_config(self, ws: Any, system_message: str) -> None:
        raise NotImplementedError  # reconnecting legs override; only reached when _cp_can_reconnect is True

    async def _cp_on_reopen_failure(self) -> None:
        self.state.finalized = True  # safe default end; telephony overrides to finalize_call_once()

    def _cp_on_caller_turn(self) -> None:
        self._cp_caller_turns += 1
        if self._cp_self_speech is not None:
            self._cp_self_speech_aborted = True
            self.clock.release_audible()
        self._cp_mark_activity()
        self._dead_turn_recovered = False
        self._idle_reengaged = False

    def _cp_on_caller_speech(self) -> None:
        self._cp_caller_turns += 1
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
            or control_acted
            or self._cp_swap_settling
            or self._dead_turn_recovered
            or not self._reflex_session_live
            or self._cp_caller_speaking
        ):
            return
        self._dead_turn_recovered = True
        if kb_query is not None:
            logger.warning(f"{self._cp_label} - KB turn unanswered by the model → off-band retrieval for {kb_query!r}")
            if await self._cp_retrieve_and_speak_kb(kb_query):
                return
        elif side_acted:
            return  # a side-action already spoke this turn → not a dead turn, no re-prompt
        logger.warning(f"{self._cp_label} - dead turn (no spoken answer), re-prompting for a direct reply")
        await self.provider_ws.send(orjson.dumps(dead_turn_recovery_command()).decode())

    async def _maybe_idle_reengage(self, elapsed_silence: float, silence_timeout: float) -> None:
        if self._idle_reengaged or not self._reflex_session_live or self._cp_caller_speaking:
            return
        nudge_at = silence_timeout - TIMEOUTS.IDLE_REENGAGE_LEAD
        if nudge_at < TIMEOUTS.IDLE_REENGAGE_MIN_SILENCE or elapsed_silence < nudge_at:
            return  # too short a timeout to leave room for a check-in, or not idle long enough yet
        self._idle_reengaged = True
        logger.info(f"{self._cp_label} - caller idle {elapsed_silence:.0f}s → re-engagement check-in")
        await self._cp_play_reengagement(IDLE_REENGAGE_LINE)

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
            self.clock.hold_audible_for(clip_seconds + TIMEOUTS.IDLE_ECHO_TAIL)
            self._cp_self_speech_aborted = False
            chunk = int(rate * PCM16_BYTES_PER_SAMPLE * self._cp_chunk_seconds)
            try:
                started = monotonic()
                sent_seconds = 0.0
                for start in range(0, len(pcm), chunk):
                    if self._cp_playback_stopped or generation != self._cp_playback_generation:
                        break  # finalized, hanging up, the caller talked over us, or a newer clip pre-empted
                    piece = pcm[start : start + chunk]
                    await self._cp_send_audio_chunk(piece, rate)
                    sent_seconds += len(piece) / (rate * PCM16_BYTES_PER_SAMPLE)
                    delay = started + sent_seconds - self._cp_playback_lead_seconds - monotonic()
                    if delay > 0:
                        await asyncio.sleep(delay)
                if generation == self._cp_playback_generation:
                    await asyncio.sleep(TIMEOUTS.IDLE_ECHO_TAIL)  # hold the echo guard through the round-trip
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
        try:
            pcm = await synthesize_speech(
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
        await self._cp_persist_assistant_line(text)
        await self._cp_play_pcm(pcm, self._cp_audio_rate, text)
        return True

    def _cp_kb_recovery_query(self, attempted_file_search: bool) -> str | None:
        if not attempted_file_search or not self._cp_vector_store_id:
            return None
        return self._cp_pending_caller_text()

    async def _cp_retrieve_and_speak_kb(self, query: str) -> bool:
        vector_store_id = self._cp_vector_store_id
        retrieval = (
            asyncio.create_task(
                retrieve_kb_answer(
                    query,
                    vector_store_id,
                    DEFAULT_REALTIME_MODEL,
                    self._build_transcript_tail(),
                )
            )
            if vector_store_id
            else None
        )
        await self._cp_play_reengagement(KB_FILLER_LINE)  # spoken while retrieval runs in parallel
        result = await retrieval if retrieval is not None else None
        if result is not None and (result.input_tokens or result.output_tokens or result.tool_tokens):
            with contextlib.suppress(Exception):
                await CostService.record_chat_completion(
                    self.assistant_config.workspace_id,
                    self._cp_cost_call_id,
                    CostCategoryEnum.KB_RETRIEVAL,
                    get_chat_model(DEFAULT_REALTIME_MODEL),
                    result.input_tokens,
                    result.output_tokens,
                    tool_tokens=result.tool_tokens,
                    file_search_requests=result.file_search_calls,
                )
        answer = result.answer if result is not None else None
        return await self._cp_play_reengagement(answer or KB_UNAVAILABLE_LINE)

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
        return await self._cp_play_reengagement(CALLBACK_SCHEDULED_LINE)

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
            return False
        if recoverable_error_should_reprompt(error):  # Yandex "Empty text"
            attempted_file_search = self.turn.leak_guard.file_search_narrated
            self.turn.leak_guard.reset()  # clear the crashed response's signal so the next turn starts fresh
            kb_query = self._cp_kb_recovery_query(attempted_file_search)
            if kb_query is None:
                # Not a file_search crash → the sticky-empty-text ladder is intact: re-prompt now, reconnect at the cap.
                self._empty_text_streak += 1
                if self._empty_text_streak >= EMPTY_TEXT_RECONNECT_THRESHOLD:
                    return await self._escalate_empty_text_loop(error)
                logger.warning(
                    f"{self._cp_label} - recoverable empty-text (streak {self._empty_text_streak}), re-prompting"
                )
            await self._cp_apply_control_tail(
                self.state.waiting_for_initial_greeting, produced=False, kb_query=kb_query
            )
            return True
        logger.warning(f"{self._cp_label} - recoverable provider error, continuing: {error}")
        return True

    async def _escalate_empty_text_loop(self, error: Any) -> bool:
        if self._cp_can_reconnect and self._reconnect_count < MAX_SESSION_RECONNECTS:
            logger.warning(
                f"{self._cp_label} - empty-text loop (streak {self._empty_text_streak}) → reconnect requested"
            )
            await self._cp_drain_side_actions()
            self._reconnect_requested = True
            return True
        logger.error(
            f"{self._cp_label} - empty-text loop persists (reconnects={self._reconnect_count}) → ending: {error}"
        )
        return False

    def _cp_pending_caller_text(self) -> str | None:
        for msg in reversed(self.state.messages):
            if msg.speaker == SpeakerEnum.CALLER:
                return msg.content
            if msg.speaker == SpeakerEnum.ASSISTANT:
                return None
        return None

    def _build_transcript_tail(self, turns: int = RECONNECT_SUMMARY_TURNS) -> str:
        tail = [m for m in self.state.messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]
        return "\n".join(
            f"{'Клиент' if m.speaker == SpeakerEnum.CALLER else 'Ассистент'}: {m.content}" for m in tail[-turns:]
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
        new_utterance = not (prev and last_caller.startswith(prev))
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
            self.assistant_config.description,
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

    async def _cp_apply_control_tail(self, is_greeting: bool, produced: bool, kb_query: str | None) -> None:
        if produced:
            self._empty_text_streak = 0  # the session answered → not stuck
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
        if self.transfer_count >= MAX_TRANSFERS_PER_CALL:
            logger.warning(f"{self._cp_label} - ROUTE refused: transfer cap ({MAX_TRANSFERS_PER_CALL}) reached")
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
        await asyncio.gather(self._cp_drain_playback(), self._cp_prewarm_tools(target_config))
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
            await asyncio.sleep(TIMEOUTS.POST_SWAP_ACK_TIMEOUT)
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
