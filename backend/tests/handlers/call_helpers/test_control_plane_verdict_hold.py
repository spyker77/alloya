import asyncio
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx2
import orjson
import pytest
from openai import AsyncOpenAI
from pydantic_ai import Agent
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RunUsage
from sqlalchemy import select

from src.ai.agents.callback_extract_agent import CallbackDeps, ExtractedCallback
from src.ai.control import ControlOutcome
from src.ai.models import CALLBACK_MODEL, TEAM_MODEL, Unit, price_usage
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import (
    CallbackDestinationEnum,
    CallbackRequestEnum,
    CallerIntentEnum,
    ControlAction,
    SideActionEnum,
    SpeakerEnum,
)
from src.handlers.call_helpers import control_plane as cp
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput
from src.handlers.call_helpers.response_output import ResponseOrigin, ResponsePurposeEnum
from src.handlers.call_helpers.speech_playback import SpeechPlayback
from src.infrastructure import transcription
from src.infrastructure.generation import generation_fallback, generation_model_name
from src.infrastructure.speechkit import SpeechWord
from src.infrastructure.transcription import TranscriptUpdate
from src.models.cost_event import CostEvent
from src.models.message import Message
from src.schemas.call import TeammateRef
from src.services.cost_tracking import CostService
from tests.handlers._factories import DrivenClock, make_call_handler, make_web_handler, native_response_created
from tests.handlers._parity import ParityLeg

LEGS = pytest.mark.parametrize("factory", [make_call_handler, make_web_handler], ids=["telephony", "web"])
RECORD_COST = CostService.record_cost


async def _cost_handler(factory, lifecycle_leg, user, monkeypatch):
    name = "telephony" if factory is make_call_handler else "web"
    leg = await lifecycle_leg(lambda **overrides: ParityLeg(name, factory(**overrides)))
    handler = leg.h
    handler.assistant_config = handler.assistant_config.model_copy(update={"workspace_id": user.workspace_id})
    if name == "telephony":
        handler.call_id = str(handler.call.id)
    monkeypatch.setattr(CostService, "record_cost", staticmethod(RECORD_COST))
    return handler


async def _settle() -> None:
    for _ in range(4):
        await asyncio.sleep(0)


def _team(handler) -> list[MessageInput]:
    handler.assistant_config.teammates = [TeammateRef(assistant_id=uuid4(), name="Поддержка")]
    return [MessageInput(speaker=SpeakerEnum.CALLER, content="Соедините с поддержкой")]


@LEGS
@pytest.mark.parametrize("measured", [True, False])
async def test_team_selection_persists_both_provider_costs(
    factory,
    lifecycle_leg,
    test_user,
    db_session,
    monkeypatch,
    measured,
):
    handler = await _cost_handler(factory, lifecycle_leg, test_user, monkeypatch)
    backup = generation_fallback(TEAM_MODEL)
    usage = (
        RunUsage(requests=1, input_tokens=40, output_tokens=3)
        if measured
        else RunUsage(requests=1, unmeasured_requests=1)
    )
    selected = ControlOutcome(ControlAction.STAY, None, usage, fallback_model=backup)
    monkeypatch.setattr(cp, "decide_route", AsyncMock(return_value=selected))
    await handler._start_control(_team(handler))
    await handler._cp_drain_costs()
    rows = (
        await db_session.scalars(
            select(CostEvent).where(
                CostEvent.workspace_id == test_user.workspace_id,
                CostEvent.category == CostCategoryEnum.CONTROL_PLANE,
            )
        )
    ).all()
    assert len(rows) == 2
    by_model = {row.source: row.detail for row in rows}
    assert by_model[TEAM_MODEL]["cost_known"] is False
    assert by_model[TEAM_MODEL]["provider_amount"] is None
    assert by_model[backup]["cost_known"] is measured
    if measured:
        assert by_model[backup]["usage"]["input_text_token"] == 40
    else:
        assert by_model[backup]["provider_amount"] is None


