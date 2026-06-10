from types import SimpleNamespace
from unittest.mock import AsyncMock

import orjson
from sqlalchemy import select

from src.ai.models import price_usage
from src.enums.assistant import ModelProviderEnum
from src.enums.billing import CostCategoryEnum
from src.handlers.web_call import WebCallHandler, WebCallState
from src.models.cost_event import CostEvent

# Mirrors TEST_USD_TO_RUB seeded into Redis by the autouse _seed_fx_rate fixture in conftest.
USD_TO_RUB = 77.0

_YANDEX_MODEL = "speech-realtime-260528"
_YANDEX_FIRST_TURN = {
    "input_token_details": {"cached_tokens_details": {"text_tokens": 0}, "text_tokens": 1185},
    "output_token_details": {"audio_tokens": 3, "text_tokens": 7},
}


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


async def test_web_call_records_session_cost(test_user, db_session):
    # Voice playground path: workspace-scoped (no call_id), booked under PLAYGROUND like chat playground.
    handler = object.__new__(WebCallHandler)
    handler.assistant_config = SimpleNamespace(workspace_id=test_user.workspace_id, llm_model=_YANDEX_MODEL)
    handler.state = WebCallState(session_id="sess-test")
    handler.state.tokens.update_from_openai(_YANDEX_FIRST_TURN, cached_inclusive=False)
    handler.state.tokens.add_output_audio(44100 * 2 * 5, 44100)  # 5s out

    expected_usd = price_usage(_YANDEX_MODEL, handler.state.tokens.to_units())
    await handler._record_session_cost()

    result = await db_session.execute(
        select(CostEvent).where(
            CostEvent.workspace_id == test_user.workspace_id,
            CostEvent.category == CostCategoryEnum.PLAYGROUND,
        )
    )
    event = result.scalar_one()
    assert event.call_id is None  # playground sessions aren't tied to a call record
    assert event.detail["session_type"] == "web_call_playground"
    assert event.amount_minor == round(expected_usd * USD_TO_RUB * 100)
    assert event.detail["usage"]["input_text_token"] == 1185
