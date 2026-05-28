import asyncio

import pytest

from src.ai.models import Unit, price_usage, serialize_units
from src.handlers.call_helpers.state import CallState, HangupState, TaskState, TokenUsage
from src.utils.time_utils import utcnow


def test_call_state_default_values():
    state = CallState()

    assert state.latest_media_timestamp == 0
    assert state.finalized is False
    assert state.messages == []


def test_call_state_mutation():
    state = CallState()
    now = utcnow()

    state.latest_media_timestamp = 1000
    state.finalized = True
    state.call_start_time = now

    assert state.latest_media_timestamp == 1000
    assert state.finalized is True
    assert state.call_start_time == now


def test_hangup_state_retry_logic():
    state = HangupState(max_attempts=3)

    assert state.can_retry() is True

    state.increment_attempts()
    state.increment_attempts()
    assert state.attempts == 2
    assert state.can_retry() is True

    state.increment_attempts()
    assert state.can_retry() is False


def test_hangup_state_reset():
    state = HangupState()
    state.requested = True

    state.reset_for_retry()

    assert state.requested is False


def test_task_state_cancel_all_with_no_tasks():
    state = TaskState()
    state.cancel_all()  # should not raise


async def test_task_state_cancel_all_with_active_tasks():
    async def dummy_task():
        await asyncio.sleep(100)

    state = TaskState()
    state.master_failsafe = asyncio.create_task(dummy_task())
    state.call_timeout = asyncio.create_task(dummy_task())

    state.cancel_all()
    await asyncio.sleep(0.01)

    assert state.master_failsafe.cancelled() or state.master_failsafe.done()
    assert state.call_timeout.cancelled() or state.call_timeout.done()


async def test_task_state_cancel_all_includes_whisper_listener():
    async def dummy_task():
        await asyncio.sleep(100)

    state = TaskState()
    state.whisper_listener = asyncio.create_task(dummy_task())

    state.cancel_all()
    await asyncio.sleep(0.01)

    assert state.whisper_listener.cancelled() or state.whisper_listener.done()


def test_token_usage_defaults():
    usage = TokenUsage()

    assert usage.input_text == 0
    assert usage.input_audio == 0
    assert usage.output_text == 0


@pytest.mark.parametrize("empty_input", [{}, None])
def test_token_usage_update_from_empty_response(empty_input):
    usage = TokenUsage()
    usage.update_from_openai(empty_input)

    assert usage.input_text == 0


def test_token_usage_update_accumulates():
    usage = TokenUsage()

    usage.update_from_openai({"input_token_details": {"text_tokens": 100, "audio_tokens": 500}})
    usage.update_from_openai({"input_token_details": {"text_tokens": 50, "audio_tokens": 200}})

    assert usage.input_text == 150
    assert usage.input_audio == 700


def test_token_usage_update_with_cached_tokens():
    usage = TokenUsage()

    usage.update_from_openai(
        {
            "input_token_details": {
                "text_tokens": 100,
                "cached_tokens_details": {"text_tokens": 20, "audio_tokens": 50},
            },
            "output_token_details": {"text_tokens": 80, "audio_tokens": 400},
        }
    )

    assert usage.cached_input_text == 20
    assert usage.cached_input_audio == 50
    assert usage.output_text == 80
    assert usage.output_audio == 400
    assert usage.input_text == 100
    assert usage.to_units()[Unit.INPUT_TEXT_TOKEN] == 80  # non-cached


def test_update_from_openai_yandex_exclusive_cache():
    usage = TokenUsage()
    usage.update_from_openai(
        {
            "input_token_details": {"text_tokens": 33, "cached_tokens_details": {"text_tokens": 1168}},
            "output_token_details": {"text_tokens": 11, "audio_tokens": 5},
        },
        cached_inclusive=False,
    )

    assert usage.input_text == 1201  # 33 + 1168
    assert usage.cached_input_text == 1168
    units = usage.to_units()
    assert units[Unit.INPUT_TEXT_TOKEN] == 33  # non-cached, priced at full rate
    assert units[Unit.CACHED_INPUT_TEXT_TOKEN] == 1168


def test_to_units_splits_cached_portion():
    usage = TokenUsage(
        input_text=1000,
        cached_input_text=600,
        input_audio=5000,
        cached_input_audio=2000,
        output_text=800,
        output_audio=4000,
    )
    units = usage.to_units()

    assert units[Unit.INPUT_TEXT_TOKEN] == 400  # 1000 - 600
    assert units[Unit.CACHED_INPUT_TEXT_TOKEN] == 600
    assert units[Unit.INPUT_AUDIO_TOKEN] == 3000  # 5000 - 2000
    assert units[Unit.CACHED_INPUT_AUDIO_TOKEN] == 2000
    assert units[Unit.OUTPUT_TEXT_TOKEN] == 800
    assert units[Unit.OUTPUT_AUDIO_TOKEN] == 4000