async def test_client_hangup_withholds_selection_while_the_terminal_frame_is_sending(monkeypatch):
    handler = make_web_handler(clock=DrivenClock())
    messages = _team(handler)
    handler.websocket.receive_text.return_value = '{"type":"end"}'
    classify = AsyncMock(return_value=ControlOutcome(ControlAction.STAY, None, None))
    monkeypatch.setattr(cp, "decide_route", classify)

    async def send_terminal(frame):
        await handler._start_control(messages)
        return True

    send = AsyncMock(side_effect=send_terminal)
    monkeypatch.setattr(handler, "send_to_browser", send)
    await handler.receive_from_browser()
    assert send.await_count == 1 and send.await_args.args[0]["reason"] == "client_end"
    assert handler.state.finalized
    classify.assert_not_awaited()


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
        messages = _team(handler)
        gates = [asyncio.Event(), asyncio.Event()]
        entered = [asyncio.Event(), asyncio.Event()]
        usages = [RunUsage(input_tokens=40, output_tokens=3), RunUsage(input_tokens=900, output_tokens=20)]
        admitted = 0

        async def routing(*args):
            nonlocal admitted
            index = admitted
            admitted += 1
            entered[index].set()
            await gates[index].wait()
            return ControlOutcome(ControlAction.STAY, None, usages[index])

        monkeypatch.setattr(cp, "decide_route", routing)
        controls, inferences = [], []
        for index in range(2):
            handler._cp_on_caller_turn()
            control = handler._start_control(messages)
            handler._control_task = control
            controls.append(control)
            await asyncio.wait_for(entered[index].wait(), 1)
            inferences.append(next(task for task in handler._cp_inference_tasks if task not in inferences))
            handler._cancel_pending_control()
            await asyncio.gather(control, return_exceptions=True)
        assert all(task.cancelled() for task in controls)
        assert all(not task.cancelled() and not task.done() for task in inferences)
        handler.state.finalized = True
        drain = asyncio.create_task(handler._cp_drain_costs())
        try:
            gates[first].set()
            await inferences[first]
            await asyncio.gather(*(handler._cp_cost_tasks or ()))
            await _settle()
            assert not drain.done()
            gates[1 - first].set()
            await drain
            rows = (
                (await db_session.execute(select(CostEvent).where(CostEvent.workspace_id == user.workspace_id)))
                .scalars()
                .all()
            )
            assert len(rows) == 2
            assert all(row.category == CostCategoryEnum.CONTROL_PLANE for row in rows)
            assert all(row.source == TEAM_MODEL for row in rows)
            assert sorted(row.detail["provider_amount"] for row in rows) == pytest.approx(
                [
                    price_usage(
                        TEAM_MODEL, {Unit.INPUT_TEXT_TOKEN: u.input_tokens, Unit.OUTPUT_TEXT_TOKEN: u.output_tokens}
                    )
                    for u in usages
                ]
            )
            assert sorted(row.detail["usage"]["input_text_token"] for row in rows) == [40, 900]
            assert all(not task.cancelled() for task in inferences)
        finally:
            for gate in gates:
                gate.set()
            await asyncio.gather(*inferences, drain)
            await handler._cp_drain_costs()

    for first in (0, 1):
        await check(first)


@LEGS
async def test_cost_drain_joins_prefetched_retrieval_before_its_persisted_usage(
    factory,
    create_test_user,
    db_session,
    monkeypatch,
):
    async def check(search_first):
        user = await create_test_user()
        handler = factory()
        handler.assistant_config.workspace_id = user.workspace_id
        if hasattr(handler, "call"):
            handler.call.id = None
        dispatcher = (
            handler.dispatcher if hasattr(handler, "dispatcher") else handler.tools_executor._ensure_dispatcher()
        )
        dispatcher.vector_store_id = "store_admitted_retrieval"
        entered, release = asyncio.Event(), asyncio.Event()

        async def search(store_id, query):
            assert (store_id, query) == ("store_admitted_retrieval", "Условия доставки")
            entered.set()
            await release.wait()
            return "Доставка завтра"

        monkeypatch.setattr(cp, "get_knowledge_backend", lambda: Mock(search=search))
        handler._cp_launch_kb_prefetch("Условия доставки")
        producer = handler._cp_kb_prefetch.task
        await asyncio.wait_for(entered.wait(), 1)
        if search_first:
            release.set()
            await producer
        drain = asyncio.create_task(handler._cp_drain_costs())
        try:
            if not search_first:
                await _settle()
                assert not drain.done()
                release.set()
            await drain
            rows = (
                await db_session.scalars(select(CostEvent).where(CostEvent.workspace_id == user.workspace_id))
            ).all()
            assert len(rows) == 1 and rows[0].category == CostCategoryEnum.KB_RETRIEVAL
            assert rows[0].detail["usage"]["file_search_request"] == 1
        finally:
            release.set()
            await asyncio.gather(producer, drain)
            await handler._cp_drain_costs()

    for search_first in (False, True):
        await check(search_first)


