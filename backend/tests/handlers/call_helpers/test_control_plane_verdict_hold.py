import asyncio
from unittest.mock import AsyncMock, Mock

import orjson
import pytest
from pydantic_ai.usage import RunUsage
from sqlalchemy import select

from src.ai.agents.control_agent import CallerIntentEnum, ControlAction, SideActionEnum
from src.ai.control import ControlOutcome, IntentOutcome, with_caller_intent
from src.enums.assistant import EndpointReasonEnum
from src.enums.billing import CostCategoryEnum
from src.handlers.call_helpers import control_plane as cp
from src.handlers.call_helpers.caller_turn_engine import CommitCallerTurn, ReplyKindEnum, RequestReply
from src.handlers.call_helpers.compensation import CompensationEnum
from src.models.cost_event import CostEvent
from tests.handlers._factories import DrivenClock, make_call_handler, make_web_handler

QUESTION = "сколько стоит женская стрижка"

LEGS = pytest.mark.parametrize("factory", [make_call_handler, make_web_handler], ids=["telephony", "web"])


def quiet(handler):
    async def append(message):
        handler.state.messages.append(message)
        return True

    handler.update_call_messages = AsyncMock(side_effect=append)
    handler._cp_commit_assistant_turn = AsyncMock()
    handler._cp_persist_audio_history = AsyncMock()
    handler._deliver_released_audio = AsyncMock(return_value=(True, None))
    handler._cp_launch_kb_prefetch = Mock()
    handler._cp_launch_kb_speculation = Mock()
    handler._cp_launch_tool_prefetch = Mock()
    handler._cp_spawn_control_tail = Mock()
    handler._cp_compensate = Mock(wraps=handler._cp_compensate)
    return handler


def compensations(handler, kind: CompensationEnum) -> list[str]:
    return [call.args[1] for call in handler._cp_compensate.call_args_list if call.args[0] is kind]


def sent(handler) -> list[dict]:
    return [orjson.loads(call.args[0]) for call in handler.provider_ws.send.call_args_list]


def stay(intent: CallerIntentEnum) -> ControlOutcome:
    return ControlOutcome(ControlAction.STAY, None, None, intent=intent, confidence=0.95)


def verdicts(monkeypatch, intent: CallerIntentEnum | None, decision: ControlOutcome | None):
    intent_gate, decision_gate = asyncio.Event(), asyncio.Event()

    async def pre_verdict(*args):
        await intent_gate.wait()
        if intent is None:
            await asyncio.Event().wait()
        return IntentOutcome(intent, 0.95, None, False)

    async def full_decision(*args, **kwargs):
        await decision_gate.wait()
        if decision is None:
            await asyncio.Event().wait()
        return decision

    monkeypatch.setattr(cp, "decide_intent", pre_verdict)
    monkeypatch.setattr(cp, "decide_action", full_decision)
    return intent_gate, decision_gate


async def commit_and_request(handler) -> None:
    await handler._cp_run_caller_intent(CommitCallerTurn(EndpointReasonEnum.MODEL, 0.99, 1.0, 0, False))
    await handler._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    await asyncio.gather(*handler._caller_side_tasks)


async def settle() -> None:
    for _ in range(4):
        await asyncio.sleep(0)


async def cleanup(handler) -> None:
    tasks = [t for t in (handler._intent_task, handler._verdict_wait_task, handler._control_task) if t is not None]
    handler._cancel_intent_preverdict()
    handler._cancel_pending_control()
    for task in handler._cp_inference_tasks or ():
        task.cancel()
        tasks.append(task)
    await asyncio.gather(*tasks, return_exceptions=True)


@LEGS
async def test_cost_drain_joins_admitted_inference_before_its_persisted_usage(
    factory,
    create_test_user,
    db_session,
    monkeypatch,
):
    async def check(first):
        user = await create_test_user()
        handler = factory()
        handler.assistant_config.workspace_id = user.workspace_id
        if hasattr(handler, "call"):
            handler.call.id = None
        gates = {name: asyncio.Event() for name in ("intent", "routing")}

        async def intent(*args):
            await gates["intent"].wait()
            return IntentOutcome(CallerIntentEnum.OTHER, 0.95, RunUsage(input_tokens=40, output_tokens=3), False)

        async def routing(*args):
            await gates["routing"].wait()
            return ControlOutcome(ControlAction.STAY, None, RunUsage(input_tokens=900, output_tokens=20))

        monkeypatch.setattr(cp, "decide_intent", intent)
        monkeypatch.setattr(cp, "decide_action", routing)
        control = handler._start_control([], False)
        await settle()
        tasks = {
            "intent": handler._intent_task,
            "routing": next(task for task in handler._cp_inference_tasks if task is not handler._intent_task),
        }
        handler.state.finalized = True
        control.cancel()
        await asyncio.gather(control, return_exceptions=True)
        drain = asyncio.create_task(handler._cp_drain_costs())
        try:
            gates[first].set()
            await tasks[first]
            await asyncio.gather(*(handler._cp_cost_tasks or ()))
            await settle()
            assert not drain.done()
            for gate in gates.values():
                gate.set()
            await drain
            rows = (
                (await db_session.execute(select(CostEvent).where(CostEvent.workspace_id == user.workspace_id)))
                .scalars()
                .all()
            )
            assert len(rows) == 2
            assert all(row.category == CostCategoryEnum.CONTROL_PLANE for row in rows)
            assert sorted(row.detail["usage"]["input_text_token"] for row in rows) == [40, 900]
        finally:
            for gate in gates.values():
                gate.set()
            await asyncio.gather(*tasks.values(), drain)
            await handler._cp_drain_costs()

    for first in ("intent", "routing"):
        await check(first)


