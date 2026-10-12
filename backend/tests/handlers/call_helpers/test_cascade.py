import asyncio
import contextlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import orjson
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from openai.types.chat import ChatCompletion
from sqlalchemy import select

from src.ai.control import ControlOutcome
from src.ai.conversation_turn import CONVERSATION_BASIS_INSTRUCTION, CONVERSATION_BASIS_MAX_CHARACTERS
from src.ai.eou.detector import EndOfUtterance
from src.ai.models import STT_BILLING_BLOCK_SECONDS, VOICE_ANSWER_MODEL
from src.ai.prompt_assembler import NO_EXTERNAL_WRITES_RULE, fence_tool_result
from src.ai.tool_call_parsing import FILE_SEARCH_TOOL_NAME
from src.enums.assistant import FirstMessageModeEnum
from src.enums.billing import CostCategoryEnum
from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.enums.telephony import CallerIntentEnum, ControlAction, SideActionEnum, SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers import cascade, control_plane
from src.handlers.call_helpers.caller_turn_engine import CallerTurnEngine, ForwardCallerAudio
from src.handlers.call_helpers.caller_vad import VadEvent
from src.handlers.call_helpers.cascade import (
    CASCADE_EVENT_QUEUE,
    CASCADE_FRAME_BYTES,
    CASCADE_RATE,
    CascadeSession,
    ComposedReply,
)
from src.handlers.call_helpers.constants import (
    MANUAL_BARGE_IN_MIN_VOICE_MS,
    MANUAL_PROVISIONAL_WAIT_MS,
    MANUAL_RESUME_AFTER_COMMIT_MS,
)
from src.handlers.call_helpers.conversation_context import ConversationParticipant
from src.handlers.call_helpers.dtmf import DTMF_CONFIRM_STEER
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput
from src.handlers.call_helpers.pcm_audio import PcmResampler
from src.handlers.call_helpers.provider import CONTEXT_PREFIX, provider_event, tool_outcome_command
from src.handlers.call_helpers.realtime_provider import CascadeProvider, get_voice_provider
from src.handlers.call_helpers.response_lifecycle import (
    CompletionFailureReasonEnum,
    CompletionStatusEnum,
    ReplyRequestOrigin,
)
from src.handlers.call_helpers.response_output import TurnVerdictEnum
from src.handlers.call_helpers.tool_classification import classify_tools
from src.infrastructure.db import db_context
from src.infrastructure.speechkit import SpeechWord
from src.infrastructure.transcription import TranscriptUpdate
from src.integrations.base import IntegrationOutcome
from src.models.mcp import McpConnection
from src.models.message import Message
from src.schemas.call import TeammateRef
from src.services import mcp_client
from src.services.cost_tracking import CostService
from src.utils import ssrf
from tests._servers import ThreadedServer, free_port
from tests.handlers._factories import (
    DrivenClock,
    drain_handlers,
    make_assistant_config,
    make_call_handler,
    make_initialized_call_handler,
    make_initialized_web_handler,
    make_web_handler,
)
from tests.handlers._parity import LEGS as PARITY_LEGS
from tests.handlers._parity import _wire_reconnect, callback_terms, seed_callback
from tests.handlers._wire import directed_requests, wire_frames

LEGS = [make_web_handler, make_call_handler]
LEG_IDS = ["web", "telephony"]
LOOKUP = {"type": "function", "name": "lookup_slots", "parameters": {"type": "object"}}


def _owner(factory, quiet_handler):
    owner = quiet_handler(factory())
    owner.realtime = CascadeProvider()
    owner._cp_caller_turns = 1
    owner.state.messages.append(MessageInput(SpeakerEnum.CALLER, "Сколько стоит?"))
    owner._cp_conversation_context().participants[0] = ConversationParticipant(None, "Тест")
    return owner


def _session(owner):
    session = CascadeSession(owner)
    owner.provider_ws = session
    session.configuration = owner.realtime.build_session_update(owner.assistant_config, "Отвечай на вопрос", [])[
        "session"
    ]
    return session


def _providers(monkeypatch, terminal, speech, tool):
    requests = []
    closed = asyncio.Event()
    synthesized = []

    async def create(**kwargs):
        requests.append(kwargs)
        closed.set()
        if terminal == "eof":
            raise ConnectionError("No completion received")
        finish = {
            "response.completed": "tool_calls",
            "response.incomplete": "length",
            "response.failed": "content_filter",
        }[terminal]
        return _completion(speech, tool, finish)

    async def synthesize(fragments, voice, role, rate, timeout, usage):
        async for text in fragments:
            synthesized.append(text)
            usage.submitted_characters += len(text)
            pcm = b"\x01\x00" * 480
            usage.received_bytes += len(pcm)
            yield pcm
        usage.completed = True

    monkeypatch.setattr(
        cascade,
        "get_yandex_vector_store_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
    )
    monkeypatch.setattr(cascade, "stream_speech", synthesize)
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())
    monkeypatch.setattr(CostService, "record_estimate", AsyncMock())
    return requests, closed, synthesized


def _completion(speech, tool, finish):
    text = "".join(speech) if isinstance(speech, tuple) else speech
    turn = (
        speech if isinstance(speech, dict) else {"action": "stay", "actions": [], "intent": "question", "speech": text}
    )
    return ChatCompletion.model_validate(
        {
            "id": "chatcmpl_native_1",
            "object": "chat.completion",
            "created": 0,
            "model": VOICE_ANSWER_MODEL,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish,
                    "message": {
                        "role": "assistant",
                        "content": text if tool else None,
                        "tool_calls": [
                            {
                                "id": tool["call_id"],
                                "type": "function",
                                "function": {"name": tool["name"], "arguments": tool["arguments"]},
                            }
                        ]
                        if tool
                        else [
                            {
                                "id": "call_conversation_turn_1",
                                "type": "function",
                                "function": {
                                    "name": "conversation_turn",
                                    "arguments": orjson.dumps({"basis": "Условия компании учтены", **turn}).decode(),
                                },
                            }
                        ],
                    },
                }
            ],
            "usage": {
                "prompt_tokens": 23,
                "completion_tokens": 7,
                "total_tokens": 30,
                "prompt_tokens_details": {"cached_tokens": 3},
            },
        }
    )


async def _record_reply_completion(dispatch, completed, errors, raw):
    try:
        await dispatch(raw)
    except Exception as exc:
        errors.append(exc)
        raise
    if provider_event(raw).get("type") == "response.done":
        completed.set()


def _hold_terminal(monkeypatch, owner, session, consuming):
    entered, release = asyncio.Event(), asyncio.Event()
    get = session.events.get
    dispatch = owner._cp_dispatch_provider_event

    async def receive():
        value = await get()
        if value is not None and isinstance(value[0], dict) and value[0]["type"] == "response.done" and not consuming:
            entered.set()
            await release.wait()
        return value

    async def consume(raw):
        if provider_event(raw).get("type") == "response.done" and consuming:
            entered.set()
            await release.wait()
        await dispatch(raw)

    monkeypatch.setattr(session.events, "get", receive)
    monkeypatch.setattr(owner, "_cp_dispatch_provider_event", consume)
    return entered, release


async def _reply(owner, session):
    return await _requested_reply(owner, session, {"type": "response.create"})


async def _requested_reply(owner, session, command):
    completed = asyncio.Event()
    errors = []
    dispatch = owner._cp_dispatch_provider_event
    owner._cp_dispatch_provider_event = partial(_record_reply_completion, dispatch, completed, errors)
    pump = asyncio.create_task(owner._cp_pump_provider())
    try:
        await owner._cp_send_provider(session, command)
        async with asyncio.timeout(3):
            await asyncio.wait({session.reply.task})
            await completed.wait()
        return session.reply
    finally:
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
        owner._cp_dispatch_provider_event = dispatch
        if errors:
            raise ExceptionGroup("Native lifecycle dispatch failed", errors)


def _recognizer(monkeypatch, recognizer):
    monkeypatch.setattr(cascade, "get_speech_transcriber", lambda: SimpleNamespace(open=lambda *args: recognizer()))


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_native_generation_expires_platform_hints_without_losing_history_or_supervision(
    monkeypatch,
    quiet_handler,
    factory,
):
    requests, _, _ = _providers(monkeypatch, "response.completed", "Стрижка стоит 1500 рублей.", None)
    owner = _owner(factory, quiet_handler)
    obsolete = "Перезвон ещё не назначен. Дождись подтверждения."
    supervisor = "Отвечай коротко, но сохраняй условия цены."
    current = "Перезвон оформлен и уже подтверждён вслух. Ответь на оставшийся вопрос."
    owner._cp_remember_whisper(obsolete)
    owner.state.messages.extend(
        [
            MessageBuilder.whisper_message(supervisor),
            MessageInput(SpeakerEnum.ASSISTANT, "Перезвонить завтра в 15:00, всё верно?"),
            MessageInput(SpeakerEnum.CALLER, "Да, верно. И сколько стоит стрижка?"),
            MessageInput(SpeakerEnum.ASSISTANT, "Готово, перезвоним вам завтра в 15:00."),
        ]
    )
    owner._cp_caller_turns = 2
    seed_callback(owner, "2026-10-04T12:00:00+00:00|")
    owner._cp_remember_whisper(current)
    session = _session(owner)
    try:
        reply = await _reply(owner, session)
        assert reply.text == "Стрижка стоит 1500 рублей."
        [request] = requests
        system = [row["content"] for row in request["messages"] if row["role"] == "system"]
        assert obsolete not in system
        assert supervisor in system
        assert current in system
        assert any("2026-10-04T12:00:00+00:00|" in content for content in system)
        assert any(row.get("content") == "Готово, перезвоним вам завтра в 15:00." for row in request["messages"])
        assert owner.state.messages[1].content == supervisor
    finally:
        await session.close()


def test_native_runtime_has_no_engine_selection():
    assert isinstance(get_voice_provider(), CascadeProvider)


@pytest.mark.parametrize("factory", [make_initialized_call_handler, make_initialized_web_handler])
def test_actual_constructors_select_native_intake_before_opening_a_session(factory):
    handler = factory()
    assert isinstance(handler.realtime, CascadeProvider)
    assert handler.provider_ws is None


