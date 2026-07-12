import asyncio
import contextlib
import logging
from abc import ABC, abstractmethod
from typing import Any

import orjson

from src.ai.agents.control_agent import ControlAction
from src.ai.control import ControlOutcome, decide_action
from src.ai.models import DEFAULT_AGENT_MODEL
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.constants import (
    EMPTY_TEXT_RECONNECT_THRESHOLD,
    MAX_SESSION_RECONNECTS,
    MAX_TRANSFERS_PER_CALL,
    RECONNECT_SUMMARY_TURNS,
    TIMEOUTS,
)
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.provider import (
    connect_realtime_ws,
    is_recoverable_provider_error,
    recoverable_error_should_reprompt,
)
from src.handlers.call_helpers.response_output import dead_turn_recovery_command
from src.handlers.call_helpers.turn_engine import TurnEngine
from src.infrastructure.db import db_context
from src.infrastructure.speechkit import synthesize_speech
from src.schemas.call import AssistantConfig, TeammateRef
from src.services.call import CallService
from src.services.cost_tracking import CostService

logger = logging.getLogger(__name__)

GOODBYE_LINE = "Спасибо за обращение, всего доброго!"  # injected (SpeechKit) when the caller ends the call
IDLE_REENGAGE_LINE = "Вы всё ещё на связи? Могу ли чем-то помочь?"  # single check-in a LEAD before the hangup
IDLE_FAREWELL_LINE = "Не слышу вас — если что, перезвоните. Всего доброго!"  # spoken before the silence hangup; neutral on WHY it's quiet
RECONNECT_BRIDGE_LINE = "Секунду, восстанавливаю связь."  # SpeechKit-injected while a fresh Yandex session opens
RECONNECT_SUMMARY_PREAMBLE = (  # folded into the reconnected session's system prompt to resume WITHOUT re-greeting
    "Связь с моделью на секунду прервалась и восстановлена. НЕ здоровайся заново, не представляйся и не упоминай "
    "сбой — просто продолжи разговор и ответь на ПОСЛЕДНЮЮ реплику собеседника. Краткая история разговора до сбоя:"
)


