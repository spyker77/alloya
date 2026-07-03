import asyncio
import base64
import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import orjson
from sqlalchemy import select

from src.ai.agents.control_agent import ControlAction
from src.ai.control import ControlOutcome
from src.ai.models import Unit, price_usage
from src.enums.assistant import ModelProviderEnum
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import EndCallReasonEnum, SpeakerEnum
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.events import OpenAIEventDispatcher
from src.handlers.call_helpers.lifecycle import CallLifecycleManager
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput
from src.handlers.call_helpers.state import (
    CallState,
    HangupMode,
    HangupState,
    TaskState,
    TokenUsage,
)
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.handlers.call_helpers.turn_engine import TurnEngine
from src.models.call import Call
from src.models.cost_event import CostEvent
from src.models.message import Message
from src.schemas.call import TeammateRef
from src.utils.time_utils import utcnow

# Mirrors TEST_USD_TO_RUB seeded into Redis by the autouse _seed_fx_rate fixture in conftest.
USD_TO_RUB = 77.0

_YANDEX_MODEL = "speech-realtime-260528"
_YANDEX_FIRST_TURN = {
    "input_token_details": {"cached_tokens_details": {"text_tokens": 0}, "text_tokens": 1185},
    "output_token_details": {"audio_tokens": 3, "text_tokens": 7},
}
_YANDEX_CACHED_TURN = {
    "input_token_details": {"cached_tokens_details": {"text_tokens": 1168}, "text_tokens": 33},
    "output_token_details": {"audio_tokens": 5, "text_tokens": 11},
}


def _make_closing_handler() -> CallWebSocketHandler:
    # Build a handler for the tool-call closing path without the full websocket/telephony constructor.
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call_id = "test-closing"
    handler.state = CallState()
    handler.hangup_state = HangupState()
    handler.provider_ws = AsyncMock()
    handler.recorder = None
    handler.call = SimpleNamespace(workspace_id=None, call_variables=None)
    handler.assistant_config = SimpleNamespace(
        forward_phone_number="+79991112233",
        teammates=[],
    )
    handler.update_call_messages = AsyncMock()
    handler.update_token_usage = AsyncMock()
    handler.request_hangup = AsyncMock()
    handler.tools_executor = CallToolsExecutor(handler)
    handler._control_task = None
    return handler


def _function_call(name: str) -> dict:
    return {"response": {"output": [{"type": "function_call", "name": name, "call_id": "c1", "arguments": "{}"}]}}


async def test_end_call_hangs_up_cleanly_without_farewell_turn():
    handler = _make_closing_handler()

    await handler.handle_response_done(_function_call("end_call"))

    handler.request_hangup.assert_awaited_once_with(mode=HangupMode.GRACEFUL)
    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    assert not any(m.get("type") == "response.create" and m.get("response", {}).get("instructions") for m in sent)


async def test_transfer_to_human_bridges_immediately():
    handler = _make_closing_handler()
    handler.tools_executor.execute_transfer = AsyncMock()

    await handler.handle_response_done(_function_call("transfer_to_human"))

    handler.tools_executor.execute_transfer.assert_awaited_once_with("+79991112233")


async def test_transcription_launches_control_plane_for_single_assistant():
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call_id = "solo"
    handler.state = CallState()
    handler.recorder = None
    handler.update_call_messages = AsyncMock()
    handler._launch_control_decision = MagicMock()

    await handler._handle_transcription({"transcript": "я передумал, на этом всё, пока"})

    handler._launch_control_decision.assert_called_once()


def _make_leak_handler() -> CallWebSocketHandler:
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call_id = "leak-test"
    handler.state = CallState()
    handler.recorder = None
    handler.call = SimpleNamespace(workspace_id=None, call_variables=None)
    handler.assistant_config = SimpleNamespace(teammates=[])
    handler.tools_executor = SimpleNamespace(tool_names=frozenset({"transfer_to_assistant", "end_call"}))
    handler._control_task = None
    handler.handle_tool_call = AsyncMock()
    handler.handle_audio_delta = AsyncMock()
    handler.update_call_messages = AsyncMock()
    handler.update_token_usage = AsyncMock()
    return handler


async def test_text_leak_gates_audio():
    handler = _make_leak_handler()
    for delta in ["Соединяю вас", " со специалистом.", "\n\n", '{"name":', ' "end_call"}']:
        await handler._handle_output_text_delta_event({"delta": delta})
    assert handler.turn.leak_guard.suppress_audio is True

    # Audio arriving after the leak is detected must not be forwarded to the caller.
    await handler._handle_audio_delta_event({"delta": "base64audio"})
    handler.handle_audio_delta.assert_not_called()


async def test_clean_text_does_not_gate_audio():
    handler = _make_leak_handler()
    await handler._handle_output_text_delta_event({"delta": "Здравствуйте! Чем помочь?"})
    assert handler.turn.leak_guard.suppress_audio is False

    await handler._handle_audio_delta_event({"delta": "base64audio"})
    handler.handle_audio_delta.assert_called_once()


async def test_response_done_structured_call_skips_leak_recovery():
    handler = _make_leak_handler()
    response = {
        "response": {
            "output": [
                {"type": "function_call", "name": "transfer_to_assistant", "call_id": "c1", "arguments": "{}"},
            ]
        }
    }
    await handler.handle_response_done(response)
    handler.handle_tool_call.assert_called_once()