def test_to_units_priced_by_openai_matches_legacy_formula():
    usage = TokenUsage(
        input_text=1000,
        cached_input_text=600,
        input_audio=5000,
        cached_input_audio=2000,
        output_text=800,
        output_audio=4000,
    )
    cost = price_usage("gpt-realtime-1.5", usage.to_units())

    expected_text = (400 * 4.0 + 600 * 0.40 + 800 * 16.0) / 1_000_000
    expected_audio = (3000 * 32.0 + 2000 * 0.40 + 4000 * 64.0) / 1_000_000
    assert cost == pytest.approx(expected_text + expected_audio)


def test_to_units_carries_audio_seconds():
    usage = TokenUsage()
    usage.add_input_audio(24000 * 2 * 10, 24000)  # 10s of input audio
    usage.add_output_audio(44100 * 2 * 4, 44100)  # 4s of output audio
    units = usage.to_units()

    assert units[Unit.INPUT_AUDIO_SECOND] == pytest.approx(10.0)
    assert units[Unit.OUTPUT_AUDIO_SECOND] == pytest.approx(4.0)


def test_yandex_session_priced_additively_from_to_units():
    usage = TokenUsage(input_text=1000, output_text=500)
    usage.add_input_audio(24000 * 2 * 60, 24000)  # 60s in
    usage.add_output_audio(44100 * 2 * 20, 44100)  # 20s out

    cost = price_usage("speech-realtime-260528", usage.to_units())

    text = (1000 * 0.819672 + 500 * 1.639344) / 1_000_000
    audio = 60.0 * 0.0002163934 + 20.0 * 0.0001663934
    assert cost == pytest.approx(text + audio)


def test_token_usage_update_from_gemini():
    usage = TokenUsage()
    usage.update_from_gemini(
        {
            "promptTokensDetails": [
                {"modality": "TEXT", "tokenCount": 500},
                {"modality": "AUDIO", "tokenCount": 200},
            ],
            "responseTokensDetails": [
                {"modality": "TEXT", "tokenCount": 50},
                {"modality": "AUDIO", "tokenCount": 100},
            ],
        }
    )

    assert usage.input_text == 500
    assert usage.input_audio == 200
    assert usage.output_text == 50
    assert usage.output_audio == 100
    assert usage.cached_input_text == 0
    assert usage.cached_input_audio == 0


def test_token_usage_update_from_gemini_accumulates():
    usage = TokenUsage()
    usage.update_from_gemini({"responseTokensDetails": [{"modality": "AUDIO", "tokenCount": 4}]})
    usage.update_from_gemini({"responseTokensDetails": [{"modality": "AUDIO", "tokenCount": 6}]})

    assert usage.output_audio == 10


def test_token_usage_update_from_gemini_empty():
    usage = TokenUsage()
    usage.update_from_gemini({})
    assert usage.input_text == 0
    assert usage.output_audio == 0


def test_to_units_priced_model_specific():
    usage = TokenUsage(input_text=1000, input_audio=5000, output_text=800, output_audio=4000)

    total_openai = price_usage("gpt-realtime-1.5", usage.to_units())
    total_gemini = price_usage("gemini-3.1-flash-live-preview", usage.to_units())

    # Gemini is cheaper than OpenAI for audio-heavy workloads.
    assert total_gemini < total_openai


def test_price_usage_unknown_model_raises_from_to_units():
    usage = TokenUsage(input_text=1000, output_text=800)
    with pytest.raises(KeyError, match="unknown-model"):
        price_usage("unknown-model", usage.to_units())


def test_chat_only_model_prices_only_text_units():
    # A non-realtime model has no audio rates → audio facts cost nothing (no crash).
    usage = TokenUsage(input_text=100, input_audio=500, output_text=50, output_audio=400)
    cost = price_usage("gpt-4o", usage.to_units())
    assert cost == pytest.approx((100 * 2.50 + 50 * 10.0) / 1_000_000)


def test_to_units_large_token_counts():
    usage = TokenUsage(
        input_text=10**12,
        input_audio=10**12,
        output_text=10**12,
        output_audio=10**12,
    )
    total = price_usage("gpt-realtime-1.5", usage.to_units())

    assert isinstance(total, float)
    assert total > 1_000_000


def test_serialize_units_drops_zeros_and_keys_by_unit_value():
    usage = TokenUsage(input_text=100, output_text=80, output_audio=400)
    usage.add_input_audio(24000 * 2 * 3, 24000)  # 3s

    serialized = serialize_units(usage.to_units())

    assert serialized["input_text_token"] == 100
    assert serialized["output_text_token"] == 80
    assert serialized["output_audio_token"] == 400
    assert serialized["input_audio_second"] == pytest.approx(3.0)
    # Zero line items are omitted.
    assert "cached_input_text_token" not in serialized
    assert "output_audio_second" not in serialized


def test_to_units_floors_cached_exceeding_total():
    usage = TokenUsage(input_text=100, cached_input_text=200, input_audio=50, cached_input_audio=300)
    units = usage.to_units()

    assert units[Unit.INPUT_TEXT_TOKEN] == 0
    assert units[Unit.CACHED_INPUT_TEXT_TOKEN] == 200
    assert units[Unit.INPUT_AUDIO_TOKEN] == 0
    assert price_usage("gpt-realtime-1.5", units) >= 0
