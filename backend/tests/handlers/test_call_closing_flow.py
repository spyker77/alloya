from types import SimpleNamespace
from unittest.mock import AsyncMock

import orjson

from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.state import CallState, ClosingKind, HangupState, PendingClosing
from src.handlers.call_helpers.tools import CallToolsExecutor


def _make_handler() -> CallWebSocketHandler:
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
    handler = _make_handler()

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
    handler = _make_handler()
    handler.tools_executor.execute_transfer = AsyncMock()

    await handler.handle_response_done(_function_call("transfer_to_human"))
    handler.tools_executor.execute_transfer.assert_not_called()
    assert handler.state.pending_closing.kind == ClosingKind.TRANSFER
    assert handler.state.pending_closing.phone == "+79991112233"

    await handler.handle_response_done({"response": {"output": []}})
    handler.tools_executor.execute_transfer.assert_called_once_with("+79991112233")
    assert handler.state.pending_closing is None


async def test_arm_closing_is_idempotent_while_pending():
    handler = _make_handler()
    await handler.arm_closing("прощание", PendingClosing(kind=ClosingKind.HANGUP))
    first_send_count = handler.provider_ws.send.call_count
    # A second end_call (e.g. model re-calls it) must not re-arm or push another farewell.
    await handler.arm_closing("прощание снова", PendingClosing(kind=ClosingKind.HANGUP))
    assert handler.provider_ws.send.call_count == first_send_count


async def test_arm_closing_skipped_when_hangup_already_requested():
    handler = _make_handler()
    handler.hangup_state.requested = True
    await handler.arm_closing("прощание", PendingClosing(kind=ClosingKind.HANGUP))
    assert handler.state.pending_closing is None
    handler.provider_ws.send.assert_not_called()