async def test_dead_turn_reprompts_for_direct_answer():
    handler = _make_leak_handler()
    handler.hangup_state = SimpleNamespace(requested=False)
    handler.provider_ws = AsyncMock()
    handler._dead_turn_recovered = False

    await handler.handle_response_done({"response": {"output": []}})

    handler.provider_ws.send.assert_awaited_once()
    sent = orjson.loads(handler.provider_ws.send.await_args.args[0])
    assert sent["type"] == "response.create"
    assert sent["response"]["tool_choice"] == "none"


async def test_empty_text_error_reprompts():
    handler = _make_leak_handler()
    handler.hangup_state = SimpleNamespace(requested=False)
    handler.provider_ws = AsyncMock()
    handler._dead_turn_recovered = False

    await handler._handle_provider_error_event({"type": "error", "error": {"message": "INVALID_ARGUMENT: Empty text"}})

    handler.provider_ws.send.assert_awaited_once()
    sent = orjson.loads(handler.provider_ws.send.await_args.args[0])
    assert sent["response"]["tool_choice"] == "none"


def _make_error_handler() -> CallWebSocketHandler:
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call_id = "test-provider-error"
    handler.state = CallState()
    handler.hangup_state = HangupState()
    handler.assistant_config = SimpleNamespace(max_duration_seconds=300)
    handler.update_call_messages = AsyncMock()
    handler.request_hangup = AsyncMock()
    return handler


async def test_provider_error_triggers_immediate_hangup():
    handler = _make_error_handler()

    await handler._handle_provider_error_event({"type": "error", "error": {"message": "boom"}})

    assert handler.hangup_state.provider_error is True
    handler.request_hangup.assert_awaited_once_with(mode=HangupMode.IMMEDIATE)
    handler.update_call_messages.assert_awaited_once()


async def test_provider_error_is_noop_when_already_winding_down():
    handler = _make_error_handler()
    handler.hangup_state.requested = True

    await handler._handle_provider_error_event({"type": "error"})

    assert handler.hangup_state.provider_error is False
    handler.request_hangup.assert_not_called()


async def test_recoverable_unoffered_tool_error_keeps_call_alive():
    handler = _make_error_handler()

    await handler._handle_provider_error_event(
        {
            "type": "error",
            "error": {"message": "Model called unexpected tool file_search"},
        }
    )

    assert handler.hangup_state.provider_error is False
    handler.request_hangup.assert_not_called()


async def test_recoverable_pending_tool_error_keeps_call_alive():
    handler = _make_error_handler()

    await handler._handle_provider_error_event(
        {
            "type": "error",
            "error": {"message": "response rejected: WAITING_FOR_TOOL_RESULT"},
        }
    )

    assert handler.hangup_state.provider_error is False
    handler.request_hangup.assert_not_called()


def _make_transcription_handler() -> CallWebSocketHandler:
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call_id = "transcription"
    handler.state = CallState()
    handler.recorder = None
    handler.update_call_messages = AsyncMock()
    handler._launch_control_decision = MagicMock()
    return handler


async def test_junk_transcript_skipped_entirely():
    handler = _make_transcription_handler()

    await handler._handle_transcription({"transcript": "м"})

    handler.update_call_messages.assert_not_called()
    handler._launch_control_decision.assert_not_called()


async def test_transcription_refreshes_silence_activity():
    handler = _make_transcription_handler()
    handler.state.speech.last_activity_monotonic = 0.0

    await handler._handle_transcription({"transcript": "я ещё рассказываю свою историю"})

    assert handler.state.speech.last_activity_monotonic > 0.0  # mid-monologue prefixes must feed the monitor


async def test_silence_monitor_spares_speaking_caller(monkeypatch):
    handler = _make_control_handler()
    handler.assistant_config.silence_timeout_seconds = 10
    handler.state.speech.user_speaking = True
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    ticks = [0]

    async def fake_sleep(_seconds):
        clock[0] += 100  # every check is way past the timeout — only the speaking guard can spare the call
        ticks[0] += 1
        if ticks[0] >= 3:
            handler.state.finalized = True

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    handler.request_hangup.assert_not_called()
    assert handler.hangup_state.silence_timeout is False


async def test_provider_error_is_noop_when_finalized():
    handler = _make_error_handler()
    handler.state.finalized = True

    await handler._handle_provider_error_event({"type": "error"})

    handler.request_hangup.assert_not_called()


def test_provider_error_resolves_to_error_end_reason():
    handler = _make_error_handler()
    now = utcnow()
    handler.state.call_start_time = now
    handler.state.call_end_time = now
    handler.hangup_state.provider_error = True

    assert handler._determine_end_call_reason() == EndCallReasonEnum.ERROR


def _make_yandex_handler(call) -> CallWebSocketHandler:
    # Exercise the finalize wiring without the full websocket/telephony constructor.
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call = call
    handler.call_id = str(call.id)
    handler.provider = ModelProviderEnum.YANDEX
    handler.assistant_config = SimpleNamespace(llm_model=_YANDEX_MODEL)
    handler.tokens = TokenUsage()
    return handler


async def _single_event(db_session, call_id) -> CostEvent:
    result = await db_session.execute(
        select(CostEvent).where(CostEvent.call_id == call_id, CostEvent.category == CostCategoryEnum.REALTIME_TOKENS)
    )
    return result.scalar_one()