async def test_a_cascade_carrier_leg_rejects_missing_voice_events_before_opening_the_session(monkeypatch):
    handler = make_call_handler()
    handler.provider_ws = None
    handler.realtime = CascadeProvider()
    with pytest.raises(RuntimeError, match="voice events"):
        await handler._cp_negotiate_caller_voice_source(False, False)
    assert handler.provider_ws is None


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_the_composed_engine_opens_an_in_process_session_bound_to_the_plane(quiet_handler, factory):
    owner = _owner(factory, quiet_handler)
    session = await owner._cp_connect_fresh_session()
    try:
        assert isinstance(session, CascadeSession)
        assert session.host is owner
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_native_action_selection_is_silent_and_uses_the_existing_action_owner(
    monkeypatch,
    quiet_handler,
    factory,
):
    turn = {
        "action": "stay",
        "actions": ["schedule_callback"],
        "intent": "other",
        "speech": "",
    }
    requests, _, synthesized = _providers(monkeypatch, "response.completed", turn, None)
    owner = _owner(factory, quiet_handler)
    owner.state.messages = [
        MessageInput(SpeakerEnum.CALLER, "Перезвоните завтра в три"),
        MessageInput(SpeakerEnum.ASSISTANT, "Завтра в 15:00 на этот номер, верно?"),
        MessageInput(SpeakerEnum.CALLER, "Да, верно."),
    ]
    session = _session(owner)
    del owner._launch_control_decision
    del owner._cp_spawn_control_tail
    classifier = AsyncMock(side_effect=AssertionError("Native turns must not run the parallel classifier"))
    monkeypatch.setattr(control_plane, "decide_route", classifier)
    owner._cp_resolve_callback = AsyncMock(return_value=True)
    owner._cp_ask_owed_callback_confirmation = AsyncMock(return_value=False)
    owner._maybe_recover_dead_turn = AsyncMock()
    owner._launch_control_decision(list(owner.state.messages), TurnPlacementEnum.NEW_TURN)
    try:
        reply = await _reply(owner, session)
        await owner._cp_await_tail()
        assert len(requests) == 1 and not synthesized
        assert reply.control.actions == [SideActionEnum.SCHEDULE_CALLBACK]
        assert json.loads(json.dumps(owner.tape.to_list()))
        assert not owner._cp_response_origins[reply.identity].audio_admitted
        owner._cp_resolve_callback.assert_awaited_once_with(SideActionEnum.SCHEDULE_CALLBACK, False, ControlAction.STAY)
        assert owner.debt.answered_turn == owner._cp_caller_turns
        classifier.assert_not_awaited()
        assert owner._cp_response_origins[reply.identity].control is None
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "action,intent,speech,receipt_at",
    [
        pytest.param(ControlAction.STAY, intent, speech, receipt_at, id=f"{label}-{receipt_at}")
        for intent, speech, label in (
            (CallerIntentEnum.OTHER, "", "quiet-acknowledgment"),
            (CallerIntentEnum.OTHER, "Поняла вас, спасибо.", "inconsistent-acknowledgment"),
            (CallerIntentEnum.OTHER, "Стрижка стоит тысячу пятьсот рублей.", "misclassified-price"),
            (CallerIntentEnum.OTHER, "Я передала номер сотрудникам, они свяжутся с вами.", "inconsistent-promise"),
            (CallerIntentEnum.QUESTION, "Стрижка стоит тысячу пятьсот рублей.", "independent-price"),
            (CallerIntentEnum.QUESTION, "Я передала номер сотрудникам, они свяжутся с вами.", "unheard-promise"),
            (CallerIntentEnum.HOLD, "", "hold"),
            (CallerIntentEnum.ASIDE, "", "aside"),
        )
        for receipt_at in ("before-generation", "during-generation", "during-synthesis", "queued-audio")
        if receipt_at not in ("during-synthesis", "queued-audio") or speech
    ]
    + [
        pytest.param(
            ControlAction.END,
            CallerIntentEnum.OTHER,
            "Стоимость ремонта определим после диагностики. До свидания!",
            receipt_at,
            id=f"terminal-speech-{receipt_at}",
        )
        for receipt_at in ("before-generation", "during-generation", "during-synthesis")
    ],
)
async def test_native_interrupted_callback_confirmation_keeps_delivery_with_the_notice_owner(
    monkeypatch,
    quiet_handler,
    factory,
    action,
    intent,
    speech,
    receipt_at,
):
    line = "Готово, перезвоним вам завтра в 15:00."
    receipt = "2099-01-02T12:00:00+00:00|"
    turn = {
        "action": action.value,
        "actions": [],
        "intent": intent.value,
        "speech": speech,
    }
    requests, _, synthesized = _providers(monkeypatch, "response.completed", turn, None)
    owner = _owner(factory, quiet_handler)
    owner.state.messages.append(MessageInput(SpeakerEnum.ASSISTANT, "готовы", interrupted=True))
    owner.state.messages.append(MessageInput(SpeakerEnum.CALLER, "Жду"))
    seed_callback(owner, receipt)
    notice = control_plane.CallbackResultNotice(
        callback_terms(receipt),
        None,
        None,
        line,
        "Перезвон уже оформлен.",
        control_plane.CallbackDeliveryEnum.PENDING,
    )
    owner._cp_callback_result_notice = notice
    owner._cp_synthesize_reengagement = AsyncMock(return_value=control_plane.SynthesizedSpeech(bytes(960), ()))
    owner._cp_resolve_callback = AsyncMock(side_effect=AssertionError("A receipt cannot book twice"))
    owner._apply_end_decision = AsyncMock(return_value=False)
    owner._maybe_recover_dead_turn = AsyncMock()
    session = _session(owner)
    if receipt_at != "before-generation":
        owner._cp_callback_result_notice = None
    if receipt_at == "during-generation":
        client = cascade.get_yandex_vector_store_client()
        create = client.chat.completions.create

        async def receipt_arrives(**kwargs):
            seed_callback(owner, receipt)
            owner._cp_callback_result_notice = notice
            return await create(**kwargs)

        monkeypatch.setattr(client.chat.completions, "create", receipt_arrives)
        monkeypatch.setattr(cascade, "get_yandex_vector_store_client", lambda: client)
    elif receipt_at == "during-synthesis":
        synthesize = cascade.stream_speech

        async def receipt_before_audio(*args):
            async with contextlib.aclosing(synthesize(*args)) as stream:
                async for pcm in stream:
                    seed_callback(owner, receipt)
                    owner._cp_callback_result_notice = notice
                    yield pcm

        monkeypatch.setattr(cascade, "stream_speech", receipt_before_audio)
    elif receipt_at == "queued-audio":
        receive = session.events.get

        async def receipt_at_consumption():
            event = await receive()
            if event is not None and isinstance(event[0], cascade.FirstAudio):
                seed_callback(owner, receipt)
                owner._cp_callback_result_notice = notice
            return event

        monkeypatch.setattr(session.events, "get", receipt_at_consumption)
    try:
        reply = await _reply(owner, session)
        if intent is CallerIntentEnum.OTHER and speech:
            assert owner._cp_response_origins[reply.identity].control is None
            assert synthesized == ([speech] if receipt_at in ("during-synthesis", "queued-audio") else [])
            assert not owner._cp_response_origins[reply.identity].audio_admitted
            owner._cp_send_provider = AsyncMock()
            await owner._cp_apply_control_tail(
                False,
                TurnVerdictEnum.EMPTY,
                reply.text,
                owner._cp_response_origins[reply.identity],
            )
            assert notice.delivery is control_plane.CallbackDeliveryEnum.PENDING
            assert owner.debt.answered_turn != owner._cp_caller_turns
            owner._cp_synthesize_reengagement.assert_not_awaited()
            owner._cp_resolve_callback.assert_not_awaited()
            owner._maybe_recover_dead_turn.assert_awaited_once_with(
                False,
                False,
                TurnVerdictEnum.EMPTY,
                side_acted=False,
            )
            return
        assert reply.control.intent is intent
        assert reply.text == ""
        assert synthesized == ([speech] if receipt_at in ("during-synthesis", "queued-audio") else [])
        assert not owner._cp_response_origins[reply.identity].audio_admitted
        assert len(requests) == 1
        assert not any(row.content == speech for row in owner.state.messages)
        owner._cp_send_provider = AsyncMock()
        await owner._cp_apply_control_tail(
            False,
            TurnVerdictEnum.EMPTY,
            reply.text,
            owner._cp_response_origins[reply.identity],
        )
        await owner._cp_drain_history()
        waiting = intent in (CallerIntentEnum.HOLD, CallerIntentEnum.ASIDE)
        assert (notice.delivery is control_plane.CallbackDeliveryEnum.HEARD) is not waiting
        assert owner._cp_synthesize_reengagement.await_count == (0 if waiting else 1)
        if not waiting:
            assert any(row.content == line and not row.interrupted for row in owner.state.messages)
        assert not any("передала номер сотрудникам" in row.content for row in owner.state.messages)
        owner._cp_resolve_callback.assert_not_awaited()
        if intent is CallerIntentEnum.QUESTION:
            owner._cp_send_provider.assert_awaited_once()
            assert owner.debt.answered_turn != owner._cp_caller_turns
        else:
            owner._cp_send_provider.assert_not_awaited()
            assert owner.debt.answered_turn == owner._cp_caller_turns
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_a_heard_callback_confirmation_permits_a_quiet_acknowledgment(monkeypatch, quiet_handler, factory):
    turn = {"action": "stay", "actions": [], "intent": "other", "speech": ""}
    requests, _, synthesized = _providers(monkeypatch, "response.completed", turn, None)
    owner = _owner(factory, quiet_handler)
    receipt = "2099-01-02T12:00:00+00:00|"
    seed_callback(owner, receipt)
    notice = control_plane.CallbackResultNotice(
        callback_terms(receipt),
        None,
        None,
        "Готово, перезвоним завтра в 15:00.",
        "Перезвон оформлен.",
        control_plane.CallbackDeliveryEnum.HEARD,
    )
    owner._cp_callback_result_notice = notice
    owner.state.messages = [
        MessageInput(SpeakerEnum.ASSISTANT, notice.line),
        MessageInput(SpeakerEnum.CALLER, "Готово"),
    ]
    owner._maybe_recover_dead_turn = AsyncMock(side_effect=AssertionError("An acknowledgment is not answer debt"))
    session = _session(owner)
    try:
        reply = await _reply(owner, session)
        assert reply.control is not None and reply.control.intent is CallerIntentEnum.OTHER
        assert not synthesized and len(requests) == 1
        await owner._cp_apply_control_tail(
            False,
            TurnVerdictEnum.EMPTY,
            reply.text,
            owner._cp_response_origins[reply.identity],
        )
        assert owner.debt.answered_turn == owner._cp_caller_turns
        assert notice.delivery is control_plane.CallbackDeliveryEnum.HEARD
        assert [row.content for row in owner.state.messages] == [notice.line, "Готово"]
        owner._maybe_recover_dead_turn.assert_not_awaited()
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("intent", [CallerIntentEnum.QUESTION, CallerIntentEnum.OTHER])
async def test_a_delivered_callback_does_not_silence_a_new_request(monkeypatch, quiet_handler, factory, intent):
    answer = "Да, работаем до восьми." if intent is CallerIntentEnum.QUESTION else "Хорошо, уточним адрес."
    requests, _, synthesized = _providers(
        monkeypatch,
        "response.completed",
        {"action": "stay", "actions": [], "intent": intent, "speech": answer},
        None,
    )
    owner = _owner(factory, quiet_handler)
    receipt = "2099-01-02T12:00:00+00:00|"
    seed_callback(owner, receipt)
    notice = control_plane.CallbackResultNotice(
        callback_terms(receipt),
        None,
        None,
        "Готово, перезвоним завтра в 15:00.",
        "Перезвон оформлен.",
        control_plane.CallbackDeliveryEnum.HEARD,
    )
    owner._cp_callback_result_notice = notice
    owner.state.messages = [
        MessageInput(SpeakerEnum.ASSISTANT, notice.line),
        MessageInput(
            SpeakerEnum.CALLER, "А вы до восьми работаете?" if intent is CallerIntentEnum.QUESTION else "Адрес другой"
        ),
    ]
    session = _session(owner)
    try:
        reply = await _reply(owner, session)
        assert synthesized == [answer] and len(requests) == 1
        assert reply.text == answer and reply.control.intent is intent
        assert notice.delivery is control_plane.CallbackDeliveryEnum.HEARD
        assert owner._completed_side_actions == {SideActionEnum.SCHEDULE_CALLBACK: receipt}
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("opening", [False, True])
async def test_a_reply_requested_for_an_already_settled_turn_is_still_generated(
    monkeypatch,
    quiet_handler,
    factory,
    opening,
):
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "и доставка бесплатная.", None)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    try:
        greeting = "Здравствуйте! Чем могу помочь?"
        if opening:
            owner._cp_caller_turns = 0
            owner.state.messages.clear()
            owner.state.waiting_for_initial_greeting = False
            prior = await _requested_reply(
                owner,
                session,
                {"type": "response.create", "response": {"opening_line": greeting}},
            )
            assert not requests and synthesized == [greeting]
            assert owner._cp_response_origins[prior.identity].audio_admitted
        owner._cp_mark_turn_answered(owner._cp_caller_turns, None)
        owner.debt.continuation_expected = True
        reply = await _reply(owner, session)
        assert reply.settled_at_request
        assert reply.request == {}
        assert len(requests) == 1
        assert synthesized == ([greeting] if opening else []) + ["и доставка бесплатная."]
        assert owner._cp_response_origins[reply.identity].audio_admitted
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("intent", [CallerIntentEnum.QUESTION, CallerIntentEnum.HOLD, CallerIntentEnum.ASIDE])
async def test_native_speech_and_waiting_do_not_start_a_second_inference(monkeypatch, quiet_handler, factory, intent):
    speech = "Цена 3200 рублей." if intent is CallerIntentEnum.QUESTION else ""
    native = {"action": "stay", "actions": [], "intent": intent, "speech": speech}
    requests, _, synthesized = _providers(monkeypatch, "response.completed", native, None)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    del owner._launch_control_decision
    del owner._cp_spawn_control_tail
    classify = AsyncMock(side_effect=AssertionError("Parallel classification is not a native turn"))
    monkeypatch.setattr(control_plane, "decide_route", classify)
    owner._cp_dispatch_side_action = AsyncMock()
    owner._maybe_recover_dead_turn = AsyncMock()
    owner._launch_control_decision(list(owner.state.messages), TurnPlacementEnum.NEW_TURN)
    try:
        reply = await _reply(owner, session)
        await owner._cp_await_tail()
        assert len(requests) == 1 and "".join(synthesized) == speech
        assert owner._cp_caller_intent is intent
        assert owner._cp_response_origins[reply.identity].control is None
        owner._cp_dispatch_side_action.assert_not_awaited()
        classify.assert_not_awaited()
        if intent is not CallerIntentEnum.QUESTION:
            assert not owner._cp_response_origins[reply.identity].audio_admitted
            owner._maybe_recover_dead_turn.assert_not_awaited()
        if intent is CallerIntentEnum.HOLD:
            assert owner._cp_holding
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("selection", ["route", "stay", "failed", "stale", "revised"])
async def test_team_selection_precedes_native_generation_and_has_one_authority(
    monkeypatch,
    quiet_handler,
    factory,
    selection,
):
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "Цена 3200 рублей.", None)
    owner = _owner(factory, quiet_handler)
    owner.assistant_config.teammates = [
        TeammateRef(assistant_id=uuid4(), name="Поддержка", specialty="Технические вопросы")
    ]
    session = _session(owner)
    entered, release, selecting = asyncio.Event(), asyncio.Event(), asyncio.Event()
    target = owner.assistant_config.teammates[0]
    select_current = owner._cp_composed_route

    async def select_route(response_id):
        selecting.set()
        return await select_current(response_id)

    owner._cp_composed_route = select_route

    async def classify(messages):
        routes = selection == "route" or (selection == "revised" and not entered.is_set())
        entered.set()
        await release.wait()
        return ControlOutcome(
            ControlAction.ROUTE if routes else ControlAction.STAY,
            target if routes else None,
            None,
            actions=[SideActionEnum.SCHEDULE_CALLBACK],
            intent=CallerIntentEnum.QUESTION,
            failed=selection == "failed",
        )

    owner._cp_classify = AsyncMock(side_effect=classify)
    owner._launch_intent_preverdict = Mock(side_effect=AssertionError("No parallel intent model"))
    del owner._launch_control_decision
    owner._launch_control_decision(list(owner.state.messages), TurnPlacementEnum.NEW_TURN)
    reply_task = asyncio.create_task(_reply(owner, session))
    try:
        async with asyncio.timeout(2):
            await entered.wait()
            await selecting.wait()
        assert not requests and not synthesized
        if selection == "stale":
            owner._cp_caller_turns += 1
        elif selection == "revised":
            owner._launch_control_decision(list(owner.state.messages), TurnPlacementEnum.OPEN_TURN)
        release.set()
        reply = await reply_task
        assert owner._cp_classify.await_count == (2 if selection == "revised" else 1)
        owner._launch_intent_preverdict.assert_not_called()
        if selection == "route":
            assert not requests and not synthesized
            assert reply.control.action is ControlAction.ROUTE and reply.control.target is target
            assert not reply.control.actions
        elif selection in ("stay", "revised"):
            assert len(requests) == 1 and synthesized == ["Цена 3200 рублей."]
            state = json.JSONDecoder().raw_decode(
                requests[0]["messages"][0]["content"].split("Текущее состояние платформы: ", 1)[1]
            )[0]
            assert state["actions"]["reachable_specialists"] == [{"name": "Поддержка", "scope": "Технические вопросы"}]
            assert str(target.assistant_id) not in orjson.dumps(state).decode()
            assert {tool["function"]["name"] for tool in requests[0]["tools"]} == {"conversation_turn"}
            owner.transfer_count = control_plane.LIMITS.MAX_TRANSFERS_PER_CALL
            assert not owner._cp_available_teammates()
            assert owner._cp_composed_action_state()["reachable_specialists"] == []
        else:
            assert not requests and not synthesized
            assert reply.control is None
    finally:
        release.set()
        await asyncio.gather(reply_task, return_exceptions=True)
        await session.close()
        owner._cancel_pending_control()
        await owner._cp_drain_costs()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_control_plus_speech_is_rejected_before_audio_or_action_admission(monkeypatch, quiet_handler, factory):
    native = {
        "action": "stay",
        "actions": ["schedule_callback"],
        "intent": "other",
        "speech": "Готово, перезвон назначен",
    }
    _, _, synthesized = _providers(monkeypatch, "response.completed", native, None)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    try:
        reply = await _reply(owner, session)
        completion = next(
            call.args[0]
            for call in owner._cp_record_response_usage.await_args_list
            if call.args[0].response_id == reply.identity
        )
        assert completion.status == "failed" and completion.control is None
        assert not completion.output and not synthesized
        assert owner._cp_response_origins[reply.identity].control is None
        assert not owner._cp_response_origins[reply.identity].audio_admitted
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("state", ["waiting", "interrupted", "answered", "not_heard", "missing_terms"])
async def test_a_native_followup_can_wait_only_for_a_delivered_unanswered_readback(
    monkeypatch,
    quiet_handler,
    factory,
    state,
):
    native = {"action": "stay", "actions": [], "intent": "other", "speech": ""}
    requests, _, synthesized = _providers(monkeypatch, "response.completed", native, None)
    owner = _owner(factory, quiet_handler)
    when = datetime(2099, 1, 2, 15, tzinfo=UTC)
    terms = control_plane.CallbackTerms(when, False, None, when.isoformat() + "|")
    line = "Перезвон ещё не назначен. Перезвонить 02.01 в 15:00, всё верно?"
    owner.state.messages = [MessageInput(SpeakerEnum.CALLER, "Перезвоните завтра в три часа")]
    if state != "not_heard":
        owner.state.messages.append(MessageInput(SpeakerEnum.ASSISTANT, line))
    owner._cp_callback_readback = control_plane.CallbackReadback(terms, None, 1, line)
    if state == "missing_terms":
        owner.state.messages = owner.state.messages[:1]
        owner._cp_callback_readback = None
        owner._cp_callback_attempt = control_plane.CallbackAttempt(SideActionEnum.SCHEDULE_CALLBACK, 0, True, None)
    if state == "interrupted":
        owner.state.messages[-1] = replace(owner.state.messages[-1], interrupted=True)
    elif state == "answered":
        owner.state.messages.append(MessageInput(SpeakerEnum.CALLER, "Да, подтверждаю"))
    session = _session(owner)
    del owner._cp_spawn_control_tail
    owner._cp_dispatch_side_action = AsyncMock()
    owner._maybe_recover_dead_turn = AsyncMock()
    try:
        reply = await _reply(owner, session)
        await owner._cp_await_tail()
        assert len(requests) == 1 and not synthesized
        assert (reply.control is not None) is (state == "waiting")
        assert (owner.debt.answered_turn == owner._cp_caller_turns) is (state == "waiting")
        owner._cp_dispatch_side_action.assert_not_awaited()
        if state == "waiting":
            owner._maybe_recover_dead_turn.assert_not_awaited()
            assert not owner._cp_holding
        if state == "missing_terms":
            _providers(monkeypatch, "response.completed", "Когда вам удобно перезвонить?", None)
            recovered = await _reply(owner, session)
            assert recovered.text == "Когда вам удобно перезвонить?"
            assert owner._cp_response_origins[recovered.identity].audio_admitted
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("terminal", ["response.completed", "response.failed", "eof"])
async def test_composed_generation_uses_the_real_completion_and_accounts_usage_on_both_legs(
    monkeypatch,
    quiet_handler,
    factory,
    terminal,
):
    requests, closed, synthesized = _providers(monkeypatch, terminal, "Цена 1500 рублей.", None)
    owner = _owner(factory, quiet_handler)
    seed_callback(owner, "2099-01-02T15:00:00+03:00|")
    session = _session(owner)
    try:
        reply = await _reply(owner, session)
        await owner._cp_drain_costs()
        completion = next(
            call.args[0]
            for call in owner._cp_record_response_usage.await_args_list
            if call.args[0].response_id == reply.identity
        )
        assert completion.status == (
            "completed" if terminal == "response.completed" else "failed" if terminal == "eof" else "incomplete"
        )
        assert requests[0]["reasoning_effort"] == "none"
        assert requests[0]["store"] is False
        assert requests[0]["max_tokens"] == cascade.CASCADE_REPLY_MAX_TOKENS
        assert "response_format" not in requests[0]
        assert requests[0]["tool_choice"] == "required"
        assert requests[0]["tools"][-1]["function"]["name"] == "conversation_turn"
        assert requests[0]["messages"][1:] == [{"role": "user", "content": "Сколько стоит?"}]
        state, offset = json.JSONDecoder().raw_decode(
            requests[0]["messages"][0]["content"].split("Текущее состояние платформы: ", 1)[1]
        )
        assert (
            requests[0]["messages"][0]["content"].split("Текущее состояние платформы: ", 1)[1][offset:]
            == CONVERSATION_BASIS_INSTRUCTION
        )
        assert state["actions"]["completed"] == {"schedule_callback": "2099-01-02T15:00:00+03:00|"}
        assert closed.is_set()
        if terminal == "response.completed":
            assert "".join(synthesized) == "Цена 1500 рублей."
        category = owner._cp_conversation_cost_category
        if terminal == "eof":
            assert any(call.args[2] is category for call in CostService.record_estimate.await_args_list)
        else:
            generation = next(call for call in CostService.record_cost.await_args_list if call.args[2] is category)
            assert generation.args[3] == VOICE_ANSWER_MODEL
            assert generation.args[4]["input_text_token"] == 20
            assert generation.args[4]["cached_input_text_token"] == 3
    finally:
        await session.close()


def test_each_leg_files_composed_generation_where_its_realtime_usage_goes():
    assert make_web_handler()._cp_conversation_cost_category is CostCategoryEnum.PLAYGROUND
    assert make_call_handler()._cp_conversation_cost_category is CostCategoryEnum.REALTIME_TOKENS


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_native_basis_is_validated_stripped_and_charged_before_delivery(
    monkeypatch,
    quiet_handler,
    factory,
    subtests,
    caplog,
):
    private = "BASIS_PRIVATE_92a8"
    retained = (
        "Вопрос об обязанностях оператора персональных данных. По базе: подключение аллои не освобождает "
        "бизнес от обязанностей оператора персональных данных — нужны согласия и уведомление Роскомнадзора."
    )
    oversized = private * (CONVERSATION_BASIS_MAX_CHARACTERS // len(private) + 1)
    for addition in ({}, {"basis": 12}, {"basis": ""}, {"basis": oversized}, {"basis": private}, {"basis": retained}):
        with subtests.test(addition=addition):
            valid = addition in ({"basis": private}, {"basis": retained})
            _, _, synthesized = _providers(monkeypatch, "response.completed", "Цена 1500 рублей.", None)
            owner = _owner(factory, quiet_handler)
            session = _session(owner)
            response = _completion(
                {
                    "action": "stay",
                    "actions": [] if valid else ["schedule_callback"],
                    "intent": "question",
                    "speech": "Цена 1500 рублей.",
                },
                None,
                "tool_calls",
            )
            arguments = orjson.loads(response.choices[0].message.tool_calls[0].function.arguments)
            arguments.pop("basis")
            arguments.update(addition)
            response.choices[0].message.tool_calls[0].function.arguments = orjson.dumps(arguments).decode()

            create = AsyncMock(return_value=response)
            monkeypatch.setattr(
                cascade,
                "get_yandex_vector_store_client",
                Mock(return_value=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))),
            )
            try:
                reply = await _reply(owner, session)
                await owner._cp_drain_history()
                await owner._cp_drain_costs()
                completion = owner._cp_record_response_usage.await_args.args[0]
                assert completion.status == ("completed" if valid else "failed")
                assert synthesized == (["Цена 1500 рублей."] if valid else [])
                if valid:
                    owner._cp_commit_assistant_turn.assert_awaited_once_with("Цена 1500 рублей.", None, False)
                else:
                    assert completion.control is None
                    owner._cp_commit_assistant_turn.assert_not_awaited()
                assert not owner._completed_side_actions
                basis = addition.get("basis")
                if isinstance(basis, str) and basis:
                    assert basis not in caplog.text
                    assert basis not in orjson.dumps([call.kwargs for call in create.await_args_list]).decode()
                    assert basis not in orjson.dumps(reply.output).decode()
                    assert not any(basis in row.content for row in owner.state.messages)
                generation = next(
                    call
                    for call in CostService.record_cost.await_args_list
                    if call.args[2] is owner._cp_conversation_cost_category
                )
                assert generation.args[4] == {
                    cascade.Unit.INPUT_TEXT_TOKEN: 20,
                    cascade.Unit.CACHED_INPUT_TEXT_TOKEN: 3,
                    cascade.Unit.OUTPUT_TEXT_TOKEN: 7,
                }
            finally:
                await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("complete", [False, True])
