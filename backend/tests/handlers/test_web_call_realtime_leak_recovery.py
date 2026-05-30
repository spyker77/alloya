from unittest.mock import AsyncMock

import orjson

from src.enums.assistant import ModelProviderEnum
from src.handlers.web_call import WebCallHandler, WebCallState


def _make_handler() -> WebCallHandler:
    handler = object.__new__(WebCallHandler)
    handler.session_id = "leak-web"
    handler.state = WebCallState(session_id="leak-web")
    handler.tool_names = frozenset({"transfer_to_assistant", "end_call"})
    handler.provider = ModelProviderEnum.OPENAI  # skip Yandex per-second audio billing branch
    handler.send_to_browser = AsyncMock()
    handler._handle_tool_call = AsyncMock()
    return handler


async def test_text_leak_gates_audio():
    handler = _make_handler()
    for delta in ["Соединяю вас", " со специалистом.", "\n\n", '{"target":', '"Эмма"}']:
        await handler._handle_openai_message({"type": "response.output_text.delta", "delta": delta})
    assert handler.state.leak_guard.suppress_audio is True

    await handler._handle_openai_message({"type": "response.audio.delta", "delta": "base64audio"})
    handler.send_to_browser.assert_not_called()  # leaked-turn audio must never reach the browser


async def test_clean_text_does_not_gate_audio():
    handler = _make_handler()
    await handler._handle_openai_message({"type": "response.output_text.delta", "delta": "Здравствуйте! Чем помочь?"})
    assert handler.state.leak_guard.suppress_audio is False

    await handler._handle_openai_message({"type": "response.audio.delta", "delta": "base64audio"})
    handler.send_to_browser.assert_called_once_with({"type": "audio", "audio": "base64audio"})


async def test_response_done_recovers_leaked_transfer_and_strips_transcript():
    handler = _make_handler()
    response = {
        "response": {
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": 'Соединяю вас.\n\n{"target":"Эмма из продаж"}'}],
                }
            ]
        }
    }
    await handler._handle_response_done(response)

    handler._handle_tool_call.assert_called_once()
    dispatched = handler._handle_tool_call.call_args[0][0]
    assert dispatched["name"] == "transfer_to_assistant"
    assert orjson.loads(dispatched["arguments"]) == {"target": "Эмма из продаж"}

    transcripts = [c.args[0] for c in handler.send_to_browser.call_args_list if c.args[0].get("type") == "transcript"]
    assert transcripts and transcripts[-1]["text"] == "Соединяю вас."  # leaked JSON stripped
    assert handler.state.leak_guard.suppress_audio is False  # per-turn state reset
    assert handler.state.leak_guard.buffer == ""