async def test_finalize_records_realtime_cost_with_token_component(create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    handler = _make_yandex_handler(call)
    await handler.update_token_usage(_YANDEX_FIRST_TURN)
    handler.tokens.add_input_audio(24000 * 2 * 60, 24000)  # 60s in
    handler.tokens.add_output_audio(44100 * 2 * 20, 44100)  # 20s out

    expected_usd = price_usage(_YANDEX_MODEL, handler.tokens.to_units())
    await handler._record_realtime_cost()

    event = await _single_event(db_session, call.id)
    assert event.source == _YANDEX_MODEL
    assert event.amount_minor == round(expected_usd * USD_TO_RUB * 100)
    assert event.detail["usage"]["input_text_token"] == 1185  # dominant component, captured
    assert event.detail["usage"]["output_text_token"] == 7
    assert event.detail["usage"]["input_audio_second"] == 60.0
    assert event.detail["usage"]["output_audio_second"] == 20.0
    # Output audio tokens are reported but NOT billed (Yandex bills audio per second).
    assert "output_audio_token" in event.detail["usage"]
    audio_only = price_usage(_YANDEX_MODEL, {Unit.INPUT_AUDIO_SECOND: 60.0, Unit.OUTPUT_AUDIO_SECOND: 20.0})
    assert event.detail["provider_cost_usd"] > audio_only


async def test_finalize_handles_yandex_exclusive_cached_turn(create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    handler = _make_yandex_handler(call)
    await handler.update_token_usage(_YANDEX_CACHED_TURN)

    expected_usd = price_usage(_YANDEX_MODEL, handler.tokens.to_units())
    await handler._record_realtime_cost()

    event = await _single_event(db_session, call.id)
    assert event.amount_minor == round(expected_usd * USD_TO_RUB * 100)
    assert event.detail["usage"]["input_text_token"] == 33  # 1201 total − 1168 cached
    assert event.detail["usage"]["cached_input_text_token"] == 1168


async def test_finalize_skips_when_no_usage(create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    handler = _make_yandex_handler(call)
    await handler._record_realtime_cost()

    result = await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))
    assert result.scalar_one_or_none() is None


async def test_update_token_usage_ignores_empty(create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    handler = _make_yandex_handler(call)
    await handler.update_token_usage({})  # no usage → no-op
    assert handler.tokens.to_units()[Unit.INPUT_TEXT_TOKEN] == 0


def _handler_with_call(call: Call) -> CallWebSocketHandler:
    # _record_config_segment only touches self.call + its own db_context — skip the full constructor.
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call = call
    return handler


async def test_record_config_segment_first_swap_seeds_entry(
    db_session,
    create_call,
    create_assistant,
    assistant_config_factory,
):
    entry = await create_assistant(name="Reception")  # real assistant — call.assistant_id is an FK
    designer_id = uuid4()
    call = await create_call(assistant_id=entry.id)
    handler = _handler_with_call(call)
    target = assistant_config_factory(name="Designer", assistant_id=designer_id)

    await handler._record_config_segment(target)

    await db_session.refresh(call)
    history = call.assistant_config_history
    assert len(history) == 2
    # The entry assistant is back-filled from the call's existing snapshot on the first swap.
    assert history[0]["assistant_id"] == str(entry.id)
    assert history[0]["name"] == call.assistant_config["name"]
    assert history[0]["config"] == call.assistant_config
    # The swapped-in teammate is appended with its own immutable snapshot.
    assert history[1]["assistant_id"] == str(designer_id)
    assert history[1]["name"] == "Designer"
    assert history[1]["config"]["name"] == "Designer"


async def test_record_config_segment_appends_without_reseeding(db_session, create_call, assistant_config_factory):
    a_id, b_id, c_id = uuid4(), uuid4(), uuid4()
    # Pre-existing timeline (segment assistant_ids are plain JSON, not FKs) — call.assistant_id left null.
    call = await create_call(
        assistant_config_history=[
            {"assistant_id": str(a_id), "name": "A", "config": {"name": "A"}, "at": "t0"},
            {"assistant_id": str(b_id), "name": "B", "config": {"name": "B"}, "at": "t1"},
        ],
    )
    handler = _handler_with_call(call)
    target = assistant_config_factory(name="C", assistant_id=c_id)

    await handler._record_config_segment(target)

    await db_session.refresh(call)
    # Existing timeline is preserved and the new teammate is appended — the entry is not re-seeded.
    assert [h["name"] for h in call.assistant_config_history] == ["A", "B", "C"]
    assert call.assistant_config_history[2]["assistant_id"] == str(c_id)


async def test_no_history_written_without_swap(db_session, create_call):
    call = await create_call()
    assert call.assistant_config_history is None


def _make_control_handler() -> CallWebSocketHandler:
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call_id = "test-control"
    handler.state = CallState()
    handler.hangup_state = HangupState()
    handler.provider_ws = AsyncMock()
    handler.transfer_count = 0
    handler._control_task = None
    handler._last_control_caller_msg = None
    handler._routed_this_utterance = False
    handler.assistant_config = SimpleNamespace(
        teammates=[],
        team_id=uuid4(),
        workspace_id=uuid4(),
        forward_phone_number="+79991112233",
        name="Координатор",
        description="Принимаю входящие звонки",
    )
    handler.call = SimpleNamespace(workspace_id=uuid4(), id=uuid4(), call_variables=None)
    handler.swap_active_assistant = AsyncMock()
    handler.request_hangup = AsyncMock()
    handler.update_call_messages = AsyncMock()
    handler.tools_executor = SimpleNamespace(
        execute_transfer=AsyncMock(), _send_tool_response=AsyncMock(), handle_tool_call=AsyncMock()
    )
    return handler


def _patch_load(monkeypatch, target) -> None:
    monkeypatch.setattr(
        control_plane_module,
        "CallService",
        lambda db: SimpleNamespace(load_assistant_config=AsyncMock(return_value=target)),
    )


async def test_control_decision_dispatches_route_and_escalate():
    handler = _make_control_handler()
    handler._apply_route = AsyncMock()
    handler._apply_escalate = AsyncMock()
    tm = TeammateRef(assistant_id=uuid4(), name="Tech", description="d")

    await handler._apply_control_decision(ControlOutcome(ControlAction.ROUTE, tm, None))
    handler._apply_route.assert_awaited_once_with(tm)
    await handler._apply_control_decision(ControlOutcome(ControlAction.ESCALATE, None, None))
    handler._apply_escalate.assert_awaited_once()


async def test_control_end_confirms_before_hangup():
    handler = _make_control_handler()
    handler._apply_end = AsyncMock()
    handler.state.speech.user_speaking = False
    handler._last_control_caller_msg = "спасибо, до свидания"

    await handler._apply_control_decision(ControlOutcome(ControlAction.END, None, None))
    handler._apply_end.assert_not_called()
    assert handler._end_pending is True
    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    assert any(m.get("type") == "response.create" for m in sent)  # spoken re-prompt, not a silent hangup

    handler._last_control_caller_msg = "нет, это всё"  # the caller's answer to the confirm question
    await handler._apply_control_decision(ControlOutcome(ControlAction.END, None, None))
    handler._apply_end.assert_awaited_once()


async def test_control_end_not_confirmed_by_same_utterance():
    handler = _make_control_handler()
    handler._apply_end = AsyncMock()
    handler.state.speech.user_speaking = False
    handler._last_control_caller_msg = "спасибо"

    await handler._apply_control_decision(ControlOutcome(ControlAction.END, None, None))
    assert handler._end_pending is True

    handler._last_control_caller_msg = "спасибо, до свидания"  # fuller prefix of the arming utterance
    await handler._apply_control_decision(ControlOutcome(ControlAction.END, None, None))
    handler._apply_end.assert_not_called()
    assert handler._end_pending is True  # still awaiting a genuinely new turn


async def test_control_end_not_armed_when_confirm_undeliverable():
    # Mirror of the route gate: if the confirm question can't be spoken (caller mid-utterance), defer entirely —
    # arming without asking would let the next END hang up with no question ever heard.
    handler = _make_control_handler()
    handler._apply_end = AsyncMock()
    handler.state.speech.user_speaking = True

    await handler._apply_control_decision(ControlOutcome(ControlAction.END, None, None))

    assert handler._end_pending is False
    handler._apply_end.assert_not_called()
    handler.provider_ws.send.assert_not_called()


async def test_control_end_confirmation_cancelled_by_live_turn():
    handler = _make_control_handler()
    handler._apply_end = AsyncMock()
    handler._apply_route = AsyncMock()
    handler.state.speech.user_speaking = False

    await handler._apply_control_decision(ControlOutcome(ControlAction.END, None, None))
    assert handler._end_pending is True
    await handler._apply_control_decision(ControlOutcome(ControlAction.STAY, None, None))
    assert handler._end_pending is False
    await handler._apply_control_decision(ControlOutcome(ControlAction.END, None, None))
    handler._apply_end.assert_not_called()


async def test_control_decision_stay_is_noop():
    handler = _make_control_handler()
    handler._apply_route = AsyncMock()
    handler._apply_end = AsyncMock()
    handler._apply_escalate = AsyncMock()
    await handler._apply_control_decision(ControlOutcome(ControlAction.STAY, None, None))
    handler._apply_route.assert_not_called()
    handler._apply_end.assert_not_called()
    handler._apply_escalate.assert_not_called()


async def test_control_route_swaps_and_drives_reply(monkeypatch):
    handler = _make_control_handler()
    target = SimpleNamespace(team_id=handler.assistant_config.team_id, name="Tech", assistant_id=uuid4())
    _patch_load(monkeypatch, target)
    handler.state.speech.user_speaking = False

    await handler._apply_route(TeammateRef(assistant_id=target.assistant_id, name="Tech", description="d"))

    handler.swap_active_assistant.assert_awaited_once_with(target)
    assert handler.transfer_count == 1
    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    assert any(m.get("type") == "response.create" for m in sent)  # not mid-utterance → drive the reply


async def test_control_route_deferred_entirely_when_caller_speaking(monkeypatch):
    handler = _make_control_handler()
    target = SimpleNamespace(team_id=handler.assistant_config.team_id, name="Tech", assistant_id=uuid4())
    _patch_load(monkeypatch, target)
    handler.state.speech.user_speaking = True  # caller barging in / correcting

    await handler._apply_route(TeammateRef(assistant_id=target.assistant_id, name="Tech", description="d"))

    handler.swap_active_assistant.assert_not_called()
    handler.provider_ws.send.assert_not_called()
    assert handler.transfer_count == 0
    assert handler._routed_this_utterance is False  # must re-decide once the utterance completes


async def test_control_route_rejects_cross_team_target(monkeypatch):
    handler = _make_control_handler()
    foreign = SimpleNamespace(team_id=uuid4(), name="Other", assistant_id=uuid4())  # different team
    _patch_load(monkeypatch, foreign)

    await handler._apply_route(TeammateRef(assistant_id=foreign.assistant_id, name="Other", description="d"))

    handler.swap_active_assistant.assert_not_called()  # guardrail: never swap to another team's assistant


async def test_control_route_respects_transfer_budget():
    handler = _make_control_handler()
    handler.transfer_count = control_plane_module.MAX_TRANSFERS_PER_CALL  # budget exhausted
    await handler._apply_route(TeammateRef(assistant_id=uuid4(), name="Tech", description="d"))
    handler.swap_active_assistant.assert_not_called()  # short-circuits before loading the target


async def test_run_control_books_control_plane_cost(monkeypatch):
    handler = _make_control_handler()
    usage = SimpleNamespace(input_tokens=12, output_tokens=34)
    outcome = ControlOutcome(ControlAction.STAY, None, usage)
    monkeypatch.setattr(control_plane_module, "decide_action", AsyncMock(return_value=outcome))
    record = AsyncMock()
    monkeypatch.setattr(control_plane_module.CostService, "record_chat_completion", record)

    result = await handler._run_control([MessageInput(speaker=SpeakerEnum.CALLER, content="хочу")])

    assert result is outcome
    record.assert_awaited_once()
    assert CostCategoryEnum.CONTROL_PLANE in record.await_args.args


async def test_run_control_skips_cost_without_usage(monkeypatch):
    handler = _make_control_handler()
    monkeypatch.setattr(
        control_plane_module,
        "decide_action",
        AsyncMock(return_value=ControlOutcome(ControlAction.STAY, None, None)),
    )
    record = AsyncMock()
    monkeypatch.setattr(control_plane_module.CostService, "record_chat_completion", record)

    await handler._run_control([MessageInput(speaker=SpeakerEnum.CALLER, content="хочу")])

    record.assert_not_called()  # no usage → nothing to bill


async def test_resolve_pending_control_consumes_task():
    handler = _make_control_handler()
    outcome = ControlOutcome(ControlAction.STAY, None, None)

    async def _decided() -> ControlOutcome:
        return outcome

    handler._control_task = asyncio.create_task(_decided())
    assert await handler._resolve_pending_control() is outcome
    assert handler._control_task is None  # consumed
    assert await handler._resolve_pending_control() is None  # nothing pending


async def test_cancel_pending_control_cancels_inflight():
    handler = _make_control_handler()
    task = asyncio.create_task(asyncio.sleep(60))
    handler._control_task = task
    handler._cancel_pending_control()
    assert handler._control_task is None  # teardown leaves no dangling decision task
    with contextlib.suppress(asyncio.CancelledError):
        await task  # drain the cancellation
    assert task.cancelled()


async def test_launch_control_decision_ignores_turns_without_caller():
    handler = _make_control_handler()
    handler._launch_control_decision([MessageInput(speaker=SpeakerEnum.ASSISTANT, content="чем помочь?")])
    assert handler._control_task is None  # nothing to classify without a caller turn


async def test_control_routes_once_per_utterance(monkeypatch):
    handler = _make_control_handler()
    monkeypatch.setattr(handler, "_run_control", AsyncMock())  # don't hit the LLM

    def caller(text: str) -> MessageInput:
        return MessageInput(speaker=SpeakerEnum.CALLER, content=text)

    handler._launch_control_decision([caller("хочу")])
    first = handler._control_task
    assert first is not None

    handler._routed_this_utterance = True  # a route applied for this utterance
    handler._launch_control_decision([caller("хочу купить тарифы")])  # growing-prefix increment of same utterance
    assert handler._control_task is first  # skipped — no ping-pong re-decision

    handler._launch_control_decision([caller("нет, техподдержка")])  # genuinely new utterance (not a prefix)
    assert handler._control_task is not first  # routing reopened

    handler._control_task.cancel()
    first.cancel()


async def test_control_end_hangs_up_gracefully():
    handler = _make_control_handler()
    await handler._apply_end()
    handler.request_hangup.assert_awaited_once_with(mode=HangupMode.GRACEFUL)


async def test_control_escalate_forwards_to_operator():
    handler = _make_control_handler()
    await handler._apply_escalate()
    handler.tools_executor.execute_transfer.assert_awaited_once_with("+79991112233")


async def test_control_escalate_without_phone_does_not_forward():
    handler = _make_control_handler()
    handler.assistant_config.forward_phone_number = None
    await handler._apply_escalate()
    handler.tools_executor.execute_transfer.assert_not_called()
    handler.update_call_messages.assert_awaited_once()  # surfaces "not configured" instead


async def test_telephony_barge_in_truncates_response_and_clears_carrier():
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call_id = "test-barge"
    handler.state = CallState()
    handler.state.mark_queue.append("responsePart")
    handler.state.response_start_timestamp = 1000
    handler.state.latest_media_timestamp = 1800  # 800 ms delivered
    handler.turn.last_assistant_item = "item_42"
    handler.provider_ws = AsyncMock()
    handler.websocket = SimpleNamespace()
    handler.telephony = SimpleNamespace(send_clear=AsyncMock())

    await handler.handle_speech_started_event()

    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    truncate = next((m for m in sent if m.get("type") == "conversation.item.truncate"), None)
    assert truncate is not None and truncate["item_id"] == "item_42"
    assert truncate["audio_end_ms"] == 800  # latest_media - response_start
    handler.telephony.send_clear.assert_awaited_once_with(handler.websocket)  # carrier buffer flushed
    assert not handler.state.mark_queue and handler.turn.last_assistant_item is None  # reset
    assert handler.turn.discarded_item_id == "item_42"  # drop its tail until the next response


async def test_telephony_barge_in_arms_discard_when_mark_queue_drained():
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call_id = "test-barge-drained"
    handler.state = CallState()
    handler.turn.last_assistant_item = "item_7"  # active response...
    handler.state.response_start_timestamp = 1000
    handler.state.latest_media_timestamp = 1500  # ...but mark_queue left EMPTY (all marks echoed back)
    handler.provider_ws = AsyncMock()
    handler.websocket = SimpleNamespace()
    handler.telephony = SimpleNamespace(send_clear=AsyncMock())

    await handler.handle_speech_started_event()

    assert handler.turn.discarded_item_id == "item_7"  # armed despite the drained queue (old code skipped this)
    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    truncate = next((m for m in sent if m.get("type") == "conversation.item.truncate"), None)
    assert truncate is not None and truncate["item_id"] == "item_7"
    handler.telephony.send_clear.assert_awaited_once_with(handler.websocket)
    assert handler.turn.last_assistant_item is None


async def test_telephony_drops_interrupted_response_audio():
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call_id = "test-barge"
    handler.state = CallState()
    handler.turn.discarded_item_id = "item_42"  # a prior barge-in marked item_42 for dropping
    handler.hangup_state = HangupState()
    handler.websocket = SimpleNamespace()
    handler.telephony = SimpleNamespace(send_audio=AsyncMock(return_value=True))
    handler.recorder = None
    handler.live_manager = None
    handler.send_mark = AsyncMock()
    audio = base64.b64encode(b"\xff" * 160).decode()  # valid μ-law frame

    # item_42's tail keeps arriving → dropped (never reaches the carrier).
    await handler.handle_audio_delta({"delta": audio, "item_id": "item_42"})
    handler.telephony.send_audio.assert_not_called()

    # A genuinely new response (item_99) → forwarding resumes, discard cleared.
    await handler.handle_audio_delta({"delta": audio, "item_id": "item_99"})
    handler.telephony.send_audio.assert_awaited_once()
    assert handler.turn.discarded_item_id is None


async def test_new_response_recovers_stuck_user_speaking_telephony():
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call_id = "test-stale-speaking"
    handler.state = CallState()
    handler.state.speech.user_speaking = True  # speech_stopped never arrived
    handler.hangup_state = HangupState()
    handler.websocket = SimpleNamespace()
    handler.telephony = SimpleNamespace(send_audio=AsyncMock(return_value=True))
    handler.recorder = None
    handler.live_manager = None
    handler.send_mark = AsyncMock()
    audio = base64.b64encode(b"\xff" * 160).decode()

    await handler.handle_audio_delta({"delta": audio, "item_id": "item_new"})

    assert handler.state.speech.user_speaking is False


def _make_lifecycle_handler(silence_timeout_seconds: float = 10, max_duration_seconds: float = 300):
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call_id = "test-lifecycle"
    handler.state = CallState()
    handler.hangup_state = HangupState()
    handler.tasks = TaskState()
    handler.assistant_config = SimpleNamespace(
        silence_timeout_seconds=silence_timeout_seconds,
        max_duration_seconds=max_duration_seconds,
        teammates=[],
    )
    handler.call = SimpleNamespace(call_sid="CA_test")
    handler.telephony_control = AsyncMock()
    handler.provider_ws = AsyncMock()
    handler.websocket = AsyncMock()
    handler.update_call_messages = AsyncMock()
    handler.lifecycle_manager = CallLifecycleManager(handler)
    return handler


async def test_silence_monitor_ends_call_on_timeout(monkeypatch):
    handler = _make_lifecycle_handler(silence_timeout_seconds=10)
    handler.request_hangup = AsyncMock()
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    async def fake_sleep(_seconds):
        clock[0] += 100  # jump past the 10s timeout on the first check

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    assert handler.hangup_state.silence_timeout is True
    handler.request_hangup.assert_awaited_once_with(mode=HangupMode.IMMEDIATE)


async def test_silence_monitor_disabled_returns_immediately():
    handler = _make_lifecycle_handler(silence_timeout_seconds=0)
    handler.request_hangup = AsyncMock()

    await handler._silence_monitor_loop()

    handler.request_hangup.assert_not_called()


async def test_silence_monitor_skips_when_closing(monkeypatch):
    handler = _make_lifecycle_handler(silence_timeout_seconds=10)
    handler.hangup_state.closing = True
    handler.request_hangup = AsyncMock()
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    async def fake_sleep(_seconds):
        clock[0] += 100

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._silence_monitor_loop()

    handler.request_hangup.assert_not_called()
    assert handler.hangup_state.silence_timeout is False


async def test_request_hangup_grace_not_cut_by_concurrent_hangup():
    handler = _make_lifecycle_handler()
    handler.lifecycle_manager.request_hangup = AsyncMock()

    grace_entered = asyncio.Event()
    release_grace = asyncio.Event()

    async def fake_grace():
        grace_entered.set()
        await release_grace.wait()

    handler._wait_for_end_call_grace = fake_grace

    graceful = asyncio.create_task(handler.request_hangup(mode=HangupMode.GRACEFUL))
    await grace_entered.wait()
    assert handler.hangup_state.closing is True  # flag set BEFORE the grace

    await handler.request_hangup(mode=HangupMode.IMMEDIATE)  # concurrent hangup during the grace
    handler.lifecycle_manager.request_hangup.assert_not_called()  # did not cut the goodbye short

    release_grace.set()
    await graceful
    handler.lifecycle_manager.request_hangup.assert_awaited_once()  # only the graceful one terminates


async def test_end_call_grace_waits_min_grace(monkeypatch):
    handler = _make_lifecycle_handler()
    handler.state.speech.user_speaking = False
    handler.state.speech.last_speech_end_monotonic = 0  # nobody spoke recently
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    async def fake_sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._wait_for_end_call_grace()

    assert clock[0] >= TIMEOUTS.END_CALL_MIN_GRACE
    assert clock[0] < TIMEOUTS.END_CALL_MAX_WAIT  # returned at min grace, didn't wait out the cap


async def test_end_call_grace_caps_when_user_keeps_speaking(monkeypatch):
    handler = _make_lifecycle_handler()
    handler.state.speech.user_speaking = True  # never stops → must cap at MAX_WAIT
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    async def fake_sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr("asyncio.sleep", fake_sleep)

    await handler._wait_for_end_call_grace()

    assert clock[0] >= TIMEOUTS.END_CALL_MAX_WAIT


def test_user_recently_spoke_branches(monkeypatch):
    handler = _make_lifecycle_handler()
    clock = [1000.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])

    handler.state.speech.user_speaking = True
    assert handler._user_recently_spoke() is True

    handler.state.speech.user_speaking = False
    handler.state.speech.last_speech_end_monotonic = 0
    assert handler._user_recently_spoke() is False  # never spoke

    handler.state.speech.last_speech_end_monotonic = clock[0] - 0.1
    assert handler._user_recently_spoke() is True  # just stopped → still in grace

    handler.state.speech.last_speech_end_monotonic = clock[0] - 999
    assert handler._user_recently_spoke() is False  # long ago


async def test_enforce_max_call_length_terminates_and_finalizes(monkeypatch):
    handler = _make_lifecycle_handler(max_duration_seconds=300)
    handler.finalize_call_once = AsyncMock()
    handler.lifecycle_manager.terminate_call = AsyncMock(return_value=True)
    handler.lifecycle_manager.close_connections = AsyncMock()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())  # don't wait out the cap

    await handler.lifecycle_manager.enforce_max_call_length()

    handler.lifecycle_manager.terminate_call.assert_awaited_once()
    handler.finalize_call_once.assert_awaited_once()