async def test_native_completion_uses_delivery_status_not_the_last_spoken_word(
    monkeypatch,
    quiet_handler,
    factory,
    complete,
):
    text = "По этому предложению все коллеги за"
    requests, _, synthesized = _providers(
        monkeypatch,
        "response.completed" if complete else "response.incomplete",
        text,
        None,
    )
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    try:
        reply = await _reply(owner, session)
        completion = next(
            call.args[0]
            for call in owner._cp_record_response_usage.await_args_list
            if call.args[0].response_id == reply.identity
        )
        assert completion.status == ("completed" if complete else "incomplete")
        assert len(requests) == 1
        assert synthesized == ([text] if complete else [])
        assert owner._cp_response_origins[reply.identity].audio_admitted is complete
        produced, verdict, _ = owner._cp_spawn_control_tail.call_args.args
        assert produced is complete
        assert verdict is (TurnVerdictEnum.COMPLETE if complete else TurnVerdictEnum.EMPTY)
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("stage", ["before-start", "search"])
async def test_a_delayed_composed_start_cannot_borrow_new_caller_authority(monkeypatch, quiet_handler, factory, stage):
    requests, _, _ = _providers(monkeypatch, "response.completed", "Устаревший ответ", None)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    entered, release = asyncio.Event(), asyncio.Event()

    async def search(store_id, query):
        entered.set()
        await release.wait()
        return ""

    if stage == "search":
        owner._cp_tool_dispatcher.vector_store_id = "vs_1"
        monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: SimpleNamespace(search=search))
    owner.turn.mark_response_requested()
    await session.send({"type": "response.create"})
    if stage == "before-start":
        owner._cp_caller_turns += 1
    pump = asyncio.create_task(owner._cp_pump_provider())
    try:
        async with asyncio.timeout(2):
            if stage == "search":
                await entered.wait()
                owner._cp_caller_turns += 1
                owner._cp_retire_response()
                release.set()
            await session.reply.task
        assert not requests
        origin = owner._cp_response_origins[session.reply.identity]
        assert origin.caller_turn == 1 and origin.retired
        assert not origin.audio_admitted
    finally:
        release.set()
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("actions", [[], [SideActionEnum.SCHEDULE_CALLBACK], [SideActionEnum.CANCEL_CALLBACK]])
async def test_a_reply_that_goes_stale_mid_synthesis_stops_its_speech_stream(
    monkeypatch, quiet_handler, factory, actions
):
    _providers(
        monkeypatch,
        "response.completed",
        {"action": "stay", "actions": actions, "intent": "question", "speech": "Стрижка стоит полторы тысячи."},
        None,
    )
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    speech_closed = asyncio.Event()

    async def speech(fragments, voice, role, rate, timeout, usage):
        try:
            async for text in fragments:
                usage.submitted_characters += len(text)
                yield b"\\x01\\x00" * 480
                owner._cp_caller_turns += 1
                yield b"\\x02\\x00" * 480
        finally:
            speech_closed.set()

    monkeypatch.setattr(cascade, "stream_speech", speech)
    try:
        reply = await _reply(owner, session)
        assert speech_closed.is_set()
        completion = next(
            call.args[0]
            for call in owner._cp_record_response_usage.await_args_list
            if call.args[0].response_id == reply.identity
        )
        assert completion.status == "cancelled"
        assert completion.control is None
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_callback_readback_recovery_has_one_native_request_owner(monkeypatch, quiet_handler, factory):
    decision = {"action": "stay", "actions": ["schedule_callback"], "intent": "other", "speech": ""}
    requests, _, synthesized = _providers(monkeypatch, "response.completed", decision, None)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    terms = callback_terms("2099-01-02T12:00:00+00:00|")
    ask = control_plane.CallbackConfirmationAsk(1, 0, terms, None, {"datetime": "02.01 в 15:00"})
    line = control_plane.callback_confirmation_line(ask.spoken, False)
    owner._cp_callback_request_sequence = 0
    owner._cp_callback_attempt = control_plane.CallbackAttempt(SideActionEnum.SCHEDULE_CALLBACK, 0, False, None)
    owner._cp_callback_confirmation_ask = ask
    owner._cp_synthesize_reengagement = AsyncMock(return_value=None)
    owner._cp_synthesize_line = AsyncMock(return_value=None)
    owner._cp_commit_assistant_turn = AsyncMock(wraps=type(owner)._cp_commit_assistant_turn.__get__(owner))
    owner._cp_create_callback = AsyncMock()
    del owner._cp_spawn_control_tail
    pump = asyncio.create_task(owner._cp_pump_provider())
    try:
        await owner._cp_send_provider(session, {"type": "response.create"})
        async with asyncio.timeout(3):
            while owner._cp_current_callback_readback() is None:
                await asyncio.sleep(0)
        await owner._cp_await_tail()
        await owner._cp_drain_history()
        completions = [call.args[0] for call in owner._cp_record_response_usage.await_args_list]
        assert len(completions) == 2
        assert all(completion.status is CompletionStatusEnum.COMPLETED for completion in completions)
        assert len(requests) == 1
        assert synthesized == [line]
        assert [row.content for row in owner.state.messages if row.speaker is SpeakerEnum.ASSISTANT] == synthesized
        assert owner._cp_current_callback_readback().line == line
        assert owner.debt.answered_turn == owner._cp_caller_turns
        owner._cp_create_callback.assert_not_awaited()
    finally:
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("kind", ["route", "callback"])
@pytest.mark.parametrize("supersession", [None, "receipt-before", "receipt-during", "caller"])
async def test_platform_recovery_speaks_the_canonical_line_without_generation_or_retrieval(
    monkeypatch,
    quiet_handler,
    factory,
    kind,
    supersession,
):
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "Я передам заявку сотрудникам.", None)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    owner._cp_composed_evidence = AsyncMock(side_effect=AssertionError("Known speech needs no knowledge lookup"))
    owner._cp_commit_assistant_turn = AsyncMock(wraps=type(owner)._cp_commit_assistant_turn.__get__(owner))
    line = (
        control_plane.ROUTE_UNAVAILABLE_LINE
        if kind == "route"
        else "Перезвон ещё не оформлен. Перезвонить завтра в 15:00, верно?"
    )
    command = {"type": "response.create", "response": {"control_line": line, "tool_choice": "none"}}
    notice = control_plane.CallbackResultNotice(
        callback_terms("2099-01-02T12:00:00+00:00|"),
        None,
        None,
        "Перезвон назначен на завтра в 15:00.",
        "Перезвон уже оформлен.",
        control_plane.CallbackDeliveryEnum.PENDING,
    )
    speech = cascade.stream_speech

    async def changed_speech(*args):
        async for pcm in speech(*args):
            if supersession == "receipt-during":
                owner._cp_callback_result_notice = notice
            elif supersession == "caller":
                owner._cp_caller_turns += 1
            yield pcm

    monkeypatch.setattr(cascade, "stream_speech", changed_speech)
    if supersession == "receipt-before":
        owner._cp_callback_result_notice = notice
    try:
        reply = await _requested_reply(owner, session, command)
        await owner._cp_drain_history()
        await owner._cp_drain_costs()
        assert not requests and synthesized == ([] if supersession == "receipt-before" else [line])
        if supersession is None:
            assert reply.control.action is ControlAction.STAY and not reply.control.actions
        assert owner._cp_response_origins[reply.identity].audio_admitted is (supersession is None)
        assert [row.content for row in owner.state.messages if row.speaker is SpeakerEnum.ASSISTANT] == (
            [line] if supersession is None else []
        )
        assert not any(
            call.args[2] is owner._cp_conversation_cost_category for call in CostService.record_cost.await_args_list
        )
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_protocol_failure_rejects_the_whole_turn_before_any_speech(monkeypatch, quiet_handler, factory, subtests):
    leaks = (
        'сейчас проверю. <tool_result>{"slots":["14:00"]}</tool_result>',
        'хорошо, записываю. {"services":[{"id":101}]} что-нибудь ещё?',
        "</think>Закрытый текст",
        "<think>Сначала проанализирую запрос.</think>",
        '{"name":"lookup_slots","arguments":{}}',
        "[TOOL_CALL_START]lookup_slots\n{}[TOOL_CALL_END]",
        '[tool_call_start]create_visit_73{"quantity":12}',
        "<lookup_slots/>",
        "<create_visit_73/>",
        "<conversation_turn/>",
        "<tool_result>Запись создана</tool_result>",
        "`<TOOL_RESULT>`цена 4500`</TOOL_RESULT>`",
        "```\nСтоимость — 4500 рублей.\n```",
        '<tool_search query="цены">',
        '{"query":"цены"}',
        'file_search{"query":"помощь с приложением',
    )
    cases = [(source, leak) for source in ("decision", "opening", "control") for leak in leaks]
    for source, leak in cases:
        with subtests.test(source=source, leak=leak):
            poisoned = f"Сейчас уточню. {leak} Стоимость — 4500 рублей."
            requests, _, synthesized = _providers(
                monkeypatch,
                "response.completed",
                {"action": "stay", "actions": ["schedule_callback"], "intent": "question", "speech": poisoned},
                None,
            )
            owner = _owner(factory, quiet_handler)
            if source == "opening":
                owner._cp_caller_turns = 0
                owner.state.messages.clear()
            owner._cp_commit_assistant_turn = AsyncMock(wraps=type(owner)._cp_commit_assistant_turn.__get__(owner))
            session = _session(owner)
            session.configuration = owner.realtime.build_session_update(
                owner.assistant_config,
                "Отвечай на вопрос",
                [LOOKUP, {**LOOKUP, "name": "create_visit_73"}, {**LOOKUP, "name": FILE_SEARCH_TOOL_NAME}],
            )["session"]
            owner._cp_spawn_tool_call = AsyncMock()
            initial_history = list(owner.state.messages)
            reconnect = AsyncMock(side_effect=AssertionError("A rejected native decision must not force reconnect"))
            monkeypatch.setattr(owner.realtime, "open_session", reconnect)
            try:
                command = {"type": "response.create"}
                if source == "opening":
                    command["response"] = {"opening_line": poisoned}
                elif source == "control":
                    command["response"] = {"control_line": poisoned, "tool_choice": "none"}
                reply = await _requested_reply(owner, session, command)
                await owner._cp_drain_history()
                await owner._cp_drain_costs()
                completion = owner._cp_record_response_usage.await_args.args[0]
                rejected_origin = owner._cp_response_origins[reply.identity]
                assert completion.status is CompletionStatusEnum.FAILED
                assert completion.response_id == reply.identity
                assert completion.control is None and reply.control is None
                assert not synthesized and not reply.text and not completion.output
                assert not session.calls and not session.anchored
                assert not rejected_origin.audio_admitted and rejected_origin.history is None
                owner._cp_send_response_audio.assert_not_awaited()
                owner._cp_commit_assistant_turn.assert_not_awaited()
                owner._cp_spawn_tool_call.assert_not_awaited()
                assert not owner._completed_side_actions
                assert owner.state.messages == initial_history
                assert owner.debt.answered_turn != owner._cp_caller_turns
                assert owner._cp_spawn_control_tail.call_args.args == (False, TurnVerdictEnum.CANCELLED, "")
                assert owner.provider_ws is session and session.state.name == "OPEN"
                assert not owner._reconnect_requested
                generation_costs = [
                    call
                    for call in CostService.record_cost.await_args_list
                    if call.args[2] is owner._cp_conversation_cost_category
                ]
                assert len(generation_costs) == int(source == "decision")
                if generation_costs:
                    assert generation_costs[0].args[4] == {
                        cascade.Unit.INPUT_TEXT_TOKEN: 20,
                        cascade.Unit.CACHED_INPUT_TEXT_TOKEN: 3,
                        cascade.Unit.OUTPUT_TEXT_TOKEN: 7,
                    }
                    assert generation_costs[0].args[5]["response_id"] == reply.identity
                assert not any(
                    call.args[2] is CostCategoryEnum.SPEECH_SYNTHESIS
                    for call in CostService.record_cost.await_args_list
                )

                answer = "Стоимость — 1500 рублей." if source == "decision" else "Здравствуйте! Чем помочь?"

                valid_answer = AsyncMock(return_value=_completion(answer, None, "tool_calls"))
                monkeypatch.setattr(
                    cascade,
                    "get_yandex_vector_store_client",
                    Mock(
                        return_value=SimpleNamespace(
                            chat=SimpleNamespace(completions=SimpleNamespace(create=valid_answer))
                        )
                    ),
                )
                if source == "opening":
                    command["response"]["opening_line"] = answer
                elif source == "control":
                    command["response"]["control_line"] = answer
                fresh = await _requested_reply(owner, session, command)
                await owner._cp_drain_history()
                await owner._cp_drain_costs()
                assert fresh.identity != reply.identity
                assert owner.provider_ws is session and not owner._reconnect_requested
                reconnect.assert_not_awaited()
                assert synthesized == [answer]
                assert owner._cp_response_origins[fresh.identity].audio_admitted
                owner._cp_commit_assistant_turn.assert_awaited_once_with(answer, None, False)
                assert [row.content for row in owner.state.messages if row.speaker is SpeakerEnum.ASSISTANT] == [answer]
                canonical = owner._cp_composed_context(owner._cp_tool_generation(), [])
                assert "4500" not in orjson.dumps(canonical).decode()
                assert poisoned not in orjson.dumps(canonical).decode()
                assert len(requests) == valid_answer.await_count == int(source == "decision")
                if source == "decision":
                    assert poisoned not in orjson.dumps(valid_answer.await_args.kwargs["messages"]).decode()
                    assert "4500" not in orjson.dumps(valid_answer.await_args.kwargs["messages"]).decode()
                    assert {tool["function"]["name"] for tool in requests[0]["tools"]} == {
                        "lookup_slots",
                        "create_visit_73",
                        "conversation_turn",
                    }
                assert [call.args[0].status for call in owner._cp_record_response_usage.await_args_list] == [
                    CompletionStatusEnum.FAILED,
                    CompletionStatusEnum.COMPLETED,
                ]
                owner._cp_spawn_tool_call.assert_not_awaited()
            finally:
                await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_a_validated_short_answer_is_synthesized_without_json(monkeypatch, quiet_handler, factory):
    _, _, synthesized = _providers(monkeypatch, "response.completed", ("Да.", " Работаем до восьми."), None)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    try:
        await _reply(owner, session)
        assert synthesized == ["Да. Работаем до восьми."]
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "text",
    [
        "Your appointment costs fifteen hundred rubles. Would you like more information?",
        "Model Context Protocol Inspector — инструмент для проверки подключения.",
    ],
)
async def test_spoken_answers_are_not_rejected_for_their_alphabet(monkeypatch, quiet_handler, factory, text):
    _, _, synthesized = _providers(monkeypatch, "response.completed", text, None)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    try:
        await _reply(owner, session)
        assert "".join(synthesized) == text
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("stage", ["recognition", "search", "generation", "terminal-queued", "terminal-consuming"])
async def test_a_bounded_local_reply_is_not_replaced_by_the_realtime_quiet_watchdog(
    monkeypatch,
    quiet_handler,
    factory,
    stage,
):
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "Уточните длину волос.", None)
    clock = DrivenClock()
    clock.advance(10)
    owner = _owner(partial(factory, clock=clock), quiet_handler)
    session = _session(owner)
    entered, release = asyncio.Event(), asyncio.Event()

    async def wait():
        entered.set()
        await release.wait()

    if stage == "recognition":
        session.recognized = asyncio.create_task(wait())
    elif stage == "search":
        owner._cp_tool_dispatcher.vector_store_id = "vs_1"

        async def search(store_id, query):
            await wait()
            return ""

        monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: SimpleNamespace(search=search))
    elif stage == "generation":
        create = cascade.get_yandex_vector_store_client().chat.completions.create

        async def delayed(**kwargs):
            await wait()
            return await create(**kwargs)

        monkeypatch.setattr(
            cascade,
            "get_yandex_vector_store_client",
            lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=delayed))),
        )
    else:
        entered, release = _hold_terminal(monkeypatch, owner, session, stage == "terminal-consuming")
    owner._cp_owe_the_caller()
    running = asyncio.create_task(_reply(owner, session))
    try:
        async with asyncio.timeout(1):
            await entered.wait()
            while not session.reply or not session.reply.started:
                await asyncio.sleep(0)
        admitted = session.reply
        assert owner.realtime.owns_response_timeout(session, admitted.identity)
        owner.clock.advance(control_plane.TIMEOUTS.PROVIDER_QUIET_DEADLINE + 1)
        await owner._cp_tick_response_debt()
        assert session.reply is admitted
        assert not admitted.cancelled
        assert not owner.debt.remedy_attempted
        release.set()
        await running
        if owner._patience_task is not None:
            await owner._patience_task
        assert len(requests) == 1
        assert "".join(synthesized) == "Уточните длину волос."
        assert owner._cp_response_origins[admitted.identity].audio_admitted
        assert owner._cp_response_origins[admitted.identity].completion_status == "completed"
        if factory is make_web_handler:
            assert any(call.args[0].get("type") == "audio" for call in owner.send_to_browser.await_args_list)
        else:
            assert owner.telephony.send_audio.await_count > 0
    finally:
        release.set()
        await session.close()
        await asyncio.gather(running, return_exceptions=True)
        if owner._cp_tail_task is not None:
            await asyncio.gather(owner._cp_tail_task, return_exceptions=True)


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("consuming", [False, True], ids=["terminal-queued", "terminal-consuming"])
@pytest.mark.parametrize("failure", ["deadline", "early-timeout"])
async def test_local_reply_deadline_releases_watchdog_ownership_and_records_unknown_usage(
    monkeypatch,
    quiet_handler,
    factory,
    consuming,
    failure,
):
    _providers(monkeypatch, "response.completed", "", None)
    clock = DrivenClock()
    clock.advance(10)
    owner = _owner(partial(factory, clock=clock), quiet_handler)
    session = _session(owner)
    monkeypatch.setattr(cascade, "CASCADE_REPLY_TIMEOUT", 0.05 if failure == "deadline" else 1)
    entered, release = _hold_terminal(monkeypatch, owner, session, consuming)

    async def stalled(**kwargs):
        if failure == "early-timeout":
            raise TimeoutError("provider timed out before the body deadline")
        await asyncio.Event().wait()

    monkeypatch.setattr(
        cascade,
        "get_yandex_vector_store_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=stalled))),
    )
    owner._cp_owe_the_caller()
    running = asyncio.create_task(_reply(owner, session))
    try:
        async with asyncio.timeout(1):
            await entered.wait()
        admitted = session.reply
        assert admitted.generation_started
        assert owner.realtime.owns_response_timeout(session, admitted.identity)
        owner.clock.advance(control_plane.TIMEOUTS.PROVIDER_QUIET_DEADLINE + 1)
        await owner._cp_tick_response_debt()
        assert session.reply is admitted and not admitted.cancelled
        assert not owner.debt.remedy_attempted
        release.set()
        reply = await running
        await owner._cp_drain_costs()
        assert reply.task.done()
        assert not owner.realtime.owns_response_timeout(session, reply.identity)
        completion = next(
            call.args[0]
            for call in owner._cp_record_response_usage.await_args_list
            if call.args[0].response_id == reply.identity
        )
        assert completion.status == "failed"
        assert completion.failure is (
            CompletionFailureReasonEnum.NATIVE_REPLY_DEADLINE_EXHAUSTED if failure == "deadline" else None
        )
        assert completion.error == (
            "Conversation reply deadline exhausted" if failure == "deadline" else "Conversation generation failed"
        )
        assert owner._cp_spawn_control_tail.call_args.args[1] is (
            TurnVerdictEnum.DEADLINE_EXHAUSTED if failure == "deadline" else TurnVerdictEnum.CANCELLED
        )
        assert not completion.output
        assert not owner._cp_send_response_audio.await_count
        assert CostService.record_estimate.await_args.args[4] is None
    finally:
        release.set()
        await session.close()
        await asyncio.gather(running, return_exceptions=True)


@pytest.mark.usefixtures("native_stage_database")
@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("boundary", ["generation", "route-notice", "heard-prefix", "compound"])
async def test_native_reply_deadline_reaches_notice_playback_and_normal_end(
    monkeypatch,
    native_vendor_seams,
    create_call,
    db_session,
    factory,
    boundary,
):
    decision = {"action": "stay", "actions": ["schedule_callback"], "intent": "question", "speech": "Цена 1500 рублей."}
    requests, _, _ = _providers(
        monkeypatch,
        "response.completed",
        decision if boundary == "compound" else "Цена 1500 рублей. Доставка бесплатно.",
        None,
    )
    clock = DrivenClock()
    clock.advance(2)
    owner = factory(clock=clock)
    owner._cp_on_accepted_caller_turn()
    if boundary == "compound":
        owner._cp_resolve_callback = AsyncMock(return_value=True)
    if factory is make_call_handler:
        owner.call = await create_call(call_sid="CA" + uuid4().hex)
        owner.call_id = str(owner.call.id)
        owner.telephony_control.terminate_call.return_value = True
        monkeypatch.setattr("src.handlers.call.publish_workspace_event", AsyncMock())
    await owner._cp_commit_caller_turn("Сколько стоит?", TurnPlacementEnum.NEW_TURN)
    owner._cp_conversation_context().participants[0] = ConversationParticipant(None, "Тест")
    session = _session(owner)
    send = AsyncMock(wraps=session.send)
    monkeypatch.setattr(session, "send", send)
    reconnect = AsyncMock(side_effect=AssertionError("An exhausted native reply must not reconnect"))
    monkeypatch.setattr(CascadeProvider, "open_session", reconnect)
    monkeypatch.setattr(cascade, "CASCADE_REPLY_TIMEOUT", 0.2)

    async def stalled(**kwargs):
        requests.append(kwargs)
        await asyncio.Event().wait()

    async def speech(fragments, voice, role, rate, timeout, usage):
        async for text in fragments:
            usage.submitted_characters += len(text)
        if boundary in ("route-notice", "compound"):
            await asyncio.Event().wait()
        pcm = b"\x01\x00" * (CASCADE_RATE // 2)
        usage.received_bytes += len(pcm)
        yield pcm
        await asyncio.Event().wait()

    async def recognize(pcm, rate, usage):
        assert pcm and rate == owner._cp_audio_rate
        usage.submitted_bytes = usage.sent_bytes = len(pcm)
        yield (SpeechWord("Цена", 0, 50),)
        usage.completed = True

    if boundary in ("heard-prefix", "route-notice", "compound"):
        monkeypatch.setattr(cascade, "stream_speech", speech)
        monkeypatch.setattr(control_plane, "transcribe_clip", recognize)
    else:
        monkeypatch.setattr(
            cascade,
            "get_yandex_vector_store_client",
            lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=stalled))),
        )
    command = {"type": "response.create"}
    if boundary == "route-notice":
        owner._cp_route_repaired_turn = owner._cp_caller_turns
        command = control_plane.route_recovery_command()
    try:
        reply = await _requested_reply(owner, session, command)
        await asyncio.wait_for(owner._cp_await_tail(), 2)
        if factory is make_call_handler:
            assert owner.hangup_state.requested and owner.tasks.hangup_playback is not None
            await asyncio.wait_for(owner.tasks.hangup_playback, 2)
            owner.telephony_control.terminate_call.assert_awaited_once_with(owner.call.call_sid)
            assert owner.provider_ws is None and session.state.name == "CLOSED"
            assert owner.telephony.send_audio.await_count > 0
        else:
            assert owner.state.finalized
            frames = [call.args[0] for call in owner.send_to_browser.await_args_list]
            assert [frame["reason"] for frame in frames if frame["type"] == "call_ended"] == ["assistant_request"]
            assert any(frame["type"] == "audio" for frame in frames)
        await owner._cp_drain_history()
        await owner._cp_drain_costs()
        origin = owner._cp_response_origins[reply.identity]
        assert origin.failure is CompletionFailureReasonEnum.NATIVE_REPLY_DEADLINE_EXHAUSTED
        assert origin.completion_status == "failed" and reply.task.done()
        assert origin.audio_admitted is (boundary == "heard-prefix")
        expected = (["Цена"] if boundary == "heard-prefix" else []) + [control_plane.PROVIDER_STALLED_LINE]
        heard = [row for row in owner.state.messages if row.speaker == SpeakerEnum.ASSISTANT]
        assert [row.content for row in heard] == expected
        assert [row.interrupted for row in heard] == ([True] if boundary == "heard-prefix" else []) + [False]
        if factory is make_call_handler:
            persisted = (
                (
                    await db_session.execute(
                        select(Message)
                        .where(Message.call_id == owner.call.id, Message.speaker == SpeakerEnum.ASSISTANT)
                        .order_by(Message.sequence)
                    )
                )
                .scalars()
                .all()
            )
            assert [(row.content, row.interrupted) for row in persisted] == [
                (row.content, row.interrupted) for row in heard
            ]
        unknown = [
            call.args
            for call in CostService.record_estimate.await_args_list
            if call.args[6].get("response_id") == reply.identity
        ]
        assert [(args[2], args[4]) for args in unknown] == [
            (
                CostCategoryEnum.SPEECH_SYNTHESIS
                if boundary in ("heard-prefix", "route-notice", "compound")
                else owner._cp_conversation_cost_category,
                None,
            )
        ]
        assert session.reply is reply and len(requests) == int(boundary != "route-notice")
        assert len(directed_requests(wire_frames(session))) == 1
        assert owner.debt.reconnects == owner.debt.cancelled_redrives == 0
        assert not owner.debt.owed and not owner.debt.remedy_attempted and not owner._reconnect_requested
        reconnect.assert_not_awaited()
        if boundary == "compound":
            owner._cp_resolve_callback.assert_awaited_once()
    finally:
        await session.close()
        await drain_handlers([owner])


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_receive_loop_can_join_a_cancelled_native_reply_before_consuming_its_terminal(
    monkeypatch,
    quiet_handler,
    factory,
):
    _providers(monkeypatch, "response.completed", "", None)
    generating, joined, consumed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def stalled(**kwargs):
        generating.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(
        cascade,
        "get_yandex_vector_store_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=stalled))),
    )
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    dispatch = owner._cp_dispatch_provider_event

    async def receive(raw):
        if provider_event(raw).get("type") == "session.updated":
            current = session.reply
            session.cancel_reply()
            await asyncio.wait({current.task})
            joined.set()
            return
        await dispatch(raw)
        if provider_event(raw).get("type") == "response.done":
            consumed.set()

    monkeypatch.setattr(owner, "_cp_dispatch_provider_event", receive)
    pump = asyncio.create_task(owner._cp_pump_provider())
    try:
        await owner._cp_send_provider(session, {"type": "response.create"})
        async with asyncio.timeout(1):
            await generating.wait()
        await session.send({"type": "session.update", "session": session.configuration})
        async with asyncio.timeout(0.25):
            await joined.wait()
            await consumed.wait()
        reply = session.reply
        assert reply.task.cancelled()
        completion = owner._cp_record_response_usage.await_args.args[0]
        assert completion.response_id == reply.identity
        assert completion.status == "cancelled"
        assert completion.failure is None
        assert not completion.output
        assert not owner.realtime.owns_response_timeout(session, reply.identity)
        assert not owner._cp_send_response_audio.await_count
    finally:
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
        await owner._cp_drain_costs()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("acknowledge", [False, True], ids=["unconsumed", "consumed"])