async def reply_created(handler, response_id: str) -> None:
    await handler._cp_on_response_created({"type": "response.created", "response": {"id": response_id}})


def park_the_verdict_cap(handler) -> asyncio.Event:
    expire = asyncio.Event()

    async def parked(seconds: float) -> None:
        if asyncio.current_task() is handler._verdict_wait_task:
            await expire.wait()

    handler.clock.on_wait = parked
    return expire


@LEGS
async def test_a_reply_is_never_held_while_the_pre_verdict_is_still_thinking(factory, monkeypatch):
    handler = quiet(factory(clock=DrivenClock()))
    try:
        verdicts(monkeypatch, None, None)
        await commit_and_request(handler)

        await handler._cp_ingest_caller_transcript({"transcript": QUESTION})
        await reply_created(handler, "resp-1")

        assert handler.turn.awaiting_verdict is False
        assert handler.turn.gate_audio("item-1", "AAAA") is None
        assert compensations(handler, CompensationEnum.REPLY_HELD_FOR_VERDICT) == []
    finally:
        await cleanup(handler)


@LEGS
@pytest.mark.parametrize("intent", [CallerIntentEnum.QUESTION, CallerIntentEnum.UNKNOWN, CallerIntentEnum.OTHER])
async def test_a_pre_verdict_that_is_not_an_aside_holds_nothing(factory, monkeypatch, intent):
    handler = quiet(factory(clock=DrivenClock()))
    try:
        intent_gate, _ = verdicts(monkeypatch, intent, None)
        await commit_and_request(handler)
        await handler._cp_ingest_caller_transcript({"transcript": QUESTION})
        intent_gate.set()
        await settle()

        await reply_created(handler, "resp-1")

        assert handler.turn.awaiting_verdict is False
        assert handler.turn.gate_audio("item-1", "AAAA") is None
        assert handler._verdict_wait_task is None
    finally:
        await cleanup(handler)


@LEGS
async def test_a_pre_verdict_that_lands_after_the_full_decision_holds_nothing(factory, monkeypatch):
    handler = quiet(factory(clock=DrivenClock()))
    try:
        intent_gate, decision_gate = verdicts(monkeypatch, CallerIntentEnum.UNKNOWN, stay(CallerIntentEnum.UNKNOWN))
        await commit_and_request(handler)
        await handler._cp_ingest_caller_transcript({"transcript": QUESTION})
        decision_gate.set()
        await settle()
        intent_gate.set()
        await settle()

        await reply_created(handler, "resp-1")

        assert handler.turn.awaiting_verdict is False
        assert handler.turn.gate_audio("item-1", "AAAA") is None
        assert handler._verdict_wait_task is None
    finally:
        await cleanup(handler)


@LEGS
async def test_routing_cannot_replace_the_conversational_intent_with_a_second_estimate(factory, monkeypatch):
    handler = quiet(factory(clock=DrivenClock()))
    park_the_verdict_cap(handler)
    try:
        handler._cp_aside_check_in = AsyncMock()
        intent_gate, decision_gate = verdicts(monkeypatch, CallerIntentEnum.ASIDE, stay(CallerIntentEnum.QUESTION))
        await commit_and_request(handler)
        await handler._cp_ingest_caller_transcript({"transcript": QUESTION})
        intent_gate.set()
        await settle()
        assert handler.turn.awaiting_verdict is True
        await reply_created(handler, "resp-1")
        assert handler.turn.gate_audio("item-1", "AAAA") == []
        handler._deliver_released_audio.assert_not_awaited()

        decision_gate.set()
        await settle()

        handler._deliver_released_audio.assert_not_awaited()
        assert handler.turn.held_deltas == []
        assert handler.turn.awaiting_verdict is False
        assert compensations(handler, CompensationEnum.ASIDE_HELD) == [f"turn={handler._cp_caller_turns}"]
    finally:
        await cleanup(handler)


