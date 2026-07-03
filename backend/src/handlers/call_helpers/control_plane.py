import asyncio
import contextlib
import logging
from typing import Any

import orjson

from src.ai.agents.control_agent import ControlAction
from src.ai.control import ControlOutcome, decide_action
from src.ai.models import DEFAULT_AGENT_MODEL
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.constants import MAX_TRANSFERS_PER_CALL
from src.handlers.call_helpers.messages import MessageInput
from src.infrastructure.db import db_context
from src.schemas.call import AssistantConfig, TeammateRef
from src.services.call import CallService
from src.services.cost_tracking import CostService

logger = logging.getLogger(__name__)

END_CONFIRM_INSTRUCTION = (
    "Собеседник, похоже, прощается или разговор подходит к концу. Не прощайся и не завершай разговор — "
    "вместо этого коротко и естественно спроси, нужна ли ещё помощь "
    "(например: «Хорошо! Подскажите, могу ли ещё чем-то помочь?»). Скажи только это, одним коротким вопросом."
)


def _same_utterance(a: str | None, b: str | None) -> bool:
    # Yandex re-emits one utterance as growing prefixes (and occasional exact duplicates).
    return bool(a and b and (b.startswith(a) or a.startswith(b)))


class ControlPlaneMixin:
    """Shared route/end/escalate control-plane lifecycle for the realtime handlers (browser + telephony).

    A text model decides per caller turn; the host applies the decision deterministically. The host sets the
    attributes below in its __init__ and implements the hooks:
      attrs : assistant_config, provider_ws, transfer_count, _control_task, _last_control_caller_msg, _routed_this_utterance
      props : _cp_label (log tag) · _cp_caller_speaking (gates the post-swap response.create) ·
              _cp_cost_call_id (UUID to bill the decision against, None for the workspace-scoped playground)
      coros : _cp_swap(target_config) (swap the active assistant + notify the client) · _apply_end() · _apply_escalate()
    """

    assistant_config: AssistantConfig
    provider_ws: Any
    transfer_count: int
    _control_task: asyncio.Task[Any] | None
    _last_control_caller_msg: str | None
    _routed_this_utterance: bool
    _end_pending: bool = False
    _end_armed_msg: str | None = None  # the utterance that armed the confirm — it must not also "confirm" it

    def _launch_control_decision(self, messages: list[MessageInput]) -> None:
        # Route at most once per caller utterance. The realtime model streams ONE utterance as growing-prefix
        # transcripts, and the coordinator may ack a partial mid-utterance (applying a route + swap). Without
        # this guard, the remaining increments re-decide with the specialist now current and ping-pong the
        # caller back to the coordinator. A genuinely new utterance does NOT extend the previous → routing reopens.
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

    async def _apply_control_decision(self, decision: ControlOutcome) -> None:
        if decision.action != ControlAction.END:
            self._end_pending = False  # a live non-goodbye turn cancels a pending end-confirmation
            self._end_armed_msg = None
        if decision.action == ControlAction.ROUTE and decision.target is not None:
            await self._apply_route(decision.target)
        elif decision.action == ControlAction.END:
            await self._apply_end_decision()
        elif decision.action == ControlAction.ESCALATE:
            await self._apply_escalate()

    async def _apply_end_decision(self) -> None:
        cur = self._last_control_caller_msg
        if self._end_pending:
            if _same_utterance(self._end_armed_msg, cur):
                # A growing-prefix/duplicate re-decision of the SAME goodbye is not the caller's answer to the
                # confirm question — keep waiting for a genuinely new turn.
                logger.info(f"{self._cp_label} - END re-decided by the arming utterance — still awaiting confirmation")
                return
            await self._apply_end()  # caller confirmed after the re-prompt → really end
            return
        if not await self._confirm_before_end():  # a stray/bystander goodbye can't hang up — ask first
            return  # confirm undeliverable (caller mid-utterance / no ws) — defer; the next transcript re-decides
        self._end_pending = True
        self._end_armed_msg = cur

    async def _confirm_before_end(self) -> bool:
        if self.provider_ws and not self._cp_caller_speaking:
            logger.info(f'{self._cp_label} - CONTROL END → confirm ("нужна ли ещё помощь?") before hangup')
            payload = {"type": "response.create", "response": {"instructions": END_CONFIRM_INSTRUCTION}}
            await self.provider_ws.send(orjson.dumps(payload).decode())
            return True
        logger.info(f"{self._cp_label} - deferred end-confirmation (caller speaking / no ws)")
        return False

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
        await self._cp_swap(target_config)
        self.transfer_count += 1
        self._routed_this_utterance = True
        logger.info(f"{self._cp_label} - *** CONTROL ROUTE -> {target_config.name} ***")
        # Cooperate with server VAD: only drive the specialist's reply if the caller isn't mid-utterance — a
        # forced response.create during a barge-in collides with the server turn machine.
        if self.provider_ws and not self._cp_caller_speaking:
            await self.provider_ws.send(orjson.dumps({"type": "response.create"}).decode())
        else:
            logger.info(f"{self._cp_label} - skipped post-swap response.create (caller speaking)")