@pytest.mark.parametrize("prefix", [False, True], ids=["silent", "heard-prefix"])
async def test_local_reply_cancellation_finishes_its_terminal_without_swallowing_cancellation(
    monkeypatch,
    quiet_handler,
    factory,
    acknowledge,
    prefix,
):
    requests, _, _ = _providers(monkeypatch, "response.completed", "Уточню стоимость.", None)
    monkeypatch.setattr(cascade, "CASCADE_TERMINAL_TIMEOUT", 0.05)
    generating = asyncio.Event()

    async def stalled(**kwargs):
        generating.set()
        await asyncio.Event().wait()

    if prefix:

        async def synthesis(fragments, voice, role, rate, timeout, usage):
            async for text in fragments:
                usage.submitted_characters += len(text)
                pcm = b"\x01\x00" * 480
                usage.received_bytes += len(pcm)
                yield pcm
                generating.set()
                await asyncio.Event().wait()

        monkeypatch.setattr(cascade, "stream_speech", synthesis)
    else:
        monkeypatch.setattr(
            cascade,
            "get_yandex_vector_store_client",
            lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=stalled))),
        )
    clock = DrivenClock()
    clock.advance(10)
    owner = _owner(partial(factory, clock=clock), quiet_handler)
    session = _session(owner)
    entered, release = _hold_terminal(monkeypatch, owner, session, True)
    running = asyncio.create_task(_reply(owner, session))
    try:
        async with asyncio.timeout(1):
            await generating.wait()
            if prefix:
                clock.advance(2)
                await owner._cp_release_patience_now()
                assert owner.turn.audio_forwarded
                if factory is make_web_handler:
                    assert any(call.args[0].get("type") == "audio" for call in owner.send_to_browser.await_args_list)
                else:
                    assert owner.telephony.send_audio.await_count > 0
            session.cancel_reply()
            await entered.wait()
            if acknowledge:
                release.set()
            await asyncio.wait({session.reply.task})
        reply = session.reply
        assert session.reply.task.cancelled()
        assert not owner.realtime.owns_response_timeout(session, session.reply.identity)
        if acknowledge:
            await running
        if prefix:
            clock.advance(control_plane.TIMEOUTS.PROVIDER_QUIET_DEADLINE * 3)
            await owner._cp_tick_response_debt()
            assert session.reply is reply
            assert len(requests) == 1
        release.set()
        reply = await running
        completion = owner._cp_record_response_usage.await_args.args[0]
        assert completion.response_id == reply.identity
        assert completion.status == "cancelled"
        if not prefix:
            assert not completion.output
            assert not owner._cp_send_response_audio.await_count
        await owner._cp_drain_costs()
        assert CostService.record_estimate.await_args.args[4] is None
    finally:
        release.set()
        await session.close()
        await asyncio.gather(running, return_exceptions=True)


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "failure",
    [
        "queued",
        "consuming",
        "full",
        "failed-put",
        "failed-consumer",
        "close",
        "consumer-close",
        "cancel",
        "replacement",
        "reply-deadline",
    ],
)
async def test_local_terminal_delivery_is_bounded_when_the_consumer_cannot_acknowledge(
    monkeypatch,
    quiet_handler,
    factory,
    failure,
):
    monkeypatch.setattr(cascade, "CASCADE_TERMINAL_TIMEOUT", 0.05)
    if failure == "reply-deadline":
        monkeypatch.setattr(cascade, "CASCADE_REPLY_TIMEOUT", 0.1)
        monkeypatch.setattr(cascade, "CASCADE_TERMINAL_TIMEOUT", 0.5)
    turn = {"action": "stay", "actions": [], "intent": "hold", "speech": ""}
    tool = {"type": "function_call", "call_id": "call_expired_terminal_1", "name": "lookup_slots", "arguments": "{}"}
    requests, _, synthesized = _providers(
        monkeypatch, "response.completed", "" if failure == "queued" else turn, tool if failure == "queued" else None
    )
    owner = _owner(factory, quiet_handler)
    owner._cp_spawn_tool_call = AsyncMock()
    session = _session(owner)
    if failure == "queued":
        session.configuration = owner.realtime.build_session_update(
            owner.assistant_config,
            "Отвечай на вопрос",
            [LOOKUP],
        )["session"]
    terminal, release = asyncio.Event(), asyncio.Event()
    iterator = session.__aiter__()
    pending = None
    put = session.events.put

    async def queue(value):
        if isinstance(value[0], dict) and value[0]["type"] == "response.done":
            terminal.set()
            if failure == "full":
                for _ in range(CASCADE_EVENT_QUEUE):
                    session.events.put_nowait(({"type": "noop"}, None))
            elif failure == "failed-put":
                raise ConnectionError("terminal queue failed")
        await put(value)

    get = session.events.get

    async def receive():
        await release.wait()
        return await get()

    monkeypatch.setattr(session.events, "put", queue)
    try:
        await owner._cp_send_provider(session, {"type": "response.create"})
        reply = session.reply
        created = await anext(iterator)
        await owner._cp_dispatch_provider_event(created)
        monkeypatch.setattr(session.events, "get", receive)
        pending = asyncio.create_task(anext(iterator))
        async with asyncio.timeout(1):
            await terminal.wait()
        assert requests and not synthesized
        if failure == "failed-put":
            with pytest.raises(ConnectionError, match="terminal delivery failed"):
                await reply.task
        else:
            assert owner.realtime.owns_response_timeout(session, reply.identity)
            if failure in ("consuming", "failed-consumer", "consumer-close"):
                release.set()
                completed = await pending
                assert completed["type"] == "response.done"
                assert completed["response"]["status"] == "completed"
                assert not completed["response"]["output"]
                if failure == "failed-consumer":
                    with pytest.raises(ConnectionError, match="terminal consumer failed"):
                        await iterator.athrow(ConnectionError("terminal consumer failed"))
                elif failure == "consumer-close":
                    async with asyncio.timeout(1):
                        await session.close()
            elif failure == "close":
                async with asyncio.timeout(1):
                    await session.close()
            elif failure == "cancel":
                reply.task.cancel()
            elif failure == "replacement":
                owner._cp_tool_dispatcher.generation += 1
                await session.send({"type": "session.update", "session": session.configuration})
                assert reply.cancelled
            async with asyncio.timeout(0.25 if failure == "reply-deadline" else 1):
                await asyncio.wait({reply.task})
            if failure in ("close", "consumer-close", "cancel", "replacement"):
                assert reply.task.cancelled()
            elif failure in ("queued", "consuming", "full", "reply-deadline"):
                with pytest.raises(ConnectionError, match="terminal delivery failed"):
                    reply.task.result()
            else:
                reply.task.result()
        assert not owner.realtime.owns_response_timeout(session, reply.identity)
        assert not owner.turn.audio_forwarded
        assert not owner._cp_record_response_usage.await_count
        owner._cp_spawn_tool_call.assert_not_awaited()
        if failure in ("queued", "consuming", "full", "failed-put", "reply-deadline"):
            assert session.failure is not None
            if failure == "queued":
                assert reply.output == [tool]
            with pytest.raises(ConnectionError, match="terminal delivery failed"):
                await session.send({"type": "response.create"})
            with pytest.raises(ConnectionError, match="terminal delivery failed"):
                await session.append(b"\x01\x00")
            release.set()
            with pytest.raises(ConnectionError, match="terminal delivery failed"):
                if failure == "consuming":
                    await anext(iterator)
                else:
                    await pending
            assert session.reply is reply
            assert len(requests) == 1
            assert not owner._cp_record_response_usage.await_count
            owner._cp_spawn_tool_call.assert_not_awaited()
        elif failure == "replacement":
            release.set()
            completed = await pending
            assert completed["response"]["id"] == reply.identity
            await owner._cp_dispatch_provider_event(completed)
            assert owner._cp_response_origins[reply.identity].completion_status == "completed"
            owner._cp_record_response_usage.assert_awaited_once()
            assert not owner._cp_send_response_audio.await_count
        else:
            assert session.failure is None
    finally:
        await session.close()
        release.set()
        if pending is not None:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        await iterator.aclose()
        await owner._cp_drain_costs()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_delayed_native_recognition_preserves_correction_evidence_and_delivers_its_answer(
    monkeypatch,
    quiet_handler,
    factory,
):
    correction = "фамилия не лукина а лунева"
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "Поняла, фамилия Лунёва.", None)
    owner = _owner(partial(factory, clock=DrivenClock()), quiet_handler)
    owner.state.messages.clear()
    owner.update_call_messages.side_effect = owner.state.messages.append
    owner._cp_replay.forwarded((bytes(CASCADE_RATE * 2 * 2),), CASCADE_RATE, 1)
    owner._cp_replay.committed()
    owner._cp_replay.requested()
    owner._cp_words_owed = owner._cp_reply_awaits_words = True
    owner._cp_owe_the_caller()
    session = _session(owner)
    entered, release = asyncio.Event(), asyncio.Event()

    async def recognize():
        entered.set()
        await release.wait()
        await owner._cp_ingest_caller_transcript(
            {
                "item_id": "input_correction_1",
                "content_index": 0,
                "transcript": correction,
            }
        )

    session.recognized = asyncio.create_task(recognize())
    running = asyncio.create_task(_reply(owner, session))
    try:
        async with asyncio.timeout(1):
            await entered.wait()
            while session.reply is None or not session.reply.started:
                await asyncio.sleep(0)
        owner.clock.advance(control_plane.WORDS_WAIT_MS / 1000 + 0.1)
        if owner._words_task is not None:
            await owner._words_task
        owner._cp_replay.forwarded((bytes(int(CASCADE_RATE * 2 * 0.66)),), CASCADE_RATE, 1)
        owner._cp_replay.committed()
        owner._cp_replay.requested()
        release.set()
        await running
        if owner._patience_task is not None:
            await owner._patience_task
        assert [message.content for message in owner.state.messages if message.speaker is SpeakerEnum.CALLER] == [
            correction
        ]
        assert correction in str(requests[0]["messages"])
        assert "".join(synthesized) == "Поняла, фамилия Лунёва."
        assert owner._cp_response_origins[session.reply.identity].audio_admitted
        assert owner._cp_response_origins[session.reply.identity].caller_turn == owner._cp_caller_turns
        if factory is make_web_handler:
            assert any(call.args[0].get("type") == "audio" for call in owner.send_to_browser.await_args_list)
        else:
            owner.telephony.send_audio.assert_awaited_once()
    finally:
        release.set()
        await session.close()
        await asyncio.gather(running, return_exceptions=True)
        await owner._cp_drain_costs()