@LEGS
async def test_a_proposed_action_cannot_override_an_aside_verdict(factory, monkeypatch):
    handler = quiet(factory(clock=DrivenClock()))
    park_the_verdict_cap(handler)
    try:
        handler._cp_aside_check_in = AsyncMock()
        opted_out = ControlOutcome(
            ControlAction.STAY, None, None, actions=[SideActionEnum.OPT_OUT], intent=CallerIntentEnum.OTHER
        )
        intent_gate, decision_gate = verdicts(monkeypatch, CallerIntentEnum.ASIDE, opted_out)
        await commit_and_request(handler)
        await handler._cp_ingest_caller_transcript({"transcript": QUESTION})
        intent_gate.set()
        await settle()
        await reply_created(handler, "resp-1")
        assert handler.turn.gate_audio("item-1", "AAAA") == []

        decision_gate.set()
        await settle()

        assert handler.turn.awaiting_verdict is False
        assert handler._cp_caller_intent is CallerIntentEnum.ASIDE
        assert compensations(handler, CompensationEnum.ASIDE_HELD) == [f"turn={handler._cp_caller_turns}"]
        handler._deliver_released_audio.assert_not_awaited()
    finally:
        await cleanup(handler)


@LEGS
async def test_an_aside_disagreement_never_dispatches_the_proposed_action(factory):
    handler = quiet(factory(clock=DrivenClock()))
    handler._cp_dispatch_side_action = AsyncMock(return_value=True)
    handler._cp_apply_end = AsyncMock()
    handler._apply_route = AsyncMock()
    handler._cp_apply_escalate = AsyncMock()
    try:
        for action in ControlAction:
            for side_action in SideActionEnum:
                proposed = ControlOutcome(action, None, None, actions=[side_action])
                decision = with_caller_intent(proposed, IntentOutcome(CallerIntentEnum.ASIDE, 1.0, None, False))
                handler._resolve_pending_control = AsyncMock(return_value=decision)
                await handler._cp_apply_control_tail(False, False, None, None, "", None)
                await handler._cp_drain_side_actions()
        handler._cp_dispatch_side_action.assert_not_awaited()
        handler._cp_apply_end.assert_not_awaited()
        handler._apply_route.assert_not_awaited()
        handler._cp_apply_escalate.assert_not_awaited()
        assert not handler._completed_side_actions
    finally:
        await cleanup(handler)


@LEGS
async def test_an_aside_pre_verdict_confirmed_by_the_full_decision_never_reaches_the_caller(factory, monkeypatch):
    handler = quiet(factory(clock=DrivenClock()))
    park_the_verdict_cap(handler)
    try:
        handler._cp_aside_check_in = AsyncMock()
        intent_gate, decision_gate = verdicts(monkeypatch, CallerIntentEnum.ASIDE, stay(CallerIntentEnum.ASIDE))
        await commit_and_request(handler)
        await handler._cp_ingest_caller_transcript({"transcript": QUESTION})
        intent_gate.set()
        await settle()
        await reply_created(handler, "resp-1")
        assert handler.turn.gate_audio("item-1", "AAAA") == []

        decision_gate.set()
        await settle()

        handler._deliver_released_audio.assert_not_awaited()
        assert handler.turn.held_deltas == []
        assert compensations(handler, CompensationEnum.ASIDE_HELD) == [f"turn={handler._cp_caller_turns}"]
    finally:
        await cleanup(handler)


@LEGS
async def test_an_aside_pre_verdict_without_a_full_decision_releases_the_reply_at_the_cap(factory, monkeypatch):
    handler = quiet(factory(clock=DrivenClock()))
    expire = park_the_verdict_cap(handler)
    try:
        intent_gate, _ = verdicts(monkeypatch, CallerIntentEnum.ASIDE, None)
        await commit_and_request(handler)
        await handler._cp_ingest_caller_transcript({"transcript": QUESTION})
        intent_gate.set()
        await settle()
        await reply_created(handler, "resp-1")
        assert handler.turn.gate_audio("item-1", "AAAA") == []

        expire.set()
        await handler._verdict_wait_task
        await settle()

        handler._deliver_released_audio.assert_awaited_once()
        assert handler.turn.awaiting_verdict is False
        assert compensations(handler, CompensationEnum.VERDICT_HOLD_EXPIRED) == [f"turn={handler._cp_caller_turns}"]
    finally:
        await cleanup(handler)