@LEGS
async def test_an_aside_disagreement_never_dispatches_the_proposed_action(factory):
    handler = factory(clock=DrivenClock())
    handler._cp_dispatch_side_action = AsyncMock(return_value=True)
    handler._cp_apply_end = AsyncMock()
    handler._apply_route = AsyncMock()
    handler._cp_apply_escalate = AsyncMock()
    handler._cp_on_caller_turn()
    before = list(handler.state.messages)
    for action in ControlAction:
        for side_action in SideActionEnum:
            response_id = f"resp_aside_{uuid4().hex}"
            await handler._cp_on_response_created(native_response_created(handler, response_id))
            completion = {
                "response": {"id": response_id, "status": "completed", "output": []},
                "control": {"action": action.value, "target": None, "actions": [side_action.value], "intent": "aside"},
            }
            await handler._cp_finish_response(completion)
            await handler._cp_await_tail()
            await asyncio.gather(*(handler._caller_side_tasks or ()))
            origin = handler._cp_response_origins[response_id]
            decision = origin.control
            assert decision is not None and decision.intent is CallerIntentEnum.ASIDE
            await handler._cp_finish_response(completion)
            await handler._cp_await_tail()
            assert origin.control is decision
            assert not origin.audio_admitted
    handler._cp_dispatch_side_action.assert_not_awaited()
    handler._cp_apply_end.assert_not_awaited()
    handler._apply_route.assert_not_awaited()
    handler._cp_apply_escalate.assert_not_awaited()
    assert not handler._completed_side_actions
    assert handler.state.messages == before
    assert handler.debt.answered_turn == handler._cp_caller_turns
    assert handler._cp_compensations[CompensationEnum.ASIDE_HELD.value] == len(ControlAction) * len(SideActionEnum)


@LEGS
@pytest.mark.parametrize(
    "replacement", ["caller_turn", "before_request", "socket", "assistant", "ending", "monitoring", "finalized"]
)
async def test_control_admission_keeps_its_origin_before_the_task_starts(factory, monkeypatch, replacement):
    handler = factory(clock=DrivenClock())
    classify = AsyncMock(side_effect=AssertionError("Retired selection cannot start inference"))
    monkeypatch.setattr(cp, "decide_route", classify)
    task = handler._start_control(_team(handler))
    if replacement == "caller_turn":
        handler._cp_on_caller_turn()
    elif replacement == "before_request":
        asyncio.get_running_loop().call_soon(handler._cp_on_caller_turn)
    elif replacement == "socket":
        handler.provider_ws = AsyncMock()
    elif replacement == "assistant":
        handler._cp_tool_generation = Mock(return_value=handler._cp_tool_generation() + 1)
    elif replacement == "ending":
        ParityLeg("telephony" if factory is make_call_handler else "web", handler).set_ending()
    elif replacement == "monitoring":
        handler.state.monitoring = True
    else:
        handler.state.finalized = True
    outcome = await task
    classify.assert_not_awaited()
    assert outcome.action is ControlAction.STAY and not outcome.actions
    assert not handler._cp_inference_tasks and not handler._cp_cost_tasks
    assert handler._cp_caller_intent is CallerIntentEnum.UNKNOWN