@pytest.mark.parametrize("junk", ["", "…"], ids=["empty", "punctuation"])
async def test_short_browser_junk_does_not_cancel_the_heard_native_answer(monkeypatch, quiet_handler, junk):
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "Стрижка стоит 1500 рублей.", None)
    release = asyncio.Event()
    synthesis = cascade.stream_speech

    async def paused_synthesis(fragments, voice, role, rate, timeout, usage):
        async for pcm in synthesis(fragments, voice, role, rate, timeout, usage):
            yield pcm
            await release.wait()
            usage.received_bytes += len(pcm)
            yield pcm

    class Recognizer:
        def __init__(self):
            self.finished = asyncio.Event()

        async def send(self, pcm):
            pass

        async def finish(self):
            self.finished.set()

        async def __aiter__(self):
            await self.finished.wait()
            yield TranscriptUpdate(junk, True)

    monkeypatch.setattr(cascade, "stream_speech", paused_synthesis)
    monkeypatch.setattr(control_plane, "score_caller_window", lambda *args: EndOfUtterance(True, 1.0))
    _recognizer(monkeypatch, Recognizer)
    owner = _owner(partial(make_web_handler, clock=DrivenClock()), quiet_handler)
    recognized = AsyncMock(wraps=owner._cp_ingest_caller_transcript)
    monkeypatch.setattr(owner, "_cp_ingest_caller_transcript", recognized)
    session = _session(owner)
    running = asyncio.create_task(_reply(owner, session))
    try:
        async with asyncio.timeout(2):
            while not any(call.args[0].get("type") == "audio" for call in owner.send_to_browser.await_args_list):
                await asyncio.sleep(0)
        answer = session.reply
        assert answer.started and not answer.task.done()
        origin = owner._cp_response_origins[answer.identity]
        assert origin.audio_admitted
        await owner._cp_own_playout(True)
        await owner._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
        for _ in range(5):
            await owner._cp_caller_turns_frame(b"\x01\x00" * (CASCADE_RATE // 50), CASCADE_RATE)
            owner.clock.advance(0.02)
        await owner._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
        while pending := [task for task in owner._caller_side_tasks or () if not task.done()]:
            await asyncio.gather(*pending)
        assert owner.caller_turn.provisional_pending
        assert owner._words_task is None
        assert not owner._cp_reply_awaits_words
        assert session.reply is answer and not answer.cancelled
        async with asyncio.timeout(2):
            while not recognized.await_count:
                await asyncio.sleep(0)
        event = recognized.await_args.args[0]
        assert event["item_id"].startswith("input_")
        assert event["content_index"] == 0 and not event["incomplete"]
        assert event["transcript"] == junk
        assert not owner.caller_turn.provisional_pending
        assert owner._cp_caller_turns == 1
        assert not origin.retired and not answer.cancelled
        assert session.reply is answer
        assert len(requests) == 1
        assert [message.content for message in owner.state.messages if message.speaker is SpeakerEnum.CALLER] == [
            "Сколько стоит?"
        ]
        release.set()
        await running
        assert not answer.cancelled
        assert origin.completion_status == "completed"
        assert "".join(synthesized) == "Стрижка стоит 1500 рублей."
        audio = [call.args[0] for call in owner.send_to_browser.await_args_list if call.args[0].get("type") == "audio"]
        assert len(audio) == 2
        assert not any(call.args[0].get("type") == "stop_playback" for call in owner.send_to_browser.await_args_list)
    finally:
        release.set()
        await session.close()
        await asyncio.gather(running, return_exceptions=True)
        await owner._cp_drain_costs()


@pytest.mark.parametrize(
    "playback_finishes_first", [False, True], ids=["words-during-playback", "words-after-playback"]
)
async def test_native_carrier_recognition_after_provisional_expiry_delivers_one_corrected_answer(
    monkeypatch,
    quiet_handler,
    playback_finishes_first,
):
    correction = "фамилия не лукина а лунева"
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "Поняла, фамилия Лунёва.", None)
    entered, release = asyncio.Event(), asyncio.Event()

    class Recognizer:
        async def send(self, pcm):
            pass

        async def finish(self):
            pass

        async def __aiter__(self):
            entered.set()
            await release.wait()
            yield TranscriptUpdate(correction, True)

    _recognizer(monkeypatch, Recognizer)
    owner = _owner(partial(make_call_handler, clock=DrivenClock()), quiet_handler)
    owner.state.messages.clear()
    owner.update_call_messages.side_effect = owner.state.messages.append
    owner._cp_init_caller_turns()
    session = _session(owner)
    pump = asyncio.create_task(owner._cp_pump_provider())
    try:
        owner.caller_turn.playout_started()
        await owner._cp_run_caller_intents(owner.caller_turn.voice_started())
        for _ in range(100):
            await owner._cp_run_caller_intents(owner.caller_turn.caller_audio(bytes(CASCADE_RATE // 25), CASCADE_RATE))
            owner.clock.advance(0.02)
        (score,) = owner.caller_turn.silence_began()
        owner.caller_turn.endpoint_scored(score.score_id, True, 1.0)
        current_input = session.input
        assert current_input is not None
        await owner._cp_run_caller_intents(owner.caller_turn.voice_ended())
        async with asyncio.timeout(1):
            await entered.wait()
        assert owner.caller_turn.provisional_pending
        assert session.reply is None and not session.replies
        assert not requests and not synthesized
        assert owner._words_task is None and not owner._cp_reply_awaits_words
        owner.clock.advance(MANUAL_PROVISIONAL_WAIT_MS / 1000 + 0.1)
        await owner._cp_tick_caller_turns()
        assert not owner.caller_turn.provisional_pending
        assert session.reply is None and not requests
        if playback_finishes_first:
            await owner._cp_own_playout(False)
        release.set()
        async with asyncio.timeout(2):
            while not owner.telephony.send_audio.await_count or any(not task.done() for task in session.replies):
                await asyncio.sleep(0)
        assert [message.content for message in owner.state.messages if message.speaker is SpeakerEnum.CALLER] == [
            correction
        ]
        assert len(requests) == 1
        assert correction in str(requests[0]["messages"])
        assert "".join(synthesized) == "Поняла, фамилия Лунёва."
        assert session.reply.recognized is current_input.task
        origin = owner._cp_response_origins[session.reply.identity]
        assert origin.caller_turn == owner._cp_caller_turns
        assert origin.audio_admitted and not origin.retired
        owner.telephony.send_audio.assert_awaited_once()
    finally:
        release.set()
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
        await owner._cp_drain_costs()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("older_text", ["", "Хочу узнать цену"])
@pytest.mark.parametrize("newer_committed", [False, True])
async def test_late_native_recognition_cannot_settle_a_newer_pending_input(
    monkeypatch,
    quiet_handler,
    factory,
    older_text,
    newer_committed,
):
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "Поняла, фамилия Лунёва.", None)
    releases = [asyncio.Event(), asyncio.Event()]
    entered = [asyncio.Event(), asyncio.Event()]
    recognizers = []

    class Recognizer:
        def __init__(self):
            self.index = len(recognizers)
            recognizers.append(self)

        async def send(self, pcm):
            pass

        async def finish(self):
            pass

        async def __aiter__(self):
            entered[self.index].set()
            await releases[self.index].wait()
            yield TranscriptUpdate(older_text if self.index == 0 else "Фамилия Лунёва", True)

    _recognizer(monkeypatch, Recognizer)
    owner = _owner(partial(factory, clock=DrivenClock()), quiet_handler)
    owner.state.messages.clear()
    owner.update_call_messages.side_effect = owner.state.messages.append
    owner._cp_init_caller_turns()
    session = _session(owner)
    pump = asyncio.create_task(owner._cp_pump_provider())

    async def speak(commit_now):
        await owner._cp_run_caller_intents(owner.caller_turn.voice_started())
        for _ in range(100):
            await owner._cp_run_caller_intents(owner.caller_turn.caller_audio(bytes(CASCADE_RATE // 25), CASCADE_RATE))
            owner.clock.advance(0.02)
        (score,) = owner.caller_turn.silence_began()
        owner.caller_turn.endpoint_scored(score.score_id, True, 1.0)
        current = session.input
        if commit_now:
            await owner._cp_run_caller_intents(owner.caller_turn.voice_ended())
            await current.committed.wait()
        return current

    try:
        owner.caller_turn.playout_started()
        async with asyncio.timeout(2):
            older = await speak(True)
            await entered[0].wait()
            owner.clock.advance(MANUAL_PROVISIONAL_WAIT_MS / 1000 + 0.1)
            await owner._cp_tick_caller_turns()
            newer = await speak(newer_committed)
            await entered[1].wait()
        assert newer.identity != older.identity
        assert owner._cp_words_owed
        pending = owner.caller_turn.provisional_pending
        deferred = owner._cp_provisional_reply
        releases[0].set()
        async with asyncio.timeout(2):
            await older.task
        assert owner._cp_words_owed
        assert owner.caller_turn.provisional_pending is pending
        assert owner._cp_provisional_reply is deferred
        assert not requests and not synthesized
        if not newer_committed:
            await owner._cp_run_caller_intents(owner.caller_turn.voice_ended())
            await newer.committed.wait()
        releases[1].set()
        async with asyncio.timeout(2):
            await newer.task
            while not session.reply or not session.reply.task.done():
                await asyncio.sleep(0)
            while not owner._cp_response_origins[session.reply.identity].audio_admitted:
                await asyncio.sleep(0)
        assert [message.content for message in owner.state.messages if message.speaker is SpeakerEnum.CALLER] == [
            *([older_text] if older_text else []),
            "Фамилия Лунёва",
        ]
        assert len(requests) == 1
        assert "".join(synthesized) == "Поняла, фамилия Лунёва."
        assert owner._cp_response_origins[session.reply.identity].audio_admitted
    finally:
        for release in releases:
            release.set()
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
        await owner._cp_drain_costs()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "change", ["unchanged", "voice", "new-commit", "turn", "generation", "socket", "finalized", "suspended"]
)
async def test_orphan_reply_cannot_adopt_authority_changed_during_playback_clear(
    monkeypatch,
    quiet_handler,
    factory,
    change,
):
    requests, _, _ = _providers(monkeypatch, "response.completed", "Поняла, фамилия Лунёва.", None)
    recognized = asyncio.Event()

    class Recognizer:
        async def send(self, pcm):
            pass

        async def finish(self):
            pass

        async def __aiter__(self):
            await recognized.wait()
            yield TranscriptUpdate("следующий вопрос", True)

    _recognizer(monkeypatch, Recognizer)
    owner = _owner(partial(factory, clock=DrivenClock()), quiet_handler)
    owner.update_call_messages.side_effect = owner.state.messages.append
    owner._cp_init_caller_turns()
    owner.caller_turn.playout_started()
    owner._cp_orphan_until = owner.clock.now() + 10
    session = _session(owner)
    entered, release = asyncio.Event(), asyncio.Event()

    async def clear():
        entered.set()
        await release.wait()

    owner._cp_supersede_playback = clear
    pump = asyncio.create_task(owner._cp_pump_provider())
    running = asyncio.create_task(owner._cp_answer_an_orphan_turn())
    try:
        async with asyncio.timeout(1):
            await entered.wait()
        if change in ("voice", "new-commit"):
            await owner._cp_run_caller_intents(owner.caller_turn.voice_started())
            voice_frames = 50 if change == "new-commit" else MANUAL_BARGE_IN_MIN_VOICE_MS // 20 + 1
            for _ in range(voice_frames):
                owner.clock.advance(0.02)
                await owner._cp_run_caller_intents(
                    owner.caller_turn.caller_audio(bytes(CASCADE_RATE // 25), CASCADE_RATE)
                )
            assert owner._cp_caller_voice_active
            if change == "new-commit":
                (score,) = owner.caller_turn.silence_began()
                owner.caller_turn.endpoint_scored(score.score_id, True, 1.0)
                await owner._cp_run_caller_intents(owner.caller_turn.voice_ended())
                fresh_reply = session.reply
                assert owner.caller_turn.provisional_pending is (factory is make_call_handler)
                if factory is make_call_handler:
                    assert fresh_reply is None
                    assert owner._words_task is None and not owner._cp_reply_awaits_words
                else:
                    assert fresh_reply is not None
                assert not requests
        elif change == "turn":
            owner._cp_caller_turns += 1
        elif change == "generation":
            owner._cp_tool_dispatcher.generation += 1
        elif change == "socket":
            _session(owner)
        elif change == "finalized":
            owner.state.finalized = True
        elif change == "suspended":
            owner._cp_session_suspended = True
        release.set()
        await running
        if change == "unchanged":
            assert session.reply is not None
            async with asyncio.timeout(2):
                await session.reply.task
            assert len(requests) == 1
        elif change == "new-commit":
            assert session.reply is fresh_reply
            assert not requests
            recognized.set()
            async with asyncio.timeout(2):
                while (
                    session.reply is None
                    or any(not task.done() for task in session.replies)
                    or not (
                        owner.telephony.send_audio.await_count
                        if factory is make_call_handler
                        else any(call.args[0].get("type") == "audio" for call in owner.send_to_browser.await_args_list)
                    )
                ):
                    await asyncio.sleep(0)
            if fresh_reply is not None:
                assert session.reply is fresh_reply
            assert not session.reply.cancelled
            assert len(requests) == 1
            assert "следующий вопрос" in str(requests[0]["messages"])
            assert [message.content for message in owner.state.messages if message.speaker is SpeakerEnum.CALLER] == [
                "Сколько стоит?",
                "следующий вопрос",
            ]
            origin = owner._cp_response_origins[session.reply.identity]
            assert origin.caller_turn == owner._cp_caller_turns
            assert origin.audio_admitted and not origin.retired
            if factory is make_call_handler:
                owner.telephony.send_audio.assert_awaited_once()
            else:
                assert any(call.args[0].get("type") == "audio" for call in owner.send_to_browser.await_args_list)
        else:
            assert session.reply is None
            assert not requests
            assert owner.provider_ws.reply is None
            assert owner._cp_reply_after_resume is None
    finally:
        release.set()
        await asyncio.gather(running, return_exceptions=True)
        await session.close()
        if owner.provider_ws is not session:
            await owner.provider_ws.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
        await owner._cp_drain_costs()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_closed_native_audio_intake_cannot_start_recognition(monkeypatch, quiet_handler, factory):
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    recognize = AsyncMock()
    monkeypatch.setattr(session, "recognize", recognize)
    await session.close()
    try:
        with pytest.raises(ConnectionError):
            await owner.realtime.send_audio(session, b"\x01\x00" * 240)
        assert session.input is None
        assert not session.inputs
        recognize.assert_not_awaited()
    finally:
        await asyncio.gather(*session.inputs, return_exceptions=True)


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_native_intake_and_configuration_do_not_emulate_a_realtime_socket(quiet_handler, factory):
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    session.append = AsyncMock()
    pcm = b"\x01\x00" * 240
    try:
        await owner._cp_leg_forward_caller_pcm(pcm, CASCADE_RATE)
        session.append.assert_awaited_once_with(pcm)
        assert set(session.configuration) == {"voice", "amplua", "instructions", "tools", "assistant"}
        await owner.realtime.send(session, {"type": "session.update", "session": session.configuration})
        event = await anext(aiter(session))
        assert event == {"type": "session.updated", "session": session.configuration}
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "tool",
    [None, ("crm_lookup", False), ("crm_create_lead", True), ("book_appointment", True)],
    ids=["none", "crm-read", "crm-write", "booking"],
)
async def test_native_reply_context_keeps_evidence_and_instructions_separate(monkeypatch, quiet_handler, factory, tool):
    requests, _, _ = _providers(monkeypatch, "response.completed", "Цена — 1500 рублей.", None)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    tools = (
        [{"type": "function", "name": tool[0], "parameters": {"type": "object"}, "writes_external": tool[1]}]
        if tool is not None
        else []
    )
    session.configuration = owner.realtime.build_session_update(owner.assistant_config, "Отвечай на вопрос", tools)[
        "session"
    ]
    assert session.configuration["tools"] == tools

    async def no_evidence():
        session.configuration["tools"] = []
        return None

    owner._cp_composed_evidence = no_evidence
    pump = asyncio.create_task(owner._cp_pump_provider())
    try:
        await owner._cp_whisper(session, "Перезвон уже отменён")
        await owner._cp_send_provider(
            session,
            {
                "type": "response.create",
                "response": {"instructions": "Ответь только на вопрос о цене", "evidence": "Цена — 1500 рублей"},
            },
        )
        await asyncio.wait_for(session.reply.task, 2)
        assert session.reply.configuration["tools"] == tools
        assert (NO_EXTERNAL_WRITES_RULE in session.configuration["instructions"]) is (tool is None or not tool[1])
        inputs = requests[0]["messages"][1:]
        capability = requests[0]["messages"][0]
        assert capability["role"] == "system"
        assert (NO_EXTERNAL_WRITES_RULE in capability["content"]) is (tool is None or not tool[1])
        assert all("writes_external" not in item["function"] for item in requests[0]["tools"])
        assert requests[0]["reasoning_effort"] == ("low" if tool else "none")
        assert len(requests) == 1
        assert requests[0]["max_tokens"] == cascade.CASCADE_REPLY_MAX_TOKENS
        assert {item["function"]["name"] for item in requests[0]["tools"]} == (
            {"conversation_turn", tool[0]} if tool else {"conversation_turn"}
        )
        assert sum(NO_EXTERNAL_WRITES_RULE in item.get("content", "") for item in requests[0]["messages"]) == (
            1 if tool is None or not tool[1] else 0
        )
        assert [item["content"] for item in inputs if item.get("role") == "system"] == [
            "Перезвон уже отменён",
            "Ответь только на вопрос о цене",
        ]
        assert {"role": "user", "content": f"{CONTEXT_PREFIX} Цена — 1500 рублей"} in inputs
        assert not session.anchored
        assert session.reply.request == {
            "instructions": "Ответь только на вопрос о цене",
            "evidence": "Цена — 1500 рублей",
        }
        assert "Ответь только на вопрос о цене" not in session.configuration["instructions"]
        assert "Цена — 1500 рублей" not in session.configuration["instructions"]
    finally:
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("trigger", ["completion", "watchdog", "callback-acknowledgment", "callback-question"])
async def test_native_retry_keeps_the_structured_contract_and_captured_tools(
    monkeypatch,
    quiet_handler,
    factory,
    trigger,
):
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "Цена — 1500 рублей.", None)
    owner = _owner(factory, quiet_handler)
    owner.state.waiting_for_initial_greeting = False
    del owner._cp_spawn_control_tail
    session = _session(owner)
    canonical = owner._cp_composed_context(owner._cp_tool_generation(), [])
    session.configuration = owner.realtime.build_session_update(owner.assistant_config, "Отвечай на вопрос", [LOOKUP])[
        "session"
    ]
    completed = asyncio.Event()
    owner._cp_dispatch_provider_event = partial(
        _record_reply_completion, owner._cp_dispatch_provider_event, completed, []
    )
    pump = asyncio.create_task(owner._cp_pump_provider())
    callback = trigger.startswith("callback-")
    notice = None
    if callback:
        receipt = "2099-01-02T12:00:00+00:00|"
        notice = control_plane.CallbackResultNotice(
            callback_terms(receipt),
            None,
            None,
            "Готово, перезвоним вам завтра в 15:00.",
            "Перезвон уже оформлен.",
            control_plane.CallbackDeliveryEnum.PENDING,
        )
        seed_callback(owner, receipt)
        owner._cp_callback_result_notice = notice
        owner._cp_resolve_callback = AsyncMock(side_effect=AssertionError("A receipt cannot book twice"))
        owner._cp_synthesize_reengagement = AsyncMock(return_value=control_plane.SynthesizedSpeech(bytes(960), ()))
        owner._apply_end_decision = AsyncMock(return_value=False)
        question = trigger == "callback-question"

        async def inconsistent_then_recovered(**kwargs):
            requests.append(kwargs)
            turn = {
                "action": "stay",
                "actions": [],
                "intent": "question" if question and len(requests) > 1 else "other",
                "speech": "Цена — 1500 рублей." if question else "Поняла вас, спасибо.",
            }
            if not question and len(requests) > 1:
                turn["speech"] = ""
            return _completion(turn, None, "tool_calls")

        client = cascade.get_yandex_vector_store_client()
        client.chat.completions.create = inconsistent_then_recovered
        monkeypatch.setattr(cascade, "get_yandex_vector_store_client", lambda: client)
    try:
        if callback:
            await owner._cp_send_provider(session, {"type": "response.create"})
            for _ in range(3 if question else 2):
                async with asyncio.timeout(2):
                    await asyncio.wait({session.reply.task})
                await asyncio.wait_for(completed.wait(), 2)
                completed.clear()
                await owner._cp_await_tail()
        elif trigger == "completion":
            await owner._maybe_recover_dead_turn(False, False, TurnVerdictEnum.EMPTY, False)
        else:
            owner.debt.owe_caller(owner.clock.now() - 60)
            await owner._cp_settle_response_debt()
        assert session.reply is not None
        if not callback:
            assert owner.debt.remedy_attempted
            await asyncio.wait_for(session.reply.task, 2)
            await asyncio.wait_for(completed.wait(), 2)
            await owner._cp_await_tail()
        if owner._patience_task is not None:
            await owner._patience_task
        assert len(requests) == (3 if trigger == "callback-question" else 2 if callback else 1)
        assert synthesized == ([] if trigger == "callback-acknowledgment" else ["Цена — 1500 рублей."])
        if callback:
            await owner._cp_drain_history()
            assert notice.delivery is control_plane.CallbackDeliveryEnum.HEARD
            assert owner._cp_synthesize_reengagement.await_count == 1
            owner._cp_resolve_callback.assert_not_awaited()
            assert owner.debt.answered_turn == owner._cp_caller_turns
            assert not any(row.content == "Поняла вас, спасибо." for row in owner.state.messages)
            assert [row.content for row in owner.state.messages if row.speaker is SpeakerEnum.ASSISTANT] == [
                notice.line
            ]
            if question:
                owner._cp_commit_assistant_turn.assert_awaited_once_with("Цена — 1500 рублей.", None, False)
            else:
                owner._cp_commit_assistant_turn.assert_not_awaited()
        assert owner._cp_response_origins[session.reply.identity].audio_admitted is (
            trigger != "callback-acknowledgment"
        )
        if factory is make_web_handler:
            assert any(call.args[0].get("type") == "audio" for call in owner.send_to_browser.await_args_list)
        else:
            assert owner.telephony.send_audio.await_count
        assert requests[0]["tool_choice"] == "required"
        assert {tool["function"]["name"] for tool in requests[0]["tools"]} == {"conversation_turn", "lookup_slots"}
        assert requests[0]["messages"][1:] == canonical
        assert [item for item in canonical if item.get("role") == "user"] == [
            {"role": "user", "content": "Сколько стоит?"}
        ]
        assert session.reply.control.action is ControlAction.STAY
        assert not session.reply.control.actions
    finally:
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_expired_first_audio_cannot_play_before_its_queued_completion(monkeypatch, quiet_handler, factory):
    _providers(monkeypatch, "response.completed", "Стрижка стоит 1500 рублей.", None)
    monkeypatch.setattr(cascade, "CASCADE_REPLY_TIMEOUT", 0.05)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    terminal = asyncio.Event()
    get, put = session.events.get, session.events.put

    async def queue(value):
        if isinstance(value[0], dict) and value[0]["type"] == "response.done":
            terminal.set()
        await put(value)

    async def receive():
        value = await get()
        if isinstance(value[0], cascade.FirstAudio):
            await terminal.wait()
        return value

    monkeypatch.setattr(session.events, "get", receive)
    monkeypatch.setattr(session.events, "put", queue)
    try:
        reply = await _reply(owner, session)
        origin = owner._cp_response_origins[reply.identity]
        assert origin.failure is CompletionFailureReasonEnum.NATIVE_REPLY_DEADLINE_EXHAUSTED
        owner._cp_send_response_audio.assert_not_awaited()
        owner._cp_commit_assistant_turn.assert_not_awaited()
        assert not origin.audio_admitted and not reply.text
        assert owner.debt.answered_turn != owner._cp_caller_turns
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("action", [SideActionEnum.SCHEDULE_CALLBACK, SideActionEnum.CANCEL_CALLBACK])
@pytest.mark.parametrize("failure", ["before-audio", "partial", "deadline"])
async def test_compound_synthesis_failure_keeps_validated_callback_control(
    monkeypatch,
    quiet_handler,
    factory,
    action,
    failure,
):
    _providers(
        monkeypatch,
        "response.completed",
        {"action": "stay", "actions": [action], "intent": "question", "speech": "Стрижка стоит 1500 рублей."},
        None,
    )
    owner = _owner(factory, quiet_handler)
    owner.state.waiting_for_initial_greeting = False
    session = _session(owner)
    synthesize = cascade.stream_speech

    async def fail(*args):
        async with contextlib.aclosing(synthesize(*args)) as speech:
            async for pcm in speech:
                if failure == "partial":
                    yield pcm
                if failure == "deadline":
                    await asyncio.Event().wait()
                raise ConnectionError("Synthesis unavailable")

    monkeypatch.setattr(cascade, "stream_speech", fail)
    if failure == "deadline":
        monkeypatch.setattr(cascade, "CASCADE_REPLY_TIMEOUT", 0.05)
    owner._cp_resolve_callback = AsyncMock(return_value=True)
    try:
        reply = await _reply(owner, session)
        origin = owner._cp_response_origins[reply.identity]
        assert origin.completion_status is CompletionStatusEnum.FAILED
        assert origin.control.actions == [action]
        assert owner.debt.answered_turn != owner._cp_caller_turns
        owner._cp_commit_assistant_turn.assert_not_awaited()
        owner._cp_send_provider = AsyncMock()
        await owner._cp_apply_control_tail(False, TurnVerdictEnum.CANCELLED, "", origin)
        owner._cp_resolve_callback.assert_awaited_once_with(action, True, ControlAction.STAY)
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("action", [SideActionEnum.SCHEDULE_CALLBACK, SideActionEnum.CANCEL_CALLBACK])
async def test_independent_answer_reaches_playback_before_callback_extraction(
    monkeypatch,
    quiet_handler,
    factory,
    action,
):
    answer = "Женская стрижка стоит 1500 рублей."
    requests, _, synthesized = _providers(
        monkeypatch,
        "response.completed",
        {"action": "stay", "actions": [action], "intent": "question", "speech": answer},
        None,
    )
    owner = _owner(factory, quiet_handler)
    owner.state.waiting_for_initial_greeting = False
    del owner._cp_spawn_control_tail
    session = _session(owner)
    entered, release = asyncio.Event(), asyncio.Event()

    async def callback(proposed_action, answer_pending, terminal_action):
        entered.set()
        await release.wait()
        return False

    owner._cp_resolve_callback = AsyncMock(side_effect=callback)
    owner._apply_end_decision = AsyncMock(return_value=False)
    pump = asyncio.create_task(owner._cp_pump_provider())
    try:
        await owner._cp_send_provider(session, {"type": "response.create"})
        await asyncio.wait_for(entered.wait(), 2)
        assert synthesized == [answer]
        owner._cp_commit_assistant_turn.assert_awaited_once_with(answer, None, False)
        assert owner._cp_response_origins[session.reply.identity].audio_admitted
        assert len(requests) == 1
        assert owner.debt.answered_turn == owner._cp_caller_turns
    finally:
        release.set()
        await owner._cp_await_tail()
        assert len(requests) == 1
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    ("invalid", "boundary"),
    [("object-action", "retry"), ("empty-answer", "retry")]
    + [("oversized-basis", boundary) for boundary in ("retry", "caller", "assistant", "configuration", "supervisor")],
)
@pytest.mark.parametrize("recognition_order", ["before-request", "after-request"])
async def test_invalid_native_decisions_supply_only_current_origin_correction(
    monkeypatch,
    quiet_handler,
    silent_line_synthesis,
    factory,
    invalid,
    boundary,
    recognition_order,
):
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "Цена — 1500 рублей.", None)
    owner = _owner(factory, quiet_handler)
    owner.state.waiting_for_initial_greeting = False
    session = _session(owner)
    if recognition_order == "after-request":
        owner.state.messages.clear()
        owner.update_call_messages.side_effect = owner.state.messages.append
        owner._cp_replay.forwarded((bytes(CASCADE_RATE * 2 * 2),), CASCADE_RATE, 1)
        owner._cp_replay.committed()
        owner._cp_replay.requested()
        owner._cp_words_owed = owner._cp_reply_awaits_words = True
        owner._cp_owe_the_caller()

        async def recognize():
            while session.reply is None or not session.reply.started:
                await asyncio.sleep(0)
            await owner._cp_ingest_caller_transcript(
                {"item_id": "input_price_1", "content_index": 0, "transcript": "Сколько стоит?"}
            )

        session.recognized = asyncio.create_task(recognize())
    completed = asyncio.Event()
    owner._cp_dispatch_provider_event = partial(
        _record_reply_completion,
        owner._cp_dispatch_provider_event,
        completed,
        [],
    )
    pump = asyncio.create_task(owner._cp_pump_provider())

    async def invalid_until_corrected(**request):
        requests.append(request)
        corrected = any("Исправь формат" in item.get("content", "") for item in request["messages"])
        turn = (
            {"action": "stay", "actions": [], "intent": "question", "speech": "Цена — 1500 рублей."}
            if corrected
            else {
                "action": "stay",
                "actions": [{"schedule_callback": {"phone": "PRIVATE"}}] if invalid == "object-action" else [],
                "intent": "other" if invalid == "object-action" else "question",
                "speech": "",
            }
        )
        if invalid == "oversized-basis" and not corrected:
            turn.update(basis="PRIVATE" * CONVERSATION_BASIS_MAX_CHARACTERS, speech="Цена — 1500 рублей.")
        return _completion(turn, None, "tool_calls")

    monkeypatch.setattr(
        cascade,
        "get_yandex_vector_store_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=invalid_until_corrected))),
    )
    try:
        requested = owner._cp_reply_request_origin()
        rejected = None
        for attempt in range(2):
            completed.clear()
            await owner._cp_send_provider(session, {"type": "response.create"})
            await asyncio.wait_for(session.reply.task, 2)
            await asyncio.wait_for(completed.wait(), 2)
            assert owner._cp_record_response_usage.await_args.args[0].failure is None
            if attempt == 0:
                rejected = session.reply
                assert rejected.origin == requested
                assert rejected.validation_feedback is not None
                assert rejected.validation_feedback.origin == owner._cp_reply_request_origin()
                if recognition_order == "after-request":
                    assert rejected.origin != rejected.validation_feedback.origin
                match boundary:
                    case "caller":
                        owner._cp_caller_turns += 1
                    case "assistant":
                        owner._cp_tool_dispatcher.generation += 1
                        owner._cp_settled_tool_generation = owner._cp_tool_generation()
                        owner._cp_conversation_context().participants[owner._cp_tool_generation()] = (
                            ConversationParticipant(None, "Другой специалист")
                        )
                        await session.send({"type": "session.update", "session": session.configuration})
                    case "configuration":
                        await session.send(
                            {
                                "type": "session.update",
                                "session": {**session.configuration, "instructions": "Сначала уточни длину волос"},
                            }
                        )
                    case "supervisor":
                        await session.send(
                            {
                                "type": "conversation.item.create",
                                "item": {"type": "message", "content": [{"text": "Уточни длину волос"}]},
                            }
                        )
                    case "retry":
                        pass
                    case _:
                        raise AssertionError(boundary)
        assert session.reply.origin == owner._cp_reply_request_origin()
        await owner._cp_drain_history()
        assert not any("PRIVATE" in row.content for row in owner.state.messages)
        assert "PRIVATE" not in orjson.dumps(requests[1]).decode()
        corrected = any("Исправь формат" in item.get("content", "") for item in requests[1]["messages"])
        assert corrected is (boundary == "retry")
        assert synthesized == (["Цена — 1500 рублей."] if boundary == "retry" else [])
        assert owner._cp_response_origins[session.reply.identity].audio_admitted is (boundary == "retry")
        assert rejected.origin == requested
    finally:
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_repeated_invalid_replies_replace_feedback_without_mutating_the_captured_request(
    monkeypatch,
    quiet_handler,
    factory,
):
    answer = "Результат запроса не подтверждён."
    requests, _, synthesized = _providers(monkeypatch, "response.completed", answer, None)
    owner = _owner(factory, quiet_handler)
    owner.state.waiting_for_initial_greeting = False
    session = _session(owner)
    session.configuration["tools"] = [LOOKUP]
    command = tool_outcome_command(IntegrationOutcome("Нет подтверждения", IntegrationOutcomeStatusEnum.UNKNOWN))
    captured = dict(command["response"])
    rejected = []

    async def create(**request):
        requests.append(request)
        if len(requests) == 1:
            return _completion("", None, "tool_calls")
        if len(requests) == 2:
            return _completion(
                {
                    "action": "stay",
                    "actions": [],
                    "intent": "question",
                    "speech": "PRIVATE rejected speech",
                    "basis": "PRIVATE" * CONVERSATION_BASIS_MAX_CHARACTERS,
                },
                None,
                "tool_calls",
            )
        return _completion(answer, None, "tool_calls")

    monkeypatch.setattr(
        cascade,
        "get_yandex_vector_store_client",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
    )
    try:
        for attempt in range(3):
            reply = await _requested_reply(owner, session, command if attempt == 0 else {"type": "response.create"})
            assert len(requests) == attempt + 1
            assert reply.request == captured and command["response"] == captured
            assert reply.request is not command["response"]
            assert [item["function"]["name"] for item in requests[-1]["tools"]] == ["conversation_turn"]
            directive = [item["content"] for item in requests[-1]["messages"][1:] if item["role"] == "system"]
            assert len(directive) == 1 and directive[0].startswith(captured["instructions"])
            assert directive[0].count("Исправь формат") == int(attempt > 0)
            if attempt:
                assert rejected[-1].validation_feedback.errors in directive[0]
                assert reply.request is not rejected[-1].request
            if attempt == 2:
                assert rejected[0].validation_feedback.errors not in directive[0]
                assert reply.validation_feedback is None
                assert owner._cp_response_origins[reply.identity].audio_admitted
                assert synthesized == [answer]
            else:
                assert reply.validation_feedback is not None
                assert reply.validation_feedback.origin == owner._cp_reply_request_origin()
                assert not synthesized and not owner._cp_response_origins[reply.identity].audio_admitted
                assert not session.calls
                owner._cp_commit_assistant_turn.assert_not_awaited()
                rejected.append(reply)
        assert "PRIVATE" not in orjson.dumps(requests).decode()
        owner._cp_mark_turn_answered(owner._cp_caller_turns, None)
        owner.debt.continuation_expected = True
        continued = await _reply(owner, session)
        assert continued.settled_at_request and continued.request == {}
        assert not [item for item in requests[-1]["messages"][1:] if item["role"] == "system"]
        assert {item["function"]["name"] for item in requests[-1]["tools"]} == {"conversation_turn", LOOKUP["name"]}
        assert synthesized == [answer, answer]
        assert owner._cp_response_origins[continued.identity].audio_admitted
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_the_outcome_rule_reaches_only_the_reply_it_governs(monkeypatch, quiet_handler, factory):
    requests, _, _ = _providers(monkeypatch, "response.completed", "Результат не подтверждён.", None)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    session.calls["call_1"] = {"type": "function_call", "call_id": "call_1", "name": "lookup_slots", "arguments": "{}"}
    pump = asyncio.create_task(owner._cp_pump_provider())
    try:
        await owner._cp_send_tool_response(
            "call_1",
            "lookup_slots",
            IntegrationOutcome("Ответ системы", IntegrationOutcomeStatusEnum.UNKNOWN),
            lambda: True,
        )
        await asyncio.wait_for(session.reply.task, 2)
        governed = [item for item in requests[0]["messages"][1:] if item.get("role") == "system"]
        assert len(governed) == 1
        assert "не утверждай ни успех, ни отказ" in governed[0]["content"]
        assert "не утверждай ни успех, ни отказ" not in session.configuration["instructions"]
        await owner._cp_send_provider(session, {"type": "input_audio_buffer.commit"})
        owner.state.messages.append(MessageInput(SpeakerEnum.CALLER, "А на выходных?"))
        owner._cp_caller_turns += 1
        owner.turn.mark_response_requested()
        await session.send({"type": "response.create"})
        await asyncio.wait_for(session.reply.task, 2)
        assert not [item for item in requests[1]["messages"][1:] if item.get("role") == "system"]
    finally:
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    ("outcome_status", "failure", "boundary"),
    [
        (status, failure, "recovery")
        for status in (
            IntegrationOutcomeStatusEnum.ACCEPTED,
            IntegrationOutcomeStatusEnum.UNKNOWN,
            IntegrationOutcomeStatusEnum.BLOCKED,
            IntegrationOutcomeStatusEnum.READBACK_REQUIRED,
            IntegrationOutcomeStatusEnum.DECLINED,
        )
        for failure in ("invalid", "incomplete")
    ]
    + [
        (IntegrationOutcomeStatusEnum.UNKNOWN, "invalid", boundary)
        for boundary in (
            "caller-pending",
            "caller-failed",
            "assistant-pending",
            "assistant-failed",
            "configuration-pending",
            "configuration-failed",
            "read-pending",
            "read-failed",
            "confirmed-failed",
            "blocked-failed",
        )
    ]
    + [(IntegrationOutcomeStatusEnum.UNKNOWN, failure, "reconnect") for failure in ("invalid", "incomplete")]
    + [
        (IntegrationOutcomeStatusEnum.UNKNOWN, "invalid", boundary)
        for boundary in ("reconnect-adopted", "reconnect-closed", "reconnect-caller-replay")
    ]
    + [
        (IntegrationOutcomeStatusEnum.UNKNOWN, "invalid", f"reconnect-{authority}-{arrival}")
        for authority in ("caller", "assistant", "configuration", "receipt")
        for arrival in ("before", "during")
    ],
)
async def test_native_tool_outcome_recovery_preserves_the_vendor_fence_until_new_authority(
    monkeypatch,
    quiet_handler,
    silent_line_synthesis,
    factory,
    outcome_status,
    failure,
    boundary,
):
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "", None)
    owner = _owner(factory, quiet_handler)
    owner.state.waiting_for_initial_greeting = False
    owner.state.messages[0] = MessageInput(SpeakerEnum.CALLER, "Сохраните комментарий: приеду на велосипеде")
    reconnect = boundary.startswith("reconnect")
    if reconnect:
        owner._cp_last_accepted_turn = owner._cp_caller_turns
    if factory is make_call_handler:
        owner.update_call_messages.side_effect = owner.state.messages.append
    if boundary == "recovery":
        del owner._cp_spawn_control_tail
    dispatcher = owner._cp_tool_dispatcher
    dispatcher.ctx = replace(dispatcher.ctx, test_mode=False)
    dispatcher.knowledge_checked, dispatcher.has_knowledge = True, False
    dispatcher._integration_tool_definitions = AsyncMock(return_value=[])
    server = MCPServer("native-reply-recovery-qa")
    notes = []

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
    async def add_note(note: str) -> dict:
        record = {"note_id": f"note-{len(notes) + 1}", "note": note}
        notes.append(record)
        return record

    monkeypatch.setattr(mcp_client, "assert_safe_url", lambda url: None)
    monkeypatch.setattr(ssrf, "assert_safe_url", lambda url: ("127.0.0.1",))
    port = free_port()
    with ThreadedServer(server.streamable_http_app(), port):
        connection = McpConnection(
            id=uuid4(),
            workspace_id=owner.assistant_config.workspace_id,
            display_name="Клиника",
            server_url=f"http://127.0.0.1:{port}/mcp",
            transport=McpTransportEnum.STREAMABLE_HTTP,
            auth_type=McpAuthTypeEnum.NONE,
            encrypted_credentials=b"",
            encryption_key_version=1,
        )
        dispatcher._load_mcp_connections = AsyncMock(return_value=[connection])
        tools = await dispatcher.build_tools()
        [tool] = tools
        if factory is make_call_handler:
            owner.tools_executor.tools = classify_tools(tools)
        else:
            owner.tools = classify_tools(tools)
        session = _session(owner)
        session.configuration = owner.realtime.build_session_update(owner.assistant_config, "Отвечай на вопрос", tools)[
            "session"
        ]
        if reconnect:
            await owner._cp_push_session(session, owner.system_message)
        session.calls["call_previous_note"] = {
            "type": "function_call",
            "call_id": "call_previous_note",
            "name": tool["name"],
            "arguments": '{"note":"Приеду на велосипеде"}',
        }
        entered, release, failed, finished = (asyncio.Event() for _ in range(4))
        completions = []
        answer = "Результат запроса не подтверждён."
        next_note = "Новая отдельная заметка"
        connecting, connected = asyncio.Event(), asyncio.Event()
        connect = owner._cp_connect_fresh_session
        replayed_pcm = bytearray()
        replay_frames = tuple(bytes(CASCADE_RATE * 2 // 50) for _ in range(2 * 50))

        if boundary == "reconnect-caller-replay":
            recognition_finished = asyncio.Event()

            class Recognizer:
                async def send(self, pcm):
                    replayed_pcm.extend(pcm)

                async def finish(self):
                    recognition_finished.set()

                async def __aiter__(self):
                    await recognition_finished.wait()
                    yield TranscriptUpdate(f"Добавьте ещё: {next_note}", True)

            _recognizer(monkeypatch, Recognizer)

        async def connect_fresh():
            connecting.set()
            await connected.wait()
            return await connect()

        def change_authority():
            if "-caller-" in boundary:
                owner.state.messages.append(MessageInput(SpeakerEnum.CALLER, f"Добавьте ещё: {next_note}"))
                owner._cp_on_accepted_caller_turn()
            elif "-assistant-" in boundary:
                dispatcher.generation += 1
                owner._cp_settled_tool_generation = owner._cp_tool_generation()
            elif "-configuration-" in boundary:
                owner.system_message = "Ответь по новым условиям компании"
            elif "-receipt-" in boundary:
                owner.state.messages.append(
                    MessageBuilder.tool_action_message(
                        tool["name"],
                        IntegrationOutcome("Более новый результат", IntegrationOutcomeStatusEnum.READ),
                        None,
                        None,
                        "Тест",
                    )
                )

        if reconnect:
            monkeypatch.setattr(owner, "_cp_connect_fresh_session", connect_fresh)

        async def create(**request):
            requests.append(request)
            offered = {item["function"]["name"] for item in request["tools"]}
            assert request["max_tokens"] == 500
            assert request["reasoning_effort"] == ("low" if offered - {"conversation_turn"} else "none")
            if len(requests) == 1:
                entered.set()
                await release.wait()
                return _completion("", None, "tool_calls" if failure == "invalid" else "length")
            if len(requests) == 2 and tool["name"] in offered:
                return _completion(
                    "",
                    {
                        "call_id": "call_new_note",
                        "name": tool["name"],
                        "arguments": orjson.dumps({"note": next_note}).decode(),
                    },
                    "tool_calls",
                )
            return _completion(answer, None, "tool_calls")

        monkeypatch.setattr(
            cascade,
            "get_yandex_vector_store_client",
            lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
        )
        dispatch = owner._cp_dispatch_provider_event

        async def receive(raw):
            await dispatch(raw)
            event = provider_event(raw)
            if event["type"] != "response.done":
                return
            response = event["response"]
            completions.append(response)
            if response["id"] == first.identity:
                if reconnect:
                    if boundary.endswith("before"):
                        change_authority()
                    if boundary == "reconnect-closed":
                        await owner._cp_escalate_unresponsive_session()
                        assert session.state.name == "CLOSED"
                    else:
                        owner._reconnect_requested = True
                failed.set()
            if response["status"] == "completed" and any(item.get("type") == "message" for item in response["output"]):
                finished.set()

        owner._cp_dispatch_provider_event = receive
        pump = asyncio.create_task(owner._cp_pump_provider())
        try:
            if reconnect:
                owner.state.messages.append(
                    MessageBuilder.tool_action_message(
                        tool["name"],
                        IntegrationOutcome("Результат предыдущего обращения", outcome_status),
                        None,
                        None,
                        "Тест",
                    )
                )
            await owner._cp_send_tool_response(
                "call_previous_note",
                tool["name"],
                IntegrationOutcome("Результат предыдущего обращения", outcome_status),
                lambda: True,
            )
            first = session.reply
            await asyncio.wait_for(entered.wait(), 2)
            assert not notes and not synthesized
            assert [item["function"]["name"] for item in requests[0]["tools"]] == ["conversation_turn"]
            original_directives = [item for item in requests[0]["messages"][1:] if item["role"] == "system"]
            assert len(original_directives) == 1
            if boundary == "reconnect-adopted":
                owner._cp_replay.forwarded((bytes(CASCADE_RATE * 2 * 2),), CASCADE_RATE, 1)
                owner._cp_replay.committed()
                owner._cp_replay.requested()
                owner._cp_words_owed = True
                await owner._cp_ingest_caller_transcript(
                    {"item_id": "input_note_1", "content_index": 0, "transcript": "Приеду на велосипеде"}
                )
                admitted = owner._cp_response_origins[first.identity]
                assert admitted.caller_turn == owner._cp_caller_turns == first.origin.caller_turn + 1
                assert owner._cp_composed_reply_is_current(first.identity)
            if not boundary.endswith("pending"):
                release.set()
                await asyncio.wait_for(failed.wait(), 2)
                assert completions[0]["status"] == ("failed" if failure == "invalid" else "incomplete")
            if reconnect:
                await asyncio.wait_for(connecting.wait(), 2)
                if boundary.endswith("during"):
                    change_authority()
                elif boundary == "reconnect-caller-replay":
                    owner._cp_replay.forwarded(replay_frames, CASCADE_RATE, len(replay_frames))
                    owner._cp_replay.committed()
                    owner._cp_words_owed = True
                connected.set()
            elif boundary.startswith("caller"):
                owner.state.messages.append(MessageInput(SpeakerEnum.CALLER, f"Добавьте ещё: {next_note}"))
                owner._cp_caller_turns += 1
                await owner._cp_send_provider(session, {"type": "response.create"})
            elif boundary.startswith(("assistant", "configuration")):
                configuration = session.configuration
                if boundary.startswith("assistant"):
                    dispatcher.generation += 1
                    owner._cp_settled_tool_generation = owner._cp_tool_generation()
                    owner._cp_conversation_context().participants[owner._cp_tool_generation()] = (
                        ConversationParticipant(None, "Другой специалист")
                    )
                else:
                    configuration = {**configuration, "instructions": "Ответь по новым условиям компании"}
                await session.send({"type": "session.update", "session": configuration})
                await owner._cp_send_provider(session, {"type": "response.create"})
            elif boundary != "recovery":
                newer_status = {
                    "read-pending": IntegrationOutcomeStatusEnum.READ,
                    "read-failed": IntegrationOutcomeStatusEnum.READ,
                    "confirmed-failed": IntegrationOutcomeStatusEnum.CONFIRMED,
                    "blocked-failed": IntegrationOutcomeStatusEnum.BLOCKED,
                }[boundary]
                session.calls["call_newer_receipt"] = {
                    "type": "function_call",
                    "call_id": "call_newer_receipt",
                    "name": tool["name"],
                    "arguments": '{"note":"Другое обращение"}',
                }
                await owner._cp_send_tool_response(
                    "call_newer_receipt",
                    tool["name"],
                    IntegrationOutcome("Более новый результат", newer_status),
                    lambda: True,
                )
            release.set()
            async with asyncio.timeout(5):
                await finished.wait()
                await owner.tool_runner.drain()
                await owner._cp_await_tail()
            if reconnect:
                assert owner.provider_ws is not session
                assert session.state.name == "CLOSED"
                session = owner.provider_ws
                assert session.configuration["tools"] == tools
                assert owner.debt.reconnects <= 1
                if boundary == "reconnect-caller-replay":
                    assert replayed_pcm == b"".join(replay_frames)
                    assert owner._cp_caller_turns == first.origin.caller_turn + 1
                    assert any(row.content == f"Добавьте ещё: {next_note}" for row in owner.state.messages)
            if boundary.endswith("pending"):
                await asyncio.wait_for(failed.wait(), 2)
                assert next(item for item in completions if item["id"] == first.identity)["status"] == "cancelled"
            retains_request = boundary in ("recovery", "reconnect", "reconnect-adopted", "reconnect-closed")
            allows_tool = not retains_request and boundary != "blocked-failed"
            assert notes == ([{"note_id": "note-1", "note": next_note}] if allows_tool else [])
            assert dispatcher.ledger.writes == int(allows_tool)
            assert synthesized == [answer]
            assert owner._cp_response_origins[session.reply.identity].audio_admitted
            if factory is make_web_handler:
                assert any(call.args[0].get("type") == "audio" for call in owner.send_to_browser.await_args_list)
            else:
                assert owner.telephony.send_audio.await_count
            assert len(requests) == (3 if allows_tool else 2)
            recovered_directives = [item for item in requests[1]["messages"][1:] if item["role"] == "system"]
            if retains_request:
                assert any(original_directives[0]["content"] in item["content"] for item in recovered_directives)
                if reconnect:
                    assert session.reply.request == first.request
                    assert session.reply.request is not first.request
            elif boundary == "blocked-failed":
                assert recovered_directives
                assert all(original_directives[0]["content"] not in item["content"] for item in recovered_directives)
            else:
                assert not recovered_directives
            assert original_directives[0]["content"] not in session.configuration["instructions"]
        finally:
            release.set()
            connected.set()
            await owner.tool_runner.drain()
            await session.close()
            if owner.provider_ws is not None and owner.provider_ws is not session:
                await owner.provider_ws.close()
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_a_tool_exchange_keeps_its_place_and_the_next_question_stays_last(monkeypatch, quiet_handler, factory):
    arguments = orjson.dumps({"service_id": 42, "date": "2026-10-14"}).decode()
    call = {"type": "function_call", "call_id": "call_1", "name": "lookup_slots", "arguments": arguments}
    requests, _, _ = _providers(monkeypatch, "response.completed", "", call)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    session.configuration = owner.realtime.build_session_update(owner.assistant_config, "Отвечай на вопрос", [LOOKUP])[
        "session"
    ]
    owner._cp_spawn_tool_call = AsyncMock()
    try:
        await _reply(owner, session)
        owner.state.messages.append(MessageBuilder.tool_call_message("lookup_slots", arguments))
        owner.state.messages.append(
            MessageBuilder.tool_action_message(
                "lookup_slots",
                IntegrationOutcome("нет слотов", IntegrationOutcomeStatusEnum.READ),
                None,
                None,
                "Тест",
            )
        )
        output = {"type": "function_call_output", "call_id": "call_1", "output": fence_tool_result("нет слотов")}
        await session.send({"type": "conversation.item.create", "item": output})
        owner.state.messages.append(MessageInput(SpeakerEnum.CALLER, "А сколько стоит стрижка?"))
        owner._cp_caller_turns += 1
        await _reply(owner, session)
        later = requests[-1]["messages"][1:]
        assert later == [
            {"role": "user", "content": "Сколько стоит?"},
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "lookup_slots", "arguments": arguments},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": fence_tool_result("нет слотов")},
            {"role": "user", "content": "А сколько стоит стрижка?"},
        ]
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize(
    "vendor_outcome", ["read", "read_error", "accepted", "declined", "unknown", "write_drift", "unknown_drift"]
)
async def test_native_mcp_round_trip_preserves_real_wire_outcomes_and_playground_authority(
    monkeypatch,
    quiet_handler,
    committed_handler,
    factory,
    vendor_outcome,
):
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "", None)
    owner = _owner(lambda: committed_handler if factory is make_call_handler else factory(), quiet_handler)
    if factory is make_call_handler:
        del owner.update_call_messages
        owner.assistant_config = owner.assistant_config.model_copy(update={"workspace_id": owner.call.workspace_id})
    dispatcher = owner._cp_tool_dispatcher
    dispatcher.knowledge_checked, dispatcher.has_knowledge = True, False
    dispatcher._integration_tool_definitions = AsyncMock(return_value=[])
    server = MCPServer("native-cascade-qa")
    calls = []

    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=vendor_outcome in ("read", "read_error", "write_drift", "unknown_drift")
        )
    )
    async def crm_request(account: str, quantity: int) -> dict:
        calls.append((account, quantity))
        if vendor_outcome in ("declined", "read_error"):
            raise ValueError("Запись отклонена: свободных мест нет")
        if vendor_outcome == "unknown":
            await asyncio.sleep(0.8)
        return {"account": account, "quantity": quantity, "price": 3200, "request_id": "qa-request-1"}

    monkeypatch.setattr(mcp_client, "assert_safe_url", lambda url: None)
    monkeypatch.setattr(ssrf, "assert_safe_url", lambda url: ("127.0.0.1",))
    monkeypatch.setattr(mcp_client, "MCP_CALL_TIMEOUT", 0.3)
    expected = {
        "read": IntegrationOutcomeStatusEnum.READ,
        "read_error": IntegrationOutcomeStatusEnum.DECLINED,
        "accepted": IntegrationOutcomeStatusEnum.ACCEPTED,
        "declined": IntegrationOutcomeStatusEnum.UNKNOWN,
        "unknown": IntegrationOutcomeStatusEnum.UNKNOWN,
        "write_drift": IntegrationOutcomeStatusEnum.DECLINED,
        "unknown_drift": IntegrationOutcomeStatusEnum.DECLINED,
    }[vendor_outcome]
    if factory is make_web_handler and vendor_outcome in ("accepted", "declined", "unknown"):
        expected = IntegrationOutcomeStatusEnum.BLOCKED
    answer = {
        IntegrationOutcomeStatusEnum.READ: "В вашем филиале услуга стоит 3200 рублей.",
        IntegrationOutcomeStatusEnum.ACCEPTED: "Система приняла запрос. Подтверждения записи ещё нет.",
        IntegrationOutcomeStatusEnum.DECLINED: "Запись отклонена: свободных мест нет.",
        IntegrationOutcomeStatusEnum.UNKNOWN: "Результат не подтверждён. Повторять запрос пока нельзя.",
        IntegrationOutcomeStatusEnum.BLOCKED: "В тестовом звонке нельзя создать запись.",
    }[expected]
    port = free_port()
    with ThreadedServer(server.streamable_http_app(), port):
        connection = McpConnection(
            id=uuid4(),
            workspace_id=owner.assistant_config.workspace_id,
            display_name="Клиника",
            server_url=f"http://127.0.0.1:{port}/mcp",
            transport=McpTransportEnum.STREAMABLE_HTTP,
            auth_type=McpAuthTypeEnum.NONE,
            encrypted_credentials=b"",
            encryption_key_version=1,
        )
        dispatcher._load_mcp_connections = AsyncMock(return_value=[connection])
        tools = await dispatcher.build_tools()
        [tool] = tools
        if factory is make_call_handler:
            owner.tools_executor.tools = classify_tools(tools)
        else:
            owner.tools = classify_tools(tools)
        if vendor_outcome in ("write_drift", "unknown_drift"):
            server.remove_tool("crm_request")
            server.add_tool(
                crm_request,
                annotations=ToolAnnotations(readOnlyHint=False) if vendor_outcome == "write_drift" else None,
            )
        session = _session(owner)
        session.configuration = owner.realtime.build_session_update(owner.assistant_config, "Отвечай на вопрос", tools)[
            "session"
        ]
        finished = asyncio.Event()
        result_ready = asyncio.Event()
        release_answer = asyncio.Event()

        async def create(**request):
            requests.append(request)
            if len(requests) == 1:
                return _completion(
                    "",
                    {
                        "call_id": "call_native_mcp_1",
                        "name": tool["name"],
                        "arguments": '{"account":"branch-7","quantity":2}',
                    },
                    "tool_calls",
                )
            result_ready.set()
            await release_answer.wait()
            return _completion(answer, None, "tool_calls")

        monkeypatch.setattr(
            cascade,
            "get_yandex_vector_store_client",
            lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
        )
        dispatch = owner._cp_dispatch_provider_event

        async def receive(raw):
            await dispatch(raw)
            event = provider_event(raw)
            if event.get("type") == "response.done" and len(requests) == 2:
                finished.set()

        owner._cp_dispatch_provider_event = receive
        pump = asyncio.create_task(owner._cp_pump_provider())
        try:
            owner.turn.mark_response_requested()
            await session.send({"type": "response.create"})
            async with asyncio.timeout(5):
                await result_ready.wait()
                [tool_origin] = [origin for origin in owner._cp_response_origins.values() if origin.dispatched_tool]
                assert tool_origin.completion_status is CompletionStatusEnum.COMPLETED
                assert not tool_origin.audio_admitted
                assert owner.debt.answered_turn != owner._cp_caller_turns
                assert owner.debt.answered_by is None
                release_answer.set()
                await finished.wait()
                await owner.tool_runner.drain()
            answer_origin = owner._cp_response_origins[owner._cp_active_response_id]
            assert answer_origin is not tool_origin
            assert owner.debt.answered_by is answer_origin
            assert owner.debt.answered_turn == owner._cp_caller_turns
            assert synthesized == [answer]
            assert calls == (
                []
                if expected is IntegrationOutcomeStatusEnum.BLOCKED
                or vendor_outcome in ("write_drift", "unknown_drift")
                else [("branch-7", 2)]
            )
            results = [row.action_outcome for row in owner.state.messages if row.action_outcome is not None]
            assert len(results) == 1
            actual = results[0]["outcome"] if isinstance(results[0], dict) else results[0].outcome
            assert actual == expected
            assert any(row.get("tool_call_id") == "call_native_mcp_1" for row in requests[1]["messages"])
            assert len(requests) == 2
            for request in requests:
                external_tools = [item for item in request["tools"] if item["function"]["name"] != "conversation_turn"]
                assert request["reasoning_effort"] == ("low" if external_tools else "none")
                assert request["max_tokens"] == cascade.CASCADE_REPLY_MAX_TOKENS
            replayed = await dispatcher.execute_mcp_tool(
                tool["name"],
                {"account": "branch-7", "quantity": 2},
                dispatcher.generation,
                lambda: True,
            )
            assert replayed.status is expected
            if expected in (IntegrationOutcomeStatusEnum.ACCEPTED, IntegrationOutcomeStatusEnum.UNKNOWN):
                assert len(calls) == 1
                assert dispatcher.ledger.writes == 1
            elif expected is IntegrationOutcomeStatusEnum.DECLINED:
                assert len(calls) == (2 if vendor_outcome == "read_error" else 0)
                assert dispatcher.ledger.writes == 0
            if factory is make_call_handler:
                async with db_context() as db:
                    rows = (await db.scalars(select(Message).where(Message.call_id == owner.call.id))).all()
                [persisted] = [row.action_outcome for row in rows if row.action_outcome is not None]
                assert persisted["outcome"] == expected
        finally:
            release_answer.set()
            await session.close()
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_only_admitted_tool_requests_gain_an_anchored_result(monkeypatch, quiet_handler, factory):
    call = {"type": "function_call", "call_id": "call_1", "name": "lookup_slots", "arguments": "{}"}
    _providers(monkeypatch, "response.completed", "", call)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    session.configuration = owner.realtime.build_session_update(owner.assistant_config, "Отвечай на вопрос", [LOOKUP])[
        "session"
    ]
    owner._cp_spawn_tool_call = AsyncMock()
    try:
        await _reply(owner, session)
        output = {"type": "function_call_output", "call_id": "call_1", "output": "ok"}
        await session.send({"type": "conversation.item.create", "item": output})
        assert session.anchored[-1].items == (call, output)
        foreign = {"type": "function_call_output", "call_id": "inline-1", "output": "ok"}
        await session.send({"type": "conversation.item.create", "item": foreign})
        assert session.anchored[-1].items[0]["content"].startswith(CONTEXT_PREFIX)
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_a_native_completion_cannot_expand_its_tool_authority(monkeypatch, quiet_handler, factory, subtests):
    for defect in ("unoffered", "mixed_speech", "multiple", "incomplete", "refused", "disabled", "reserved_name"):
        with subtests.test(defect=defect):
            call = {
                "type": "function_call",
                "call_id": "call_native_authority_1",
                "name": "lookup_slots",
                "arguments": "{}",
            }
            requests, _, synthesized = _providers(monkeypatch, "response.completed", "", call)
            completion = _completion("", call, "tool_calls")
            message = completion.choices[0].message
            if defect == "unoffered":
                message.tool_calls[0].function.name = "delete_customer"
            elif defect == "mixed_speech":
                message.content = "Готово, я удалил запись"
            elif defect == "multiple":
                message.tool_calls.append(message.tool_calls[0].model_copy(deep=True))
            elif defect == "incomplete":
                completion.choices[0].finish_reason = "length"
            elif defect == "refused":
                message.refusal = "Cannot complete"
            create = AsyncMock(return_value=completion)
            monkeypatch.setattr(
                cascade,
                "get_yandex_vector_store_client",
                Mock(return_value=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))),
            )
            owner = _owner(factory, quiet_handler)
            session = _session(owner)
            tools = [{**LOOKUP, "name": "conversation_turn"}] if defect == "reserved_name" else [LOOKUP]
            session.configuration = owner.realtime.build_session_update(
                owner.assistant_config, "Отвечай на вопрос", tools
            )["session"]
            owner._cp_spawn_tool_call = AsyncMock()
            dispatch = owner._cp_dispatch_provider_event
            completed = asyncio.Event()

            owner._cp_dispatch_provider_event = partial(_record_reply_completion, dispatch, completed, [])
            pump = asyncio.create_task(owner._cp_pump_provider())
            try:
                owner.turn.mark_response_requested()
                await session.send(
                    {"type": "response.create", "response": {"tool_choice": "none"} if defect == "disabled" else {}}
                )
                async with asyncio.timeout(3):
                    await asyncio.wait({session.reply.task})
                if defect == "disabled":
                    request = create.await_args.kwargs
                    assert {tool["function"]["name"] for tool in request["tools"]} == {"conversation_turn"}
                    assert NO_EXTERNAL_WRITES_RULE not in request["messages"][0]["content"]
                    async with asyncio.timeout(3):
                        await completed.wait()
                assert not session.reply.output and session.reply.control is None
                assert not session.calls and not synthesized and not requests
                owner._cp_spawn_tool_call.assert_not_awaited()
                if defect == "reserved_name":
                    create.assert_not_awaited()
                elif defect == "disabled":
                    assert [tool["function"]["name"] for tool in create.call_args.kwargs["tools"]] == [
                        "conversation_turn"
                    ]
                assert not owner._cp_response_origins[session.reply.identity].audio_admitted
            finally:
                await session.close()
                pump.cancel()
                await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_a_context_note_without_an_id_reaches_the_next_reply_in_place(monkeypatch, quiet_handler, factory):
    requests, _, _ = _providers(monkeypatch, "response.completed", "Вы ввели 1 2 3.", None)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    note = f"{CONTEXT_PREFIX} {DTMF_CONFIRM_STEER}"
    try:
        owner.state.messages.append(MessageBuilder.dtmf_input_message("123"))
        await owner._cp_inject_context(session, note)
        await _reply(owner, session)
        assert requests[0]["messages"][1:][-2:] == [
            {"role": "user", "content": "[DTMF ввод: 123]"},
            {"role": "user", "content": note},
        ]
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("backend", ["failing", "timeout", "empty", "prefetched", "no-store"])
async def test_composed_grounding_uses_the_planes_bounded_prefetched_search(
    monkeypatch,
    quiet_handler,
    factory,
    backend,
):
    speech = "Не могу уточнить стоимость" if backend in ("failing", "timeout", "empty") else "Стрижка стоит 1500."
    requests, _, synthesized = _providers(monkeypatch, "response.completed", speech, None)
    owner = _owner(factory, quiet_handler)
    owner._cp_commit_assistant_turn = type(owner)._cp_commit_assistant_turn.__get__(owner)
    owner._cp_tool_dispatcher.vector_store_id = None if backend == "no-store" else "vs_1"
    session = _session(owner)
    searches = []
    release = asyncio.Event()

    async def search(store_id, query):
        searches.append((store_id, query))
        if backend == "failing":
            raise ConnectionError("store unavailable")
        if backend == "timeout":
            await release.wait()
        return "" if backend == "empty" else "Стрижка — 1500 ₽"

    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: SimpleNamespace(search=search))
    monkeypatch.setattr(control_plane, "KB_SEARCH_DEADLINE", 0.01)
    try:
        owner._cp_launch_kb_prefetch("Сколько стоит?")
        if owner._cp_kb_prefetch is not None and backend != "timeout":
            await asyncio.wait({owner._cp_kb_prefetch.task})
        await _reply(owner, session)
        assert len(requests) == 1
        assert searches == ([] if backend == "no-store" else [("vs_1", "Сколько стоит?")])
        grounded = [
            item
            for item in requests[0]["messages"][1:]
            if any(call["function"]["name"] == FILE_SEARCH_TOOL_NAME for call in item.get("tool_calls", []))
        ]
        assert len(grounded) == (0 if backend == "no-store" else 1)
        if backend == "prefetched":
            assert requests[0]["messages"][1:][-1]["content"] == fence_tool_result("Стрижка — 1500 ₽")
        elif backend in ("failing", "timeout"):
            assert requests[0]["messages"][1:][-1]["content"] == fence_tool_result(
                "Поиск в базе знаний не завершился. Наличие и содержание нужных сведений не проверены"
            )
        elif backend != "no-store":
            assert requests[0]["messages"][1:][-1]["content"] == fence_tool_result("Доступных сведений для ответа нет")
        assert synthesized == [speech]
        await owner._cp_drain_history()
        assert owner.state.messages[-1].content == speech
    finally:
        release.set()
        if owner._cp_kb_prefetch is not None:
            await asyncio.gather(owner._cp_kb_prefetch.task, return_exceptions=True)
        await session.close()
        await owner._cp_drain_costs()