@LEGS
async def test_control_admission_keeps_its_origin_before_the_task_starts(factory, monkeypatch):
    handler = quiet(factory(clock=DrivenClock()))
    classify = AsyncMock(return_value=stay(CallerIntentEnum.OTHER))
    monkeypatch.setattr(cp, "decide_action", classify)
    task = handler._start_control([], False)
    handler._cp_on_caller_turn()
    await task
    classify.assert_not_awaited()
    assert handler._cp_caller_intent is CallerIntentEnum.UNKNOWN
    assert handler._cp_verdict_applied_turn != handler._cp_caller_turns


@LEGS
async def test_cancelled_control_admission_leaves_no_intent_child(factory, monkeypatch):
    handler = quiet(factory(clock=DrivenClock()))
    intent = AsyncMock(return_value=IntentOutcome(CallerIntentEnum.OTHER, 0.95, None, False))
    monkeypatch.setattr(cp, "decide_intent", intent)
    task = handler._start_control([], False)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await settle()
    intent.assert_not_awaited()
    assert handler._intent_task is None


@LEGS
@pytest.mark.parametrize("cancellation", ["caller_onset", "phantom_drop"])
async def test_a_control_turn_cancelled_by_the_caller_still_accounts_both_classifier_calls(
    factory,
    monkeypatch,
    cancellation,
):
    handler = quiet(factory(clock=DrivenClock()))
    intent_usage, routing_usage = (
        RunUsage(input_tokens=40, output_tokens=3),
        RunUsage(input_tokens=900, output_tokens=20),
    )
    gate = asyncio.Event()

    async def billed_intent(*args):
        await gate.wait()
        return IntentOutcome(CallerIntentEnum.ASIDE, 0.95, intent_usage, False)

    async def billed_routing(*args):
        await gate.wait()
        return ControlOutcome(ControlAction.STAY, None, routing_usage, intent=CallerIntentEnum.OTHER)

    monkeypatch.setattr(cp, "decide_intent", billed_intent)
    monkeypatch.setattr(cp, "decide_action", billed_routing)
    recorded = Mock()
    monkeypatch.setattr(handler, "_cp_record_chat_cost", recorded)
    park_the_verdict_cap(handler)
    try:
        task = handler._start_control([], False)
        handler._control_task = task
        await settle()
        intent = handler._intent_task
        routing = next(task for task in handler._cp_inference_tasks if task is not intent)

        if cancellation == "caller_onset":
            handler._cp_on_caller_speech()
        else:
            handler._cancel_pending_control()
        await asyncio.gather(task, return_exceptions=True)
        gate.set()
        await asyncio.gather(intent, routing, return_exceptions=True)

        assert task.cancelled()
        assert not intent.cancelled() and not routing.cancelled()
        assert sorted(call.args[1].input_tokens for call in recorded.call_args_list) == [40, 900]
        assert handler.turn.awaiting_verdict is False
        assert handler._verdict_wait_task is None
        assert handler._cp_verdict_applied_turn != handler._cp_caller_turns
    finally:
        await cleanup(handler)


@LEGS
async def test_a_late_preliminary_verdict_cannot_hold_a_replacement_session(factory, monkeypatch, subtests):
    for replacement in ("socket", "assistant"):
        with subtests.test(replacement=replacement):
            handler = quiet(factory(clock=DrivenClock()))
            park_the_verdict_cap(handler)
            try:
                intent_gate, _ = verdicts(monkeypatch, CallerIntentEnum.ASIDE, None)
                task = handler._start_control([], False)
                handler._control_task = task
                await settle()
                if replacement == "socket":
                    handler.provider_ws = AsyncMock()
                else:
                    handler._cp_tool_generation = Mock(return_value=handler._cp_tool_generation() + 1)
                intent_gate.set()
                await settle()
                assert handler.turn.awaiting_verdict is False
                assert handler._verdict_wait_task is None
                handler._deliver_released_audio.assert_not_awaited()
            finally:
                await cleanup(handler)


@LEGS
async def test_the_next_caller_turn_cancels_a_pending_pre_verdict(factory, monkeypatch):
    handler = quiet(factory(clock=DrivenClock()))
    try:
        verdicts(monkeypatch, None, None)
        await commit_and_request(handler)
        await handler._cp_ingest_caller_transcript({"transcript": QUESTION})
        await settle()
        pending = [handler._intent_task]
        assert pending[0] is not None and not pending[0].done()

        handler._cp_on_caller_turn()
        await asyncio.gather(*pending, return_exceptions=True)

        assert all(task.cancelled() for task in pending)
        assert handler._intent_task is None
        assert handler._verdict_wait_task is None
    finally:
        await cleanup(handler)
