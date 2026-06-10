from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import orjson
from sqlalchemy import select

from src.ai.models import Unit, price_usage
from src.enums.assistant import ModelProviderEnum
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import EndCallReasonEnum
from src.handlers.call import CallWebSocketHandler, _extract_file_citations
from src.handlers.call_helpers.state import (
    CallState,
    ClosingKind,
    HangupMode,
    HangupState,
    PendingClosing,
    TokenUsage,
)
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.models.call import Call
from src.models.cost_event import CostEvent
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


def test_no_annotations_returns_empty_list():
    output = [{"content": [{"type": "output_audio", "transcript": "hi there"}]}]
    assert _extract_file_citations(output) == []


def test_extracts_file_citation_annotations():
    output = [
        {
            "content": [
                {
                    "type": "output_audio",
                    "transcript": "according to the manual",
                    "annotations": [
                        {"type": "file_citation", "file_id": "f_1", "filename": "manual.pdf"},
                    ],
                }
            ]
        }
    ]
    assert _extract_file_citations(output) == [{"file_id": "f_1", "filename": "manual.pdf"}]


def test_deduplicates_by_file_id():
    output = [
        {
            "content": [
                {
                    "type": "output_audio",
                    "transcript": "..",
                    "annotations": [
                        {"type": "file_citation", "file_id": "f_1", "filename": "manual.pdf"},
                        {"type": "file_citation", "file_id": "f_1", "filename": "manual.pdf"},
                        {"type": "file_citation", "file_id": "f_2", "filename": "policy.pdf"},
                    ],
                }
            ]
        }
    ]
    assert _extract_file_citations(output) == [
        {"file_id": "f_1", "filename": "manual.pdf"},
        {"file_id": "f_2", "filename": "policy.pdf"},
    ]


def test_ignores_non_file_citation_annotations():
    output = [
        {
            "content": [
                {
                    "annotations": [
                        {"type": "url_citation", "url": "https://example.com"},
                        {"type": "file_citation", "file_id": "f_1", "filename": "doc.pdf"},
                    ]
                }
            ]
        }
    ]
    assert _extract_file_citations(output) == [{"file_id": "f_1", "filename": "doc.pdf"}]


def test_missing_filename_uses_empty_string():
    output = [{"content": [{"annotations": [{"type": "file_citation", "file_id": "f_x"}]}]}]
    assert _extract_file_citations(output) == [{"file_id": "f_x", "filename": ""}]


def test_missing_file_id_is_dropped():
    output = [{"content": [{"annotations": [{"type": "file_citation", "filename": "ghost.pdf"}]}]}]
    assert _extract_file_citations(output) == []


def test_multiple_output_items_combined():
    output = [
        {"content": [{"annotations": [{"type": "file_citation", "file_id": "f_1", "filename": "a.pdf"}]}]},
        {"content": [{"annotations": [{"type": "file_citation", "file_id": "f_2", "filename": "b.pdf"}]}]},
    ]
    assert _extract_file_citations(output) == [
        {"file_id": "f_1", "filename": "a.pdf"},
        {"file_id": "f_2", "filename": "b.pdf"},
    ]


def _make_closing_handler() -> CallWebSocketHandler:
    # Exercise the deferred-closing wiring without the full websocket/telephony constructor.
    handler = object.__new__(CallWebSocketHandler)
    handler.call_id = "test-closing"
    handler.state = CallState()
    handler.hangup_state = HangupState()
    handler.provider_ws = AsyncMock()
    handler.recorder = None
    handler.call = SimpleNamespace(workspace_id=None, call_variables=None)
    handler.assistant_config = SimpleNamespace(forward_phone_number="+79991112233")
    handler.update_call_messages = AsyncMock()
    handler.update_token_usage = AsyncMock()
    handler.request_hangup = AsyncMock()
    handler.tools_executor = CallToolsExecutor(handler)
    return handler


def _function_call(name: str) -> dict:
    return {"response": {"output": [{"type": "function_call", "name": name, "call_id": "c1", "arguments": "{}"}]}}


async def test_end_call_defers_hangup_until_farewell_turn():
    handler = _make_closing_handler()

    # Turn A: the model emitted a silent end_call. It arms a closing but must NOT hang up yet.
    await handler.handle_response_done(_function_call("end_call"))
    handler.request_hangup.assert_not_called()
    assert handler.state.pending_closing is not None
    assert handler.state.pending_closing.kind == ClosingKind.HANGUP
    # A farewell response.create was pushed for the next turn.
    sent = [orjson.loads(c.args[0]) for c in handler.provider_ws.send.call_args_list]
    assert any(m.get("type") == "response.create" and m.get("response", {}).get("instructions") for m in sent)

    # Turn B: the farewell played; this response.done fires the hangup and clears the closing.
    await handler.handle_response_done({"response": {"output": []}})
    handler.request_hangup.assert_called_once()
    assert handler.state.pending_closing is None