async def test_enforce_max_call_length_skips_when_already_finalized(monkeypatch):
    handler = _make_lifecycle_handler(max_duration_seconds=300)
    handler.state.finalized = True
    handler.finalize_call_once = AsyncMock()
    handler.lifecycle_manager.terminate_call = AsyncMock(return_value=True)
    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    await handler.lifecycle_manager.enforce_max_call_length()

    handler.lifecycle_manager.terminate_call.assert_not_called()


async def test_receive_from_provider_finalizes_on_stream_error():
    handler = _make_lifecycle_handler()
    handler.provider = ModelProviderEnum.YANDEX
    handler.finalize_call_once = AsyncMock()
    handler.openai_dispatcher = OpenAIEventDispatcher()
    handler._setup_event_handlers()

    class _BoomTape:
        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            raise RuntimeError("provider stream died")
            yield  # unreachable; makes this an async generator

    await handler.receive_from_provider(_BoomTape())

    handler.finalize_call_once.assert_awaited_once()  # a mid-stream crash must finalize the call


async def test_lifecycle_request_hangup_marks_state_and_spawns_playback():
    handler = _make_lifecycle_handler()
    handler.lifecycle_manager.wait_for_playback_then_hangup = AsyncMock()

    await handler.lifecycle_manager.request_hangup()

    assert handler.hangup_state.requested is True
    assert handler.hangup_state.attempts == 1
    assert handler.tasks.hangup_playback is not None
    await handler.tasks.hangup_playback  # let the (mocked) playback task finish