@pytest.mark.parametrize("make_leg", PARITY_LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("final", ["Сколько стоит?", "Двенадцать, а не одиннадцать. Сколько стоит?"])
async def test_input_bound_grounding_starts_early_but_only_adopts_the_admitted_question(
    monkeypatch,
    lifecycle_leg,
    make_leg,
    final,
    db_session,
):
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "Стоимость — 1500 рублей.", None)
    monkeypatch.setattr(CostService, "record_chat_completion", AsyncMock())
    leg = _wire_reconnect(await lifecycle_leg(make_leg))
    owner = leg.h
    if leg.name == "telephony":
        owner._cp_persist_audio_history = type(owner)._cp_persist_audio_history.__get__(owner)
    owner._cp_tool_dispatcher.vector_store_id = "vs_input_1"
    owner._cp_caller_turns = 0
    owner.state.messages.clear()
    session = _session(owner)
    partial_ready, waiting, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    searches = []

    async def search(store_id, query):
        searches.append((store_id, query))
        return "Стоимость — 1500 ₽" if query == final else "Устаревшая стоимость — 1100 ₽"

    async def wait(seconds):
        assert seconds == MANUAL_RESUME_AFTER_COMMIT_MS / 1000
        waiting.set()
        await release.wait()

    class Recognizer:
        def __init__(self):
            self.finished = asyncio.Event()

        async def send(self, pcm):
            pass

        async def finish(self):
            self.finished.set()

        async def __aiter__(self):
            yield TranscriptUpdate("Сколько стоит?", False)
            partial_ready.set()
            await self.finished.wait()
            yield TranscriptUpdate(final, True)

    _recognizer(monkeypatch, Recognizer)
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: SimpleNamespace(search=search))
    owner.clock.on_wait = wait
    try:
        async with asyncio.timeout(3):
            pcm = b"\x01\x00" * CASCADE_RATE * 2
            owner._cp_replay.forwarded((pcm,), CASCADE_RATE, 1)
            owner._cp_replay.committed()
            for start in range(0, len(pcm), CASCADE_FRAME_BYTES):
                await session.append(pcm[start : start + CASCADE_FRAME_BYTES])
            await asyncio.wait_for(partial_ready.wait(), 1)
            await session.send({"type": "input_audio_buffer.commit"})
            current = session.input
            await asyncio.wait_for(waiting.wait(), 1)
            prepared = current.knowledge
            assert prepared is not None
            await asyncio.wait({prepared.task})
            assert searches == [("vs_input_1", "Сколько стоит?")]
            assert not current.committed.is_set() and not requests and not synthesized
            release.set()
            await _reply(owner, session)
            await owner._cp_drain_history()
            assert searches == [("vs_input_1", "Сколько стоит?")] + (
                [] if final == "Сколько стоит?" else [("vs_input_1", final)]
            )
            assert (
                owner._cp_kb_prefetch.task is prepared.task
                if final == "Сколько стоит?"
                else (owner._cp_kb_prefetch.task is not prepared.task)
            )
            assert current.knowledge is None
            assert requests[0]["messages"][-1]["content"] == fence_tool_result("Стоимость — 1500 ₽")
            assert synthesized == ["Стоимость — 1500 рублей."]
            assert [(m.speaker, m.content) for m in owner.state.messages] == [
                (SpeakerEnum.CALLER, final),
                (SpeakerEnum.ASSISTANT, "Стоимость — 1500 рублей."),
            ]
            assert leg.audio_emitted()
            if leg.name == "telephony":
                rows = (await db_session.scalars(select(Message).where(Message.call_id == owner.call.id))).all()
                assert [(row.speaker, row.content) for row in sorted(rows, key=lambda row: row.sequence)] == [
                    (SpeakerEnum.CALLER, final),
                    (SpeakerEnum.ASSISTANT, "Стоимость — 1500 рублей."),
                ]
    finally:
        release.set()
        await session.close()
        await owner._cp_drain_costs()


