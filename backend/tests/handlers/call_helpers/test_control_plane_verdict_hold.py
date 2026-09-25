import asyncio
from unittest.mock import AsyncMock, Mock

import orjson
import pytest

from src.ai.agents.control_agent import CallerIntentEnum, ControlAction
from src.ai.control import ControlOutcome, IntentOutcome
from src.enums.assistant import EndpointReasonEnum
from src.handlers.call_helpers import control_plane as cp
from src.handlers.call_helpers.caller_turn_engine import CommitCallerTurn, ReplyKindEnum, RequestReply
from src.handlers.call_helpers.compensation import CompensationEnum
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
    await asyncio.gather(*tasks, return_exceptions=True)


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
async def test_a_question_pre_verdict_holds_nothing(factory, monkeypatch):
    handler = quiet(factory(clock=DrivenClock()))
    try:
        intent_gate, _ = verdicts(monkeypatch, CallerIntentEnum.QUESTION, None)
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
async def test_an_aside_pre_verdict_keeps_the_reply_held_until_the_full_decision_lets_it_go(factory, monkeypatch):
    handler = quiet(factory(clock=DrivenClock()))
    park_the_verdict_cap(handler)
    try:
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

        handler._deliver_released_audio.assert_awaited_once()
        assert [intent.delta for intent in handler._deliver_released_audio.await_args.args[0]] == ["AAAA"]
        assert handler.turn.awaiting_verdict is False
        assert compensations(handler, CompensationEnum.REPLY_HELD_FOR_VERDICT) == [f"turn={handler._cp_caller_turns}"]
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
async def test_an_unknown_pre_verdict_without_a_full_decision_releases_the_reply_at_the_cap(factory, monkeypatch):
    handler = quiet(factory(clock=DrivenClock()))
    expire = park_the_verdict_cap(handler)
    try:
        intent_gate, _ = verdicts(monkeypatch, CallerIntentEnum.UNKNOWN, None)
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
async def test_the_next_caller_turn_cancels_a_pending_pre_verdict(factory, monkeypatch):
    handler = quiet(factory(clock=DrivenClock()))
    try:
        verdicts(monkeypatch, None, None)
        await commit_and_request(handler)
        await handler._cp_ingest_caller_transcript({"transcript": QUESTION})
        pending = [handler._intent_task]

        handler._cp_on_caller_turn()
        await asyncio.gather(*pending, return_exceptions=True)

        assert all(task.cancelled() for task in pending)
        assert handler._intent_task is None
        assert handler._verdict_wait_task is None
    finally:
        await cleanup(handler)