async def test_lifecycle_request_hangup_is_idempotent():
    handler = _make_lifecycle_handler()
    handler.hangup_state.requested = True
    handler.lifecycle_manager.wait_for_playback_then_hangup = AsyncMock()

    await handler.lifecycle_manager.request_hangup()

    handler.lifecycle_manager.wait_for_playback_then_hangup.assert_not_called()


async def test_wait_for_playback_terminates_and_finalizes():
    handler = _make_lifecycle_handler()
    lm = handler.lifecycle_manager
    lm.terminate_call = AsyncMock(return_value=True)
    lm.close_connections = AsyncMock()
    handler.finalize_call_once = AsyncMock()

    await lm.wait_for_playback_then_hangup()

    lm.terminate_call.assert_awaited_once()
    lm.close_connections.assert_awaited_once()
    handler.finalize_call_once.assert_awaited_once()


async def test_wait_for_playback_retries_on_termination_failure(monkeypatch):
    handler = _make_lifecycle_handler()
    lm = handler.lifecycle_manager
    lm.terminate_call = AsyncMock(return_value=False)
    handler.hangup_state.attempts = 0  # below the cap → must retry
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    lm.request_hangup = AsyncMock()  # spy on the retry

    await lm.wait_for_playback_then_hangup()

    lm.request_hangup.assert_awaited_once()  # retried
    assert handler.hangup_state.requested is False  # reset so the retry can re-arm


