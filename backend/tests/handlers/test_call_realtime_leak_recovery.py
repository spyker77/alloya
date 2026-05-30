from types import SimpleNamespace
from unittest.mock import AsyncMock

import orjson

from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.state import CallState


def _make_handler() -> CallWebSocketHandler:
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
    handler = _make_handler()
    for delta in ["Соединяю вас", " со специалистом.", "\n\n", '{"target":', '"Эмма"}']:
        await handler._handle_output_text_delta_event({"delta": delta})
    assert handler.state.leak_guard.suppress_audio is True

    # Audio arriving after the leak is detected must not be forwarded to the caller.
    await handler._handle_audio_delta_event({"delta": "base64audio"})
    handler.handle_audio_delta.assert_not_called()


async def test_clean_text_does_not_gate_audio():
    handler = _make_handler()
    await handler._handle_output_text_delta_event({"delta": "Здравствуйте! Чем помочь?"})
    assert handler.state.leak_guard.suppress_audio is False

    await handler._handle_audio_delta_event({"delta": "base64audio"})
    handler.handle_audio_delta.assert_called_once()


async def test_response_done_recovers_leaked_transfer_and_strips_transcript():
    handler = _make_handler()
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
    handler = _make_handler()
    response = {
        "response": {
            "output": [
                {"type": "function_call", "name": "transfer_to_assistant", "call_id": "c1", "arguments": "{}"},
            ]
        }
    }
    await handler.handle_response_done(response)
    handler.handle_tool_call.assert_called_once()