@LEGS
async def test_cancelled_native_control_admission_starts_no_routing_inference(factory, monkeypatch):
    handler = factory(clock=DrivenClock())
    classify = AsyncMock(side_effect=AssertionError("Cancelled admission cannot start inference"))
    monkeypatch.setattr(cp, "decide_route", classify)
    task = handler._start_control(_team(handler))
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await _settle()
    assert task.cancelled()
    classify.assert_not_awaited()
    assert not handler._cp_inference_tasks and not handler._cp_cost_tasks


@LEGS
@pytest.mark.parametrize("cancellation", ["caller_onset", "phantom_drop"])
async def test_a_cancelled_native_route_still_accounts_admitted_inference(factory, monkeypatch, cancellation):
    handler = factory(clock=DrivenClock())
    entered, release = asyncio.Event(), asyncio.Event()
    usage = RunUsage(input_tokens=900, output_tokens=20)

    async def routing(messages, teammates, name, scope, is_current):
        assert is_current()
        entered.set()
        await release.wait()
        assert not is_current()
        return ControlOutcome(ControlAction.ROUTE, handler.assistant_config.teammates[0], usage)

    monkeypatch.setattr(cp, "decide_route", routing)
    recorded = Mock()
    monkeypatch.setattr(handler, "_cp_record_chat_cost", recorded)
    health = Mock(wraps=handler._cp_note_control_health)
    monkeypatch.setattr(handler, "_cp_note_control_health", health)
    before = list(handler.state.messages)
    task = handler._start_control(_team(handler))
    handler._control_task = task
    try:
        await asyncio.wait_for(entered.wait(), 1)
        inference = next(iter(handler._cp_inference_tasks))
        if cancellation == "caller_onset":
            handler._cp_on_caller_speech()
        else:
            handler._cancel_pending_control()
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled() and not inference.cancelled() and not inference.done()
        release.set()
        await handler._cp_drain_costs()
        assert not inference.cancelled()
        recorded.assert_called_once_with(CostCategoryEnum.CONTROL_PLANE, TEAM_MODEL, usage)
        health.assert_not_called()
        assert not handler._completed_side_actions
        assert handler.state.messages == before
        assert handler._cp_caller_intent is CallerIntentEnum.UNKNOWN
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await handler._cp_drain_costs()