async def test_wait_for_playback_stops_retrying_at_max_attempts(monkeypatch):
    handler = _make_lifecycle_handler()
    lm = handler.lifecycle_manager
    lm.terminate_call = AsyncMock(return_value=False)
    lm.close_connections = AsyncMock()
    handler.finalize_call_once = AsyncMock()
    handler.hangup_state.attempts = handler.hangup_state.max_attempts  # already at cap
    monkeypatch.setattr("asyncio.sleep", AsyncMock())
    lm.request_hangup = AsyncMock()  # must NOT be called again

    await lm.wait_for_playback_then_hangup()

    lm.request_hangup.assert_not_called()  # no infinite retry loop
    lm.close_connections.assert_awaited_once()
    handler.finalize_call_once.assert_awaited_once()


async def test_terminate_call_without_call_sid_returns_false():
    handler = _make_lifecycle_handler()
    handler.call.call_sid = None

    assert await handler.lifecycle_manager.terminate_call() is False


async def test_terminate_call_success_invokes_carrier():
    handler = _make_lifecycle_handler()
    handler.call.call_sid = "CA1"
    handler.telephony_control.terminate_call = AsyncMock(return_value=True)

    assert await handler.lifecycle_manager.terminate_call() is True
    handler.telephony_control.terminate_call.assert_awaited_once_with("CA1")