async def test_transfer_to_human_defers_bridge_until_hold_turn():
    handler = _make_closing_handler()
    handler.tools_executor.execute_transfer = AsyncMock()

    await handler.handle_response_done(_function_call("transfer_to_human"))
    handler.tools_executor.execute_transfer.assert_not_called()
    assert handler.state.pending_closing.kind == ClosingKind.TRANSFER
    assert handler.state.pending_closing.phone == "+79991112233"

    await handler.handle_response_done({"response": {"output": []}})
    handler.tools_executor.execute_transfer.assert_called_once_with("+79991112233")
    assert handler.state.pending_closing is None


async def test_arm_closing_is_idempotent_while_pending():
    handler = _make_closing_handler()
    await handler.arm_closing("прощание", PendingClosing(kind=ClosingKind.HANGUP))
    first_send_count = handler.provider_ws.send.call_count
    # A second end_call (e.g. model re-calls it) must not re-arm or push another farewell.
    await handler.arm_closing("прощание снова", PendingClosing(kind=ClosingKind.HANGUP))
    assert handler.provider_ws.send.call_count == first_send_count


async def test_arm_closing_skipped_when_hangup_already_requested():
    handler = _make_closing_handler()
    handler.hangup_state.requested = True
    await handler.arm_closing("прощание", PendingClosing(kind=ClosingKind.HANGUP))
    assert handler.state.pending_closing is None
    handler.provider_ws.send.assert_not_called()


def _make_leak_handler() -> CallWebSocketHandler:
    handler = object.__new__(CallWebSocketHandler)
    handler.call_id = "leak-test"
    handler.state = CallState()
    handler.recorder = None
    handler.call = SimpleNamespace(workspace_id=None, call_variables=None)
    handler.tools_executor = SimpleNamespace(tool_names=frozenset({"transfer_to_assistant", "end_call"}))
    handler.handle_tool_call = AsyncMock()
    handler.handle_audio_delta = AsyncMock()
    handler.update_call_messages = AsyncMock()
    handler.update_token_usage = AsyncMock()
    return handler


async def test_text_leak_gates_audio():
    handler = _make_leak_handler()
    for delta in ["Соединяю вас", " со специалистом.", "\n\n", '{"target":', '"Эмма"}']:
        await handler._handle_output_text_delta_event({"delta": delta})
    assert handler.state.leak_guard.suppress_audio is True

    # Audio arriving after the leak is detected must not be forwarded to the caller.
    await handler._handle_audio_delta_event({"delta": "base64audio"})
    handler.handle_audio_delta.assert_not_called()


async def test_clean_text_does_not_gate_audio():
    handler = _make_leak_handler()
    await handler._handle_output_text_delta_event({"delta": "Здравствуйте! Чем помочь?"})
    assert handler.state.leak_guard.suppress_audio is False

    await handler._handle_audio_delta_event({"delta": "base64audio"})
    handler.handle_audio_delta.assert_called_once()


async def test_response_done_recovers_leaked_transfer_and_strips_transcript():
    handler = _make_leak_handler()
    response = {
        "response": {
            "output": [
                {
                    "type": "message",
                    "content": [
                        {"type": "output_text", "text": 'Соединяю вас.\n\n{"target":"Эмма из продаж"}'},
                    ],
                }
            ]
        }
    }
    await handler.handle_response_done(response)

    handler.handle_tool_call.assert_called_once()
    dispatched = handler.handle_tool_call.call_args[0][0]
    assert dispatched["name"] == "transfer_to_assistant"
    assert orjson.loads(dispatched["arguments"]) == {"target": "Эмма из продаж"}

    # The leaked JSON must not survive into the saved transcript.
    saved = handler.update_call_messages.call_args[0][0]
    assert "{" not in saved.content
    assert saved.content == "Соединяю вас."
    # Per-turn gating state resets for the next turn.
    assert handler.state.leak_guard.suppress_audio is False
    assert handler.state.leak_guard.buffer == ""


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


def _make_error_handler() -> CallWebSocketHandler:
    handler = object.__new__(CallWebSocketHandler)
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