class ControlPlaneMixin(ABC):
    """Shared realtime-event core for the browser + telephony handlers: route/end/escalate control plane
    plus the recovery paths that used to be maintained twice (dead-turn re-prompt, recoverable errors).
    """

    assistant_config: AssistantConfig
    provider_ws: Any
    state: Any
    realtime: Any
    system_message: str
    turn: TurnEngine
    transfer_count: int = 0
    _cp_label: str  # leg-provided data (not behavior): log prefix, cost/DB call id, and the leg's audio sample rate
    _cp_cost_call_id: Any
    _cp_audio_rate: int
    _dead_turn_recovered: bool = False
    _control_task: asyncio.Task[Any] | None = None
    _last_control_caller_msg: str | None = None
    _routed_this_utterance: bool = False
    _idle_reengaged: bool = False  # True once the single silence check-in fired; reset on a genuine caller turn
    _idle_nudge_in_flight: bool = False
    _pending_post_swap_reply: bool = False  # drive the specialist's first reply on the swap's session.updated ack
    _post_swap_fallback_task: asyncio.Task[Any] | None = None
    _empty_text_streak: int = 0  # consecutive Yandex "Empty text" errors; reset on any produced turn
    _reconnect_count: int = 0  # mid-call session reconnects performed so far (capped by MAX_SESSION_RECONNECTS)
    _reconnect_requested: bool = False  # set by the error path; the receive loop performs the reconnect between frames

    # Host-handler contract — the per-leg hooks the shared control plane calls. Declared abstract so a forgotten
    # implementation fails at CONSTRUCTION (object.__new__ raises on a leftover abstractmethod), not on a rare
    # runtime branch. _cp_ending is NOT abstract — it has a default below (telephony overrides it).
    @property
    @abstractmethod
    def _cp_caller_speaking(self) -> bool: ...

    @abstractmethod
    def _cp_mark_activity(self) -> None: ...

    @abstractmethod
    async def _cp_swap(self, target_config: AssistantConfig) -> None: ...

    @abstractmethod
    async def _cp_drain_playback(self) -> None: ...

    @abstractmethod
    async def _cp_apply_end(self) -> None: ...

    @abstractmethod
    async def _cp_apply_escalate(self) -> None: ...

    @abstractmethod
    async def _cp_persist_assistant_line(self, text: str) -> None: ...

    @abstractmethod
    async def _cp_emit_pcm(self, pcm: bytes, rate: int) -> None: ...

    @abstractmethod
    async def _cp_dispatch_provider_event(self, raw_message: str) -> None: ...

    @property
    def _cp_ending(self) -> bool:
        return False  # telephony overrides with hangup_state.requested; the playground has no separate hangup phase

    @property
    def _cp_can_reconnect(self) -> bool:
        return False  # web + telephony override True; a leg that can't reconnect ends after the empty-text cap

    @property
    def _reflex_session_live(self) -> bool:
        return not self.state.finalized and not self._cp_ending and self.provider_ws is not None

    async def _cp_on_receive_fatal(self) -> None:
        return  # default (web): the browser-receive finally finalizes; telephony overrides to finalize_call_once()

    async def _cp_pump_provider(self) -> None:
        # Drive the provider socket: forward each frame via the per-leg dispatch hook, and when a mid-call reconnect
        # is requested, leave the dead iterator and rebind to the fresh socket (reconnect runs BETWEEN frames).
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
        # Shared teardown → reopen → resume-without-re-greeting. The two genuine per-leg deltas are hooks:
        # _cp_send_reconnect_config (how config reaches the fresh socket) and _cp_on_reopen_failure (how to end).
        self._reconnect_requested = False
        self._reconnect_count += 1
        self._empty_text_streak = 0
        logger.warning(
            f"{self._cp_label} - reconnecting realtime session ({self._reconnect_count}/{MAX_SESSION_RECONNECTS})"
        )

        # Capture the resume context BEFORE the bridge line is spoken: _cp_play_reengagement persists an assistant
        # message, which would otherwise mask the last caller turn (pending→None) and poison the summary tail.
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
            ws_url, ws_headers = self.realtime.connection_params(self.assistant_config.llm_model)
            ws = await connect_realtime_ws(ws_url, ws_headers)
            await self._cp_send_reconnect_config(ws, augmented)  # VAD on; NO greeting; summary folded in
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
        # A completed transcribed caller utterance: re-arm the idle check-in AND re-allow one dead-turn re-prompt.
        self._cp_mark_activity()
        self._dead_turn_recovered = False
        self._idle_reengaged = False

    def _cp_on_caller_speech(self) -> None:
        # Caller started speaking (barge-in / re-engagement): re-arm the check-in + clock but NOT the dead-turn flag —
        # only a completed transcript counts as a real turn for that. Callers keep the _idle_nudge_in_flight echo
        # guard inline ABOVE this call, so the assistant's own audio echoing back never re-arms anything.
        self._cp_mark_activity()
        self._idle_reengaged = False

    async def _maybe_recover_dead_turn(self, is_greeting: bool, produced: bool, control_acted: bool) -> None:
        if (
            is_greeting
            or produced
            or control_acted
            or self._dead_turn_recovered
            or not self._reflex_session_live
            or self._cp_caller_speaking
        ):
            return
        self._dead_turn_recovered = True
        logger.warning(f"{self._cp_label} - dead turn (no spoken answer), re-prompting for a direct reply")
        await self.provider_ws.send(orjson.dumps(dead_turn_recovery_command()).decode())

    async def _maybe_idle_reengage(self, elapsed_silence: float, silence_timeout: float) -> None:
        # ONE re-engagement check-in a LEAD before the silence hangup. Silence is measured from the last
        # delivered turn (caller OR assistant audio), so a caller still thinking after an open question isn't
        # nagged. The spoken goodbye at the timeout itself is handled by the silence monitor via _cp_speak_farewell.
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

    async def _cp_play_pcm(self, pcm: bytes, rate: int) -> None:
        self._idle_nudge_in_flight = True
        try:
            await self._cp_emit_pcm(pcm, rate)
        finally:
            self._idle_nudge_in_flight = False

    async def _cp_play_reengagement(self, text: str) -> None:
        try:
            voice = getattr(self.assistant_config.voice, "value", self.assistant_config.voice)
            amplua = getattr(self.assistant_config.amplua, "value", self.assistant_config.amplua)
            pcm = await synthesize_speech(text, voice, amplua, sample_rate=self._cp_audio_rate)
        except Exception:
            logger.exception(f"{self._cp_label} - idle re-engagement synth failed")
            return  # nothing was spoken → don't leave a phantom transcript line the caller never heard
        await self._cp_persist_assistant_line(text)
        await self._cp_play_pcm(pcm, self._cp_audio_rate)

    async def _recover_if_recoverable_error(self, error: Any) -> bool:
        if not is_recoverable_provider_error(error):
            return False
        if recoverable_error_should_reprompt(error):  # Yandex "Empty text"
            self._empty_text_streak += 1
            if self._empty_text_streak >= EMPTY_TEXT_RECONNECT_THRESHOLD:
                return await self._escalate_empty_text_loop(error)
            logger.warning(
                f"{self._cp_label} - recoverable empty-text (streak {self._empty_text_streak}), re-prompting"
            )
            await self._maybe_recover_dead_turn(
                self.state.waiting_for_initial_greeting,
                produced=False,
                control_acted=False,
            )
            return True
        logger.warning(f"{self._cp_label} - recoverable provider error, continuing: {error}")
        return True

    async def _escalate_empty_text_loop(self, error: Any) -> bool:
        if self._cp_can_reconnect and self._reconnect_count < MAX_SESSION_RECONNECTS:
            logger.warning(
                f"{self._cp_label} - empty-text loop (streak {self._empty_text_streak}) → reconnect requested"
            )
            self._reconnect_requested = True
            return True
        logger.error(
            f"{self._cp_label} - empty-text loop persists (reconnects={self._reconnect_count}) → ending: {error}"
        )
        return False

    def _cp_pending_caller_text(self) -> str | None:
        # Latest caller utterance still awaiting an answer (re-driven after a reconnect); None if the assistant spoke last.
        for msg in reversed(self.state.messages):
            if msg.speaker == SpeakerEnum.CALLER:
                return msg.content
            if msg.speaker == SpeakerEnum.ASSISTANT:
                return None
        return None

    def _build_reconnect_summary(self) -> str:
        # Deterministic (no LLM) tail summary. Assistant history can't be replayed as WS items (Yandex rejects them),
        # so it rides in the system prompt instead — see reconnect_system_message.
        tail = [m for m in self.state.messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]
        return "\n".join(
            f"{'Клиент' if m.speaker == SpeakerEnum.CALLER else 'Ассистент'}: {m.content}"
            for m in tail[-RECONNECT_SUMMARY_TURNS:]
        )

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
        self._last_control_caller_msg = None
        self._routed_this_utterance = False

    async def _cp_apply_control_tail(self, is_greeting: bool, produced: bool) -> None:
        if produced:
            self._empty_text_streak = 0  # the session answered → not stuck
        decision = await self._resolve_pending_control()
        control_acted = decision is not None and decision.acted
        if decision is not None and not self.state.finalized and not self._cp_ending:
            await self._apply_control_decision(decision)
        await self._maybe_recover_dead_turn(is_greeting, produced, control_acted)

    async def _apply_control_decision(self, decision: ControlOutcome) -> None:
        if decision.action == ControlAction.ROUTE and decision.target is not None:
            await self._apply_route(decision.target)
        elif decision.action == ControlAction.END:
            await self._apply_end_decision()
        elif decision.action == ControlAction.ESCALATE:
            await self._cp_apply_escalate()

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

    async def _apply_route(self, teammate: TeammateRef) -> None:
        if self._cp_caller_speaking:
            logger.info(f"{self._cp_label} - skipped route to {teammate.name} (caller mid-utterance)")
            return
        if self.transfer_count >= MAX_TRANSFERS_PER_CALL:
            return
        async with db_context() as db:
            target_config = await CallService(db).load_assistant_config(
                teammate.assistant_id, self.assistant_config.workspace_id
            )
        if target_config is None or target_config.team_id != self.assistant_config.team_id:
            return  # guardrail: never swap to another team's assistant
        self._cp_on_caller_turn()
        await self._cp_drain_playback()
        await self._cp_swap(target_config)
        self.transfer_count += 1
        self._routed_this_utterance = True
        logger.info(f"{self._cp_label} - *** CONTROL ROUTE -> {target_config.name} ***")
        self._pending_post_swap_reply = self.provider_ws is not None and not self._cp_caller_speaking
        if self._pending_post_swap_reply:
            if self._post_swap_fallback_task is not None and not self._post_swap_fallback_task.done():
                self._post_swap_fallback_task.cancel()  # a prior swap's timer — supersede it
            self._post_swap_fallback_task = asyncio.create_task(self._post_swap_reply_fallback())
        else:
            logger.info(f"{self._cp_label} - skipped post-swap response.create (caller speaking)")

    async def _post_swap_reply_fallback(self) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(TIMEOUTS.POST_SWAP_ACK_TIMEOUT)
            await self._cp_fire_pending_post_swap_reply()  # no-op if session.updated already drove the reply

    async def _cp_fire_pending_post_swap_reply(self) -> None:
        if not self._pending_post_swap_reply:
            return
        self._pending_post_swap_reply = False
        task = self._post_swap_fallback_task
        if task is not None and task is not asyncio.current_task():
            task.cancel()  # session.updated beat the fallback timer → cancel it
        if not self._reflex_session_live or self._cp_caller_speaking:
            return
        await self.provider_ws.send(orjson.dumps({"type": "response.create"}).decode())