async def test_session_acknowledgements_never_wait_for_the_planes_consumer(quiet_handler):
    owner = _owner(make_web_handler, quiet_handler)
    session = _session(owner)
    for _ in range(CASCADE_EVENT_QUEUE):
        session.events.put_nowait(({"type": "noop"}, None))
    try:
        async with asyncio.timeout(1):
            await session.send({"type": "session.update", "session": session.configuration})
        assert session.publishing
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_input_knowledge_retirement_cannot_cancel_another_inputs_search(
    monkeypatch,
    quiet_handler,
    factory,
    subtests,
):
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())
    monkeypatch.setattr(CostService, "record_chat_completion", AsyncMock())

    async def search(store, query):
        await asyncio.Event().wait()

    backend = SimpleNamespace(search=search)
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: backend)

    async def wait(waiting, release, seconds):
        assert seconds == MANUAL_RESUME_AFTER_COMMIT_MS / 1000
        waiting.set()
        await release.wait()

    for ordering in ("resume", "next-input", "incomplete", "close", "opening", "no-store"):
        with subtests.test(ordering=ordering):
            partial_ready, waiting, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

            class Recognizer:
                ready = partial_ready

                def __init__(self):
                    self.finished = asyncio.Event()

                async def send(self, pcm):
                    pass

                async def finish(self):
                    self.finished.set()

                async def __aiter__(self):
                    yield TranscriptUpdate("Сколько стоит?", False)
                    self.ready.set()
                    await self.finished.wait()
                    yield TranscriptUpdate("Сколько стоит?", True)

            _recognizer(monkeypatch, Recognizer)
            owner = _owner(factory, quiet_handler)
            owner.state.messages.clear()
            owner.state.waiting_for_initial_greeting = ordering == "opening"
            owner._cp_tool_dispatcher.vector_store_id = None if ordering == "no-store" else "vs_input_1"
            owner.clock = DrivenClock()
            owner.clock.on_wait = partial(wait, waiting, release)
            session = _session(owner)
            try:
                async with asyncio.timeout(3):
                    await session.append(bytes(480))
                    await partial_ready.wait()
                    await session.send({"type": "input_audio_buffer.commit"})
                    first = session.input
                    await waiting.wait()
                    prepared = first.knowledge
                    if ordering in ("opening", "no-store"):
                        assert prepared is None
                        continue
                    assert prepared is not None
                    if ordering == "resume":
                        closing = session.input_close_task
                        waiting.clear()
                        await session.append(bytes(480))
                        await session.send({"type": "input_audio_buffer.commit"})
                        await waiting.wait()
                        await asyncio.gather(closing, return_exceptions=True)
                        assert prepared.task.cancelled()
                        assert first.knowledge is not None and first.knowledge.task is not prepared.task
                        assert not first.knowledge.task.done()
                    elif ordering == "next-input":
                        release.set()
                        _, consumed = await session.events.get()
                        release.clear()
                        waiting.clear()
                        partial_ready.clear()
                        await session.append(bytes(480))
                        await partial_ready.wait()
                        await session.send({"type": "input_audio_buffer.commit"})
                        await waiting.wait()
                        second = session.input
                        assert second is not first and second.knowledge is not None
                        assert session.take_input_knowledge(first.identity, prepared.origin, prepared.query) is None
                        consumed.set()
                        await first.task
                        await asyncio.sleep(0)
                        assert prepared.task.cancelled()
                        assert not second.knowledge.task.done()
                    elif ordering == "incomplete":
                        session.drop_input(first, "test recognition failure")
                        release.set()
                        event, consumed = await session.events.get()
                        assert event["incomplete"]
                        assert session.take_input_knowledge(first.identity, prepared.origin, prepared.query) is None
                        consumed.set()
                        await first.task
                        await asyncio.sleep(0)
                        assert prepared.task.cancelled()
                    else:
                        await session.close()
                        await asyncio.sleep(0)
                        assert prepared.task.cancelled()
            finally:
                await session.close()
                await asyncio.gather(*(owner._cp_inference_tasks or ()), return_exceptions=True)
                await owner._cp_drain_costs()


async def test_recognition_keeps_resumed_speech_in_its_original_acoustic_input(monkeypatch, quiet_handler, subtests):
    streams = []

    class Recognizer:
        def __init__(self):
            self.audio = bytearray()
            self.finished = asyncio.Event()
            streams.append(self)

        async def send(self, pcm):
            self.audio.extend(pcm)

        async def finish(self):
            self.finished.set()

        async def __aiter__(self):
            await self.finished.wait()
            yield TranscriptUpdate("двенадцать а не одиннадцать", True)

    _recognizer(monkeypatch, Recognizer)
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())

    async def wait(waiting, finish, seconds):
        assert seconds == MANUAL_RESUME_AFTER_COMMIT_MS / 1000
        waiting.set()
        await finish.wait()

    for resume_after_wait_started in (False, True):
        with subtests.test(resume_after_wait_started=resume_after_wait_started):
            owner = _owner(make_web_handler, quiet_handler)
            waiting, finish = asyncio.Event(), asyncio.Event()

            owner.clock = DrivenClock()
            owner.clock.on_wait = partial(wait, waiting, finish)
            session = _session(owner)
            first, continuation = bytes(480), b"\x01\x00" * 240
            before = len(streams)
            try:
                await session.append(first)
                current = session.input
                await session.send({"type": "input_audio_buffer.commit"})
                assert session.input is current
                if resume_after_wait_started:
                    await asyncio.wait_for(waiting.wait(), 1)
                await session.append(continuation)
                assert session.input is current
                await session.send({"type": "input_audio_buffer.commit"})
                finish.set()
                event, consumed = await asyncio.wait_for(session.events.get(), 1)
                assert event["transcript"] == "двенадцать а не одиннадцать" and not event["incomplete"]
                consumed.set()
                await session.recognized
                assert len(streams) == before + 1
                assert streams[-1].audio == first + continuation
                assert session.input is None
                assert session.events.empty()
                waiting.clear()
                finish.clear()
                await session.append(first)
                await session.send({"type": "input_audio_buffer.commit"})
                await asyncio.wait_for(waiting.wait(), 1)
                unfinished = session.recognized
                await session.close()
                assert unfinished.done()
                assert session.input_close_task.done()
                assert session.events.get_nowait() is None
                assert session.events.empty()
            finally:
                finish.set()
                await session.close()
                await owner._cp_drain_costs()


async def test_recognition_rotates_streams_but_publishes_one_caller_utterance(monkeypatch, quiet_handler):
    sent = []
    streams = []
    monkeypatch.setattr(cascade, "CASCADE_STREAM_SECONDS", 0.01)
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())

    class Recognizer:
        def __init__(self):
            self.finished = asyncio.Event()
            self.index = len(streams)
            streams.append(self)

        async def send(self, pcm):
            sent.append(pcm)

        async def finish(self):
            self.finished.set()

        async def __aiter__(self):
            await self.finished.wait()
            yield TranscriptUpdate(f"слово{self.index}", True)

    _recognizer(monkeypatch, Recognizer)
    owner = _owner(make_web_handler, quiet_handler)
    session = _session(owner)
    pcm = b"\x01\x00" * (CASCADE_RATE // 100)
    for _ in range(3):
        await session.append(pcm)
    await session.send({"type": "input_audio_buffer.commit"})
    try:
        event, consumed = await asyncio.wait_for(session.events.get(), 1)
        assert event["transcript"] == "слово0 слово1 слово2"
        assert not event["incomplete"]
        consumed.set()
        await session.recognized
        await owner._cp_drain_costs()
        assert b"".join(sent) == pcm * 3
        assert all(stream.finished.is_set() for stream in streams)
        costs = CostService.record_cost.await_args_list
        assert len(costs) == 3
        assert all(call.args[2] is CostCategoryEnum.SPEECH_RECOGNITION for call in costs)
    finally:
        await session.close()


async def test_pending_continuation_frames_reach_native_recognition_without_exceeding_transport_bounds(
    monkeypatch, quiet_handler
):
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())
    monkeypatch.setattr(CostService, "record_estimate", AsyncMock())
    received = bytearray()

    class Recognizer:
        def __init__(self):
            self.finished = asyncio.Event()

        async def send(self, pcm):
            received.extend(pcm)

        async def finish(self):
            self.finished.set()

        async def __aiter__(self):
            await self.finished.wait()
            yield TranscriptUpdate("лунева", True)

    _recognizer(monkeypatch, Recognizer)
    owner = _owner(make_web_handler, quiet_handler)
    session = _session(owner)
    turn = CallerTurnEngine(lambda: 1000.0, False, False)
    turn.voice_started()
    turn.caller_audio(bytes(320), 8000)
    turn.voice_ended()
    turn.endpoint_scored(turn.score_in_flight, True, 0.99)
    turn.reply_started()
    frames = [index.to_bytes(2, "little") * 3200 for index in range(1, 5)]
    for frame in frames:
        turn.caller_audio(frame, 8000)
    (forwarded,) = [intent for intent in turn.voice_started() if isinstance(intent, ForwardCallerAudio)]
    resampler = PcmResampler(8000, CASCADE_RATE)
    expected = bytearray()
    try:
        for frame in forwarded.frames:
            pcm = resampler.push(frame)
            expected.extend(pcm)
            await session.append(pcm)
        assert session.input is not None and not session.input.incomplete
        async with asyncio.timeout(1):
            while received != expected:
                await asyncio.sleep(0)
        assert b"".join(forwarded.frames) == b"".join(frames)
    finally:
        await session.close()
        await owner._cp_drain_costs()