async def test_terminate_call_failure_records_error():
    handler = _make_lifecycle_handler()
    handler.call.call_sid = "CA1"
    handler.telephony_control.terminate_call = AsyncMock(return_value=False)

    assert await handler.lifecycle_manager.terminate_call() is False
    assert handler.update_call_messages.await_count >= 1  # surfaces a termination-error message


async def test_close_connections_closes_both_sockets():
    handler = _make_lifecycle_handler()

    await handler.lifecycle_manager.close_connections()

    handler.provider_ws.close.assert_awaited_once()
    handler.websocket.close.assert_awaited_once()


async def test_master_failsafe_terminates_when_call_still_active(monkeypatch):
    handler = _make_lifecycle_handler()
    lm = handler.lifecycle_manager
    lm.terminate_call = AsyncMock(return_value=True)
    lm.close_connections = AsyncMock()
    handler.finalize_call_once = AsyncMock()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    await lm.master_failsafe_termination(60)

    lm.terminate_call.assert_awaited_once()
    handler.finalize_call_once.assert_awaited_once()


async def test_master_failsafe_skips_when_already_finalized(monkeypatch):
    handler = _make_lifecycle_handler()
    handler.state.finalized = True
    lm = handler.lifecycle_manager
    lm.terminate_call = AsyncMock()
    monkeypatch.setattr("asyncio.sleep", AsyncMock())

    await lm.master_failsafe_termination(60)

    lm.terminate_call.assert_not_called()