@LEGS
@pytest.mark.parametrize("outcome", ["success", "failure", "cancel", "timeout"])
async def test_interrupted_recognition_retains_history_and_unknown_cost(
    factory,
    outcome,
    lifecycle_leg,
    test_user,
    db_session,
    monkeypatch,
):
    handler = await _cost_handler(factory, lifecycle_leg, test_user, monkeypatch)
    playback = SpeechPlayback(handler._cp_audio_rate)
    playback.sent(b"\x01\x00" * handler._cp_audio_rate, handler.clock.now())
    handler.clock.advance(0.4)
    playback.stop(handler.clock.now())
    pcm = playback.heard_audio()
    origin = ResponseOrigin(
        handler._cp_tool_generation(),
        handler._cp_caller_turns,
        handler._cp_tools,
        ResponsePurposeEnum.ANSWER,
        history=MessageBuilder.assistant_message("Стоимость 3000 рублей"),
        playback=playback,
        audio_admitted=True,
        recovery_started=True,
    )
    handler._cp_queue_audio_history(origin.history, origin)
    await handler._cp_drain_history()
    sent = []
    finished, recognized, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class RecognitionStream:
        async def send(self, chunk):
            sent.append(chunk)

        async def finish(self):
            finished.set()

        async def __aiter__(self):
            try:
                await finished.wait()
                yield TranscriptUpdate(
                    "Стоимость 3000 рублей",
                    True,
                    (SpeechWord("Стоимость", 0, 150), SpeechWord("3000", 200, 350), SpeechWord("рублей", 400, 550)),
                )
                recognized.set()
                if outcome == "failure":
                    raise RuntimeError("Recognition failed after final words")
                if outcome in ("cancel", "timeout"):
                    await asyncio.Event().wait()
            finally:
                closed.set()

    class Transcriber:
        def open(self, sample_rate, timeout, mode):
            assert mode is transcription.RecognitionModeEnum.CLIP
            assert sample_rate == playback.sample_rate
            return RecognitionStream()

    monkeypatch.setattr(cp, "transcribe_clip", transcription.transcribe_clip)
    monkeypatch.setattr(transcription, "get_speech_transcriber", Transcriber)
    if outcome == "timeout":
        monkeypatch.setattr(transcription, "CLIP_TRANSCRIPTION_TIMEOUT_SECONDS", 0.1)
    task = asyncio.create_task(handler._cp_recognize_interruption(origin, pcm, playback))
    try:
        await asyncio.wait_for(recognized.wait(), 1)
        if outcome == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await task
        await handler._cp_drain_history()
        await handler._cp_drain_costs()
        assert closed.is_set() and b"".join(sent) == pcm
        assert [(message.content, message.interrupted) for message in handler.state.messages] == [
            ("Стоимость 3000", True)
        ]
        if hasattr(handler, "call"):
            persisted = (
                (await db_session.execute(select(Message).where(Message.call_id == handler.call.id))).scalars().all()
            )
            assert [(message.content, message.interrupted) for message in persisted] == [("Стоимость 3000", True)]
        else:
            assert handler.send_to_browser.call_args.args[0]["text"] == "Стоимость 3000"
        rows = (
            (await db_session.execute(select(CostEvent).where(CostEvent.workspace_id == test_user.workspace_id)))
            .scalars()
            .all()
        )
        assert len(rows) == 1
        row = rows[0]
        assert row.category == CostCategoryEnum.TRANSCRIPT_RECOVERY
        assert row.detail["submitted_bytes"] == row.detail["sent_bytes"] == len(pcm)
        assert row.detail["send_finished"] is True
        assert row.detail["finalized_words"] == 3
        assert row.detail["cost_known"] is (outcome == "success")
        if outcome == "success":
            assert row.detail["usage"]["input_audio_second"] == 15
        else:
            assert row.detail["provider_amount"] is None and not row.detail["reconciled_zero"]
        assert row.call_id == handler._cp_cost_call_id
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await handler._cp_drain_history()
        await handler._cp_drain_costs()