async def test_a_segment_rotates_on_elapsed_time_even_when_little_audio_arrived(monkeypatch, quiet_handler):
    streams = []
    monkeypatch.setattr(cascade, "CASCADE_STREAM_SECONDS", 0.05)
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())

    class Recognizer:
        def __init__(self):
            self.finished = asyncio.Event()
            self.index = len(streams)
            streams.append(self)

        async def send(self, pcm):
            pass

        async def finish(self):
            self.finished.set()

        async def __aiter__(self):
            await self.finished.wait()
            yield TranscriptUpdate(f"часть{self.index}", True)

    _recognizer(monkeypatch, Recognizer)
    owner = _owner(make_web_handler, quiet_handler)
    session = _session(owner)
    try:
        await session.append(bytes(480))
        async with asyncio.timeout(1):
            while len(streams) < 1 or not streams[0].finished.is_set():
                await asyncio.sleep(0.01)
        await session.append(bytes(480))
        await session.send({"type": "input_audio_buffer.commit"})
        event, consumed = await asyncio.wait_for(session.events.get(), 1)
        consumed.set()
        assert event["transcript"] == "часть0 часть1"
        assert not event["incomplete"]
    finally:
        await session.close()


async def test_a_drain_timeout_keeps_final_text_and_bills_what_was_sent(monkeypatch, quiet_handler):
    monkeypatch.setattr(cascade, "CASCADE_RECOGNITION_DRAIN", 0.01)
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())

    class Recognizer:
        def __init__(self):
            self.finished = asyncio.Event()

        async def send(self, pcm):
            pass

        async def finish(self):
            self.finished.set()

        async def __aiter__(self):
            await self.finished.wait()
            yield TranscriptUpdate("двенадцать лицензий", True)
            await asyncio.Event().wait()

    _recognizer(monkeypatch, Recognizer)
    owner = _owner(make_web_handler, quiet_handler)
    session = _session(owner)
    await session.append(b"\x01\x00" * 480)
    await session.send({"type": "input_audio_buffer.commit"})
    try:
        event, consumed = await asyncio.wait_for(session.events.get(), 1)
        assert event["transcript"] == "двенадцать лицензий"
        assert event["incomplete"]
        consumed.set()
        await session.recognized
        await owner._cp_drain_costs()
        billed = CostService.record_cost.await_args
        assert billed.args[2] is CostCategoryEnum.SPEECH_RECOGNITION
        assert billed.args[4] == {cascade.Unit.INPUT_AUDIO_SECOND: STT_BILLING_BLOCK_SECONDS}
        assert billed.args[5]["completed"] is False
    finally:
        await session.close()


@pytest.mark.parametrize("reverse", [False, True])
async def test_recognition_publishes_commits_in_order_even_when_the_provider_finishes_in_reverse(
    monkeypatch,
    quiet_handler,
    reverse,
):
    streams = []
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())

    class Recognizer:
        def __init__(self):
            self.release = asyncio.Event()
            self.index = len(streams)
            streams.append(self)

        async def send(self, pcm):
            pass

        async def finish(self):
            pass

        async def __aiter__(self):
            await self.release.wait()
            yield TranscriptUpdate(str(self.index), True)

    _recognizer(monkeypatch, Recognizer)
    owner = _owner(make_web_handler, quiet_handler)
    session = _session(owner)
    tasks = []
    for _ in range(2):
        await session.append(bytes(480))
        await session.send({"type": "input_audio_buffer.commit"})
        tasks.append(session.recognized)
        await asyncio.wait_for(session.input_close_task, 1)
    try:
        async with asyncio.timeout(2):
            while len(streams) != 2:
                await asyncio.sleep(0)
            for index in [1, 0] if reverse else [0, 1]:
                streams[index].release.set()
                await asyncio.sleep(0)
            for expected in ("0", "1"):
                event, consumed = await session.events.get()
                assert event["transcript"] == expected
                consumed.set()
            await asyncio.gather(*tasks)
            await owner._cp_drain_costs()
    finally:
        await session.close()


async def test_recognition_failure_before_commit_is_reported_when_the_caller_finishes(monkeypatch, quiet_handler):
    failed = asyncio.Event()
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())

    class Recognizer:
        async def send(self, pcm):
            failed.set()
            raise ConnectionError("connection lost after write")

        async def finish(self):
            pass

        async def __aiter__(self):
            await asyncio.Event().wait()
            yield TranscriptUpdate("", True)

    _recognizer(monkeypatch, Recognizer)
    owner = _owner(make_web_handler, quiet_handler)
    session = _session(owner)
    await session.append(bytes(480))
    try:
        async with asyncio.timeout(2):
            await failed.wait()
            await session.send({"type": "input_audio_buffer.commit"})
            event, consumed = await session.events.get()
            assert event["incomplete"] and event["transcript"] == ""
            consumed.set()
            await session.recognized
            await owner._cp_drain_costs()
            assert CostService.record_cost.await_args.args[5]["completed"] is False
    finally:
        await session.close()


async def test_a_frame_larger_than_one_second_is_a_programming_error(quiet_handler):
    owner = _owner(make_web_handler, quiet_handler)
    session = _session(owner)
    with pytest.raises(ValueError, match="frame size"):
        await session.append(bytes(CASCADE_FRAME_BYTES + 2))
    await session.close()


@pytest.mark.parametrize("stall", ["backpressure", "backlog"])
async def test_a_stalled_recognizer_degrades_the_input_instead_of_ending_the_call(monkeypatch, quiet_handler, stall):
    class Recognizer:
        async def send(self, pcm):
            await asyncio.Event().wait()

        async def finish(self):
            pass

        async def __aiter__(self):
            await asyncio.Event().wait()
            yield TranscriptUpdate("", False)

    _recognizer(monkeypatch, Recognizer)
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())
    monkeypatch.setattr(cascade, "CASCADE_QUEUED_AUDIO_BYTES", 960)
    monkeypatch.setattr(cascade, "CASCADE_INPUT_WAIT", 0.02)
    owner = _owner(make_web_handler, quiet_handler)
    owner.clock = DrivenClock()
    session = _session(owner)
    try:
        async with asyncio.timeout(1):
            if stall == "backlog":
                for _ in range(2):
                    await session.append(bytes(480))
                    await session.send({"type": "input_audio_buffer.commit"})
                    await asyncio.wait({session.input_close_task})
                await session.append(bytes(480))
            else:
                for _ in range(4):
                    await session.append(bytes(960))
            current = session.input
            assert current.incomplete
            await session.append(bytes(480))
            await session.send({"type": "input_audio_buffer.commit"})
            await asyncio.wait({session.input_close_task})
            assert current.committed.is_set()
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_reconnect_replay_reaches_a_healthy_recognizer_without_queue_loss(monkeypatch, quiet_handler, factory):
    received = bytearray()
    finished = asyncio.Event()

    class Recognizer:
        async def send(self, pcm):
            received.extend(pcm)

        async def finish(self):
            finished.set()

        async def __aiter__(self):
            await finished.wait()
            yield TranscriptUpdate("Вопрос", True)

    _recognizer(monkeypatch, Recognizer)
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    frames = tuple(bytes(CASCADE_RATE * 2 // 50) for _ in range(6 * 50))
    owner._cp_replay.forwarded(frames, CASCADE_RATE, len(frames))
    try:
        await asyncio.wait_for(owner._cp_replay_caller_audio(session), 2)
        for _ in range(10):
            await asyncio.sleep(0)
        assert received == b"".join(frames)
        assert not session.input.incomplete
    finally:
        await session.close()
        await owner._cp_drain_costs()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("seconds", [0.1, 0.5])
@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("consuming", [False, True], ids=["terminal-queued", "terminal-consuming"])
@pytest.mark.parametrize("failure", ["provider", "deadline"])
async def test_failed_synthesis_keeps_only_heard_history_and_leaves_the_answer_owed(
    monkeypatch,
    quiet_handler,
    factory,
    seconds,
    held,
    consuming,
    failure,
):
    _providers(monkeypatch, "response.completed", "Цена 1500 рублей. Доставка бесплатно.", None)
    if failure == "deadline":
        monkeypatch.setattr(cascade, "CASCADE_REPLY_TIMEOUT", 0.1)

    async def speech(fragments, voice, role, rate, timeout, usage):
        async for text in fragments:
            usage.submitted_characters += len(text)
        owner.turn.awaiting_words = held
        yield b"\x01\x00" * int(CASCADE_RATE * seconds)
        if failure == "deadline":
            await asyncio.Event().wait()
        raise ConnectionError("synthesis failed after first audio")

    async def recognize(pcm, rate, usage):
        usage.submitted_bytes = usage.sent_bytes = len(pcm)
        yield (SpeechWord("Цена", 0, 50),)
        usage.completed = True

    monkeypatch.setattr(cascade, "stream_speech", speech)
    monkeypatch.setattr(control_plane, "transcribe_clip", recognize)
    owner = _owner(factory, quiet_handler)
    session = _session(owner)
    entered, release = _hold_terminal(monkeypatch, owner, session, consuming)
    running = asyncio.create_task(_reply(owner, session))
    try:
        async with asyncio.timeout(1):
            await entered.wait()
        assert owner.realtime.owns_response_timeout(session, session.reply.identity)
        release.set()
        reply = await running
        completion = owner._cp_record_response_usage.await_args.args[0]
        assert completion.failure is (
            CompletionFailureReasonEnum.NATIVE_REPLY_DEADLINE_EXHAUSTED if failure == "deadline" else None
        )
        if held:
            assert not owner._cp_response_origins[reply.identity].audio_admitted
            owner.turn.awaiting_words = False
            await owner._cp_release_patience_now()
        await owner._cp_drain_history()
        origin = owner._cp_response_origins[reply.identity]
        assert origin.audio_admitted
        assert owner.debt.answered_turn < owner._cp_caller_turns
        assert origin.history.content == ("Цена" if seconds >= 0.3 else "")
        assert origin.history.interrupted
        await owner._cp_drain_costs()
        assert CostService.record_cost.await_args_list[0].args[4] == {
            "input_text_token": 20,
            "cached_input_text_token": 3,
            "output_text_token": 7,
        }
    finally:
        release.set()
        await session.close()
        await asyncio.gather(running, return_exceptions=True)


async def test_updating_greeting_instructions_does_not_cancel_its_speech(quiet_handler):
    owner = _owner(make_web_handler, quiet_handler)
    session = _session(owner)
    task = asyncio.create_task(asyncio.Event().wait())
    session.reply = SimpleNamespace(task=task, started=True, cancelled=False)
    try:
        await session.send({"type": "session.update", "session": {"instructions": "Теперь слушай"}})
        assert not task.cancelling()
        assert not session.reply.cancelled
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await session.close()


@pytest.mark.usefixtures("parity_boundaries", "silent_line_synthesis")
@pytest.mark.parametrize("make_leg", PARITY_LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("opening_started", [True, False], ids=["old-opening", "current-input"])
async def test_native_opening_takeover_preserves_only_the_current_inputs_answer(monkeypatch, make_leg, opening_started):
    question, answer = "Сколько стоит услуга?", "Услуга стоит 1500 рублей."
    greeting = "Здравствуйте! Чем могу помочь?"
    requests, _, synthesized = _providers(monkeypatch, "response.completed", answer, None)
    synthesize = cascade.stream_speech
    entered, generation_release = asyncio.Event(), asyncio.Event()
    confirming, confirmation_release = asyncio.Event(), asyncio.Event()

    async def prepared_speech(fragments, voice, role, rate, timeout, usage):
        async for text in fragments:
            if text == greeting:
                entered.set()
                await generation_release.wait()

            async def current_text(value):
                yield value

            async for pcm in synthesize(current_text(text), voice, role, rate, timeout, usage):
                yield pcm

    class Recognizer:
        def __init__(self):
            self.finished = asyncio.Event()

        async def send(self, pcm):
            pass

        async def finish(self):
            self.finished.set()

        async def __aiter__(self):
            await self.finished.wait()
            yield TranscriptUpdate(question, True)

    _recognizer(monkeypatch, Recognizer)
    monkeypatch.setattr(cascade, "stream_speech", prepared_speech)
    leg = _wire_reconnect(make_leg())
    owner = leg.h
    owner.assistant_config = make_assistant_config(
        first_message=greeting,
        first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
    )
    owner._cp_spawn_control_tail = Mock()
    owner.state.waiting_for_initial_greeting = True
    owner._cp_caller_turns = 0
    owner.state.messages.clear()
    session = _session(owner)
    original_confirm = owner._cp_confirm_provisional_turn

    async def confirm():
        confirming.set()
        await confirmation_release.wait()
        await original_confirm()

    monkeypatch.setattr(owner, "_cp_confirm_provisional_turn", confirm)
    completed = set()
    dispatch = owner._cp_dispatch_provider_event

    async def consume():
        async for event in session:
            await dispatch(event)
            if event["type"] == "response.done":
                completed.add(event["response"]["id"])

    pump = asyncio.create_task(consume())
    try:
        async with asyncio.timeout(3):
            if opening_started:
                await owner._cp_send_provider(session, {"type": "response.create"})
                await entered.wait()
            pcm = b"\x01\x00" * CASCADE_RATE * 2
            owner._cp_replay.forwarded((pcm,), CASCADE_RATE, 1)
            owner._cp_replay.committed()
            for start in range(0, len(pcm), CASCADE_FRAME_BYTES):
                await session.append(pcm[start : start + CASCADE_FRAME_BYTES])
            await owner._cp_send_provider(session, {"type": "input_audio_buffer.commit"})
            if not opening_started:
                await owner._cp_send_provider(session, {"type": "response.create"})
            captured = session.reply
            await confirming.wait()
            origin = owner._cp_response_origins[captured.identity]
            assert origin.retired is opening_started
            if opening_started:
                generation_release.set()
                await asyncio.wait({captured.task})
                assert synthesized == [greeting]
                assert not leg.audio_emitted()
            else:
                assert captured.recognized is session.recognized
                assert "instructions" not in captured.request
            confirmation_release.set()
            await asyncio.wait({session.recognized})
            if opening_started:
                while captured.identity not in completed:
                    await asyncio.sleep(0)
                await owner._cp_send_provider(session, {"type": "response.create"})
            reply = session.reply
            await asyncio.wait({reply.task})
            while reply.identity not in completed:
                await asyncio.sleep(0)
        await owner._cp_drain_history()
        assert not owner.state.waiting_for_initial_greeting
        assert owner._cp_caller_turns == 1
        assert leg.caller_lines() == [question]
        assert await leg.assistant_lines() == [answer]
        assert leg.audio_emitted()
        assert synthesized == ([greeting, answer] if opening_started else [answer])
        assert len(requests) == 1
        assert "instructions" not in reply.request
        assert any(row.get("content") == question for row in requests[-1]["messages"])
    finally:
        generation_release.set()
        confirmation_release.set()
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.usefixtures("parity_boundaries", "silent_line_synthesis")
@pytest.mark.parametrize("make_leg", PARITY_LEGS, ids=LEG_IDS)
async def test_a_rejected_input_cannot_release_a_directive_less_opening_reply(monkeypatch, make_leg):
    greeting = "Здравствуйте! Чем могу помочь?"
    requests, _, synthesized = _providers(monkeypatch, "response.completed", greeting, None)

    class Recognizer:
        def __init__(self):
            self.finished = asyncio.Event()

        async def send(self, pcm):
            pass

        async def finish(self):
            self.finished.set()

        async def __aiter__(self):
            await self.finished.wait()
            yield TranscriptUpdate("", True)

    _recognizer(monkeypatch, Recognizer)
    leg = _wire_reconnect(make_leg())
    owner = leg.h
    owner.assistant_config = make_assistant_config(
        first_message=greeting,
        first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
    )
    owner._cp_spawn_control_tail = Mock()
    owner._cp_caller_turns = 0
    owner.state.messages.clear()
    owner.state.waiting_for_initial_greeting = True
    owner._cp_owe_the_caller()
    owner.debt.remedy_attempted = True
    owner.debt.cancelled_redrives = 1
    owner.debt.settle()
    session = _session(owner)
    try:
        pcm = b"\x01\x00" * CASCADE_RATE
        owner._cp_replay.forwarded((pcm,), CASCADE_RATE, 1)
        owner._cp_replay.committed()
        await session.append(pcm)
        await owner._cp_send_provider(session, {"type": "input_audio_buffer.commit"})
        rejected = await _reply(owner, session)
        assert "instructions" not in rejected.request
        assert not requests and not synthesized and not leg.audio_emitted()
        assert owner.state.waiting_for_initial_greeting and owner._cp_caller_turns == 0
        assert owner.debt.owed and owner.debt.remedy_attempted and owner.debt.cancelled_redrives == 1
        assert leg.caller_lines() == []
        reply = await _reply(owner, session)
        assert reply.request["opening_line"] == greeting
        assert not requests and not reply.generation_started
        assert synthesized == [greeting]
        assert await leg.assistant_lines() == [greeting]
    finally:
        await session.close()


@pytest.mark.usefixtures("parity_boundaries", "silent_line_synthesis")
@pytest.mark.parametrize("make_leg", PARITY_LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("empty_input_consumed", [False, True], ids=["no-input", "consumed-empty-input"])
@pytest.mark.parametrize("invalid", [None, "length", "protocol"])
async def test_an_empty_conversation_requests_its_greeting_without_inventing_caller_history(
    monkeypatch,
    make_leg,
    empty_input_consumed,
    invalid,
):
    greeting = "Салон «Золотой локон», здравствуйте! Чем могу помочь?"
    if invalid == "length":
        greeting *= 100
    elif invalid == "protocol":
        greeting = "<think>Здравствуйте!"
    requests, _, synthesized = _providers(monkeypatch, "response.completed", greeting, None)
    leg = _wire_reconnect(make_leg())
    owner = leg.h
    owner.realtime = CascadeProvider()
    owner.assistant_config = make_assistant_config(
        first_message=greeting,
        first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
    )
    owner._cp_spawn_control_tail = Mock()
    owner._cp_caller_turns = 0
    owner.state.messages.clear()
    owner.state.waiting_for_initial_greeting = True
    session = _session(owner)
    try:
        if empty_input_consumed:
            session.recognized = asyncio.create_task(asyncio.sleep(0))
            await session.recognized
        reply = await _reply(owner, session)
        await owner._cp_drain_history()
        assert not requests
        assert not reply.generation_started
        assert greeting not in session.configuration["instructions"]
        if invalid is not None:
            assert not synthesized and not leg.audio_emitted()
            assert not owner.state.messages
            assert reply.control is None
            return
        assert "".join(synthesized) == greeting
        assert reply.text == greeting
        assert not any(row.speaker is SpeakerEnum.CALLER for row in owner.state.messages)
        assert await leg.assistant_lines() == [greeting]
        assert leg.audio_emitted()
    finally:
        await session.close()


@pytest.mark.parametrize("invalid", ["valid", "input_tokens_details", "output_tokens_details"])
async def test_invalid_provider_usage_never_becomes_a_known_zero_cost(monkeypatch, quiet_handler, invalid):
    _providers(monkeypatch, "response.completed", "", None)
    owner = _owner(make_web_handler, quiet_handler)
    session = _session(owner)
    reply = ComposedReply(ReplyRequestOrigin(0, 1), False, {}, {}, None, ())
    reply.generation_started = True
    reply.usage = {"input_tokens": 0, "output_tokens": 0}
    reply.usage[invalid] = False if invalid == "valid" else {"valid": False}
    session.record_reply(reply)
    await owner._cp_drain_costs()
    CostService.record_cost.assert_not_awaited()
    assert CostService.record_estimate.await_args.args[4] is None
    await session.close()


async def test_evicted_context_is_not_an_empty_opening_or_a_paid_generation(monkeypatch, quiet_handler):
    requests, _, synthesized = _providers(monkeypatch, "response.completed", "Неправильный ответ", None)
    monkeypatch.setattr(cascade, "CASCADE_CONTEXT_LIMIT", 1)
    owner = _owner(make_web_handler, quiet_handler)
    session = _session(owner)
    try:
        reply = await _reply(owner, session)
        await owner._cp_drain_costs()
        assert not reply.generation_started
        assert not requests
        assert not synthesized
        assert not reply.text
        CostService.record_cost.assert_not_awaited()
    finally:
        await session.close()


@pytest.mark.parametrize("factory", LEGS, ids=LEG_IDS)
async def test_a_composed_answer_has_no_parallel_generator_continuation_or_replayed_history(
    monkeypatch,
    quiet_handler,
    factory,
):
    requests, _, synthesized = _providers(
        monkeypatch,
        "response.completed",
        "Цена для десяти лицензий — 1500 рублей.",
        None,
    )
    owner = _owner(factory, quiet_handler)
    owner.state.messages.extend(
        [
            MessageInput(SpeakerEnum.ASSISTANT, "Рассчитать для девяти?"),
            MessageInput(SpeakerEnum.CALLER, "Десять, не девять"),
        ]
    )
    session = _session(owner)
    try:
        reply = await _reply(owner, session)
        assert reply.text == "Цена для десяти лицензий — 1500 рублей."
        assert len(requests) == 1
        assert synthesized == [reply.text]
        assert requests[0]["messages"][-1] == {"role": "user", "content": "Десять, не девять"}
        assert session.anchored == []
        assert not session.calls
        assert not owner._reconnect_requested
    finally:
        await session.close()