async def test_finalize_call_with_error_is_idempotent():
    handler = _make_lifecycle_handler()
    handler.state.finalized = True
    handler.call = SimpleNamespace(status="active")  # would be set to ERROR if not guarded

    await handler.finalize_call_with_error("boom")

    assert handler.call.status == "active"  # returned early — no double-finalize


async def test_finalize_with_error_saves_recording_and_runs_fraud(monkeypatch):
    handler = _make_lifecycle_handler()
    handler.call = SimpleNamespace(
        id=uuid4(),
        workspace_id=None,  # skips billing/debit/event branches → isolates the recording+fraud additions
        assistant_id=uuid4(),
        status=None,
        error=None,
        started_at=None,
        ended_at=None,
        end_call_reason=None,
        duration=0,
        billed_cost=0,
        cost_details=None,
    )
    handler.state.call_start_time = utcnow()
    handler.tokens = TokenUsage()
    handler.recorder = None
    handler._save_recording = AsyncMock()
    handler._record_realtime_cost = AsyncMock()
    handler._end_call_session = AsyncMock()

    @contextlib.asynccontextmanager
    async def _noop_db():
        yield AsyncMock()

    monkeypatch.setattr("src.handlers.call.db_context", _noop_db)
    monkeypatch.setattr("src.handlers.call.calculate_call_billing", AsyncMock(return_value=0))
    fraud_kiq = AsyncMock()
    monkeypatch.setattr("src.handlers.call.detect_fraud_task", SimpleNamespace(kiq=fraud_kiq))

    await handler.finalize_call_with_error("boom")

    handler._save_recording.assert_awaited_once()
    fraud_kiq.assert_awaited_once_with(str(handler.call.id))


async def test_silence_timer_resets_only_for_forwarded_audio(monkeypatch):
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.call_id = "silence-reset"
    handler.state = CallState()
    handler.hangup_state = HangupState()
    handler.recorder = None
    handler.live_manager = None
    handler.provider_ws = AsyncMock()
    handler.websocket = AsyncMock()
    handler.telephony = SimpleNamespace(
        stream_id="MZ",
        send_audio=AsyncMock(return_value=True),
        send_mark=AsyncMock(return_value=True),
    )
    audio = base64.b64encode(b"\xff" * 160).decode()
    monkeypatch.setattr("time.monotonic", lambda: 1000.0)

    # Discarded tail → dropped before send; timer stays put.
    handler.turn.discarded_item_id = "item_X"
    handler.state.speech.last_activity_monotonic = 500.0
    await handler.handle_audio_delta({"delta": audio, "item_id": "item_X"})
    assert handler.state.speech.last_activity_monotonic == 500.0
    handler.telephony.send_audio.assert_not_called()

    # Forwarded audio → timer advances to now.
    await handler.handle_audio_delta({"delta": audio, "item_id": "item_NEW"})
    assert handler.state.speech.last_activity_monotonic == 1000.0
    handler.telephony.send_audio.assert_awaited_once()


async def test_update_call_messages_collapses_growing_prefix(create_call, db_session, monkeypatch):
    monkeypatch.setattr("src.handlers.call.publish_workspace_event", AsyncMock())
    call = await create_call()
    await db_session.commit()
    handler = object.__new__(CallWebSocketHandler)
    handler.turn = TurnEngine()
    handler.state = CallState()
    handler.call = call

    for t in ["привет", "привет я не знаю", "привет я не знаю о чём"]:
        await handler.update_call_messages(MessageBuilder.caller_message(t))

    in_memory = [m for m in handler.state.messages if m.speaker == SpeakerEnum.CALLER]
    assert len(in_memory) == 1 and in_memory[0].content == "привет я не знаю о чём"
    rows = (
        (
            await db_session.execute(
                select(Message).where(
                    Message.call_id == call.id,
                    Message.speaker == SpeakerEnum.CALLER,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1 and rows[0].content == "привет я не знаю о чём"
