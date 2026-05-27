from types import SimpleNamespace

from sqlalchemy import select

from src.ai.models import Unit, price_usage
from src.enums.assistant import ModelProviderEnum
from src.enums.billing import CostCategoryEnum
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.state import TokenUsage
from src.handlers.web_call import WebCallHandler, WebCallState
from src.models.cost_event import CostEvent
from src.services.cost_tracking import USD_TO_RUB

_YANDEX_MODEL = "speech-realtime-250923"

# Real Yandex realtime response.done.usage shapes captured from a live web-call run.
_YANDEX_FIRST_TURN = {
    "input_token_details": {"cached_tokens_details": {"text_tokens": 0}, "text_tokens": 1185},
    "output_token_details": {"audio_tokens": 3, "text_tokens": 7},
}
_YANDEX_CACHED_TURN = {
    "input_token_details": {"cached_tokens_details": {"text_tokens": 1168}, "text_tokens": 33},
    "output_token_details": {"audio_tokens": 5, "text_tokens": 11},
}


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
    # The full path: provider-aware usage parsing → to_units → record_cost. Guards the
    # regression where Yandex's text-token cost (the dominant component) was dropped.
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
    # Steady-state turn: system prompt is cached. Non-cached text must survive (not floored
    # to zero by the OpenAI inclusive-cache assumption).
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
    # A call that produced no countable usage records nothing (no spurious zero event).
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