@LEGS
@pytest.mark.parametrize("invalid_response", ["schema", "source"])
@pytest.mark.parametrize("outcome", ["success", "failure", "cancel", "timeout", "missing_usage"])
async def test_callback_extraction_persists_received_and_unknown_attempt_usage(
    factory,
    invalid_response,
    outcome,
    lifecycle_leg,
    test_user,
    db_session,
    monkeypatch,
):
    handler = await _cost_handler(factory, lifecycle_leg, test_user, monkeypatch)
    messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="Перезвоните завтра в десять")]
    entered = asyncio.Event()
    requested = []
    output = ExtractedCallback(
        request_turn=0,
        request_state=CallbackRequestEnum.ACTIVE,
        destination=CallbackDestinationEnum.UNCHANGED,
    )

    async def request(wire):
        payload = orjson.loads(wire.content)
        requested.append(payload)
        assert wire.url.path == "/v1/chat/completions"
        if len(requested) == 1:
            arguments = (
                {"request_turn": "not an index"}
                if invalid_response == "schema"
                else output.model_dump(mode="json") | {"request_state": "confirmed"}
            )
            usage = {
                "prompt_tokens": 40,
                "completion_tokens": 3,
                "total_tokens": 43,
                "prompt_tokens_details": {"cached_tokens": 10},
            }
        else:
            entered.set()
            if outcome in ("cancel", "timeout"):
                await asyncio.Event().wait()
            if outcome == "failure":
                return httpx2.Response(500, json={"error": {"message": "Callback request failed"}})
            arguments = output.model_dump(mode="json")
            usage = (
                None
                if outcome == "missing_usage"
                else {"prompt_tokens": 80, "completion_tokens": 5, "total_tokens": 85}
            )
        return httpx2.Response(
            200,
            json={
                "id": f"chatcmpl_callback_{len(requested)}",
                "object": "chat.completion",
                "created": 0,
                "model": payload["model"],
                "usage": usage,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": f"call_callback_{len(requested)}",
                                    "type": "function",
                                    "function": {
                                        "name": payload["tools"][0]["function"]["name"],
                                        "arguments": orjson.dumps(arguments).decode(),
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
        )

    client = AsyncOpenAI(
        api_key="test-key",
        base_url="https://stub.invalid/v1",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(request)),
    )
    monkeypatch.setattr(
        cp.callback_extract_agent.model.client.chat.completions,
        "create",
        client.chat.completions.create,
    )
    deadline = None
    if outcome == "timeout":
        timeout = asyncio.timeout

        def controlled_timeout(delay):
            nonlocal deadline
            if delay == cp.CALLBACK_EXTRACT_DEADLINE:
                deadline = timeout(None)
                return deadline
            return timeout(delay)

        monkeypatch.setattr(cp.asyncio, "timeout", controlled_timeout)
    before = list(handler.state.messages)
    task = asyncio.create_task(handler._cp_extract_callback_time(messages))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        if outcome == "timeout":
            assert deadline is not None
            deadline.reschedule(asyncio.get_running_loop().time())
        if outcome == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert await task == (None if outcome in ("failure", "timeout") else output)
        await handler._cp_drain_costs()
        rows = (
            (await db_session.execute(select(CostEvent).where(CostEvent.workspace_id == test_user.workspace_id)))
            .scalars()
            .all()
        )
        assert len(requested) == len(rows) == 2
        assert all(row["model"] == generation_model_name(CALLBACK_MODEL) for row in requested)
        assert all(row["reasoning_effort"] == "none" for row in requested)
        assert all(row.category == CostCategoryEnum.TIME_PARSING for row in rows)
        assert all(row.source == CALLBACK_MODEL for row in rows)
        assert all(row.call_id == handler._cp_cost_call_id for row in rows)
        known = [row for row in rows if row.detail["cost_known"]]
        assert len(known) == (2 if outcome == "success" else 1)
        first = next(row for row in known if row.detail["usage"]["output_text_token"] == 3)
        assert first.detail["usage"]["input_text_token"] == 30
        assert first.detail["usage"]["cached_input_text_token"] == 10
        if outcome == "success":
            second = next(row for row in known if row.detail["usage"]["output_text_token"] == 5)
            assert second.detail["usage"]["input_text_token"] == 80
        else:
            unknown = next(row for row in rows if not row.detail["cost_known"])
            assert unknown.detail["attempt"] == 2
            assert unknown.detail["provider_amount"] is None and not unknown.detail["reconciled_zero"]
        assert handler.state.messages == before and not handler._completed_side_actions
        assert not handler._cp_inference_tasks
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await handler._cp_drain_costs()
        await client.close()


@LEGS
async def test_callback_extraction_without_submission_has_no_cost(
    factory,
    lifecycle_leg,
    test_user,
    db_session,
    monkeypatch,
):
    handler = await _cost_handler(factory, lifecycle_leg, test_user, monkeypatch)
    requested = AsyncMock(side_effect=AssertionError("Rejected input cannot submit"))
    agent = Agent(FunctionModel(requested), deps_type=CallbackDeps, output_type=ExtractedCallback)
    monkeypatch.setattr(cp, "callback_extract_agent", agent)
    bounded = [MessageInput(speaker=SpeakerEnum.CALLER, content="я" * cp.LIMITS.CALLBACK_EXTRACT_BYTES)]
    assert await handler._cp_extract_callback_time(bounded) is None

    @agent.instructions
    async def failed_preparation(ctx):
        raise RuntimeError("Preparation failed before submission")

    assert (
        await handler._cp_extract_callback_time([MessageInput(speaker=SpeakerEnum.CALLER, content="Перезвоните")])
        is None
    )
    task = asyncio.create_task(handler._cp_extract_callback_time([]))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await handler._cp_drain_costs()
    requested.assert_not_awaited()
    assert (
        not (await db_session.execute(select(CostEvent).where(CostEvent.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
