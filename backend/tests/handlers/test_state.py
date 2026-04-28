import asyncio

import pytest

from src.ai.models import get_realtime_pricing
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


def test_token_usage_calculate_cost():
    usage = TokenUsage(input_text=1000, input_audio=5000, output_text=800, output_audio=4000)

    text_cost, audio_cost, total_cost = usage.calculate_cost("gpt-realtime-1.5")

    assert total_cost == text_cost + audio_cost
    assert total_cost >= 0


def test_token_usage_calculate_cost_cached_tokens_not_double_counted():
    # input_text=1000 total, of which 600 are cached.
    usage = TokenUsage(
        input_text=1000,
        cached_input_text=600,
        input_audio=5000,
        cached_input_audio=2000,
        output_text=800,
        output_audio=4000,
    )

    text_cost, audio_cost, total_cost = usage.calculate_cost("gpt-realtime-1.5")

    # gpt-realtime-1.5 pricing: INPUT_TEXT=4.0, CACHED_INPUT_TEXT=0.40, OUTPUT_TEXT=16.0
    # Non-cached text = 1000-600 = 400, cached text = 600
    # text_cost = (400*4.0 + 600*0.40 + 800*16.0) / 1_000_000
    expected_text = (400 * 4.0 + 600 * 0.40 + 800 * 16.0) / 1_000_000

    # INPUT_AUDIO=32.0, CACHED_INPUT_AUDIO=0.40, OUTPUT_AUDIO=64.0
    # Non-cached audio = 5000-2000 = 3000, cached audio = 2000
    expected_audio = (3000 * 32.0 + 2000 * 0.40 + 4000 * 64.0) / 1_000_000

    assert text_cost == pytest.approx(expected_text)
    assert audio_cost == pytest.approx(expected_audio)
    assert total_cost == pytest.approx(expected_text + expected_audio)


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


def test_token_usage_calculate_cost_model_specific():
    usage = TokenUsage(input_text=1000, input_audio=5000, output_text=800, output_audio=4000)

    # Test OpenAI gpt-realtime-1.5 (most expensive for audio).
    text_cost_openai, audio_cost_openai, total_cost_openai = usage.calculate_cost("gpt-realtime-1.5")

    # Test Gemini 3.1 Flash Live (cheaper).
    text_cost_gemini, audio_cost_gemini, total_cost_gemini = usage.calculate_cost("gemini-3.1-flash-live-preview")

    # Basic assertions.
    assert total_cost_openai == text_cost_openai + audio_cost_openai
    assert total_cost_gemini == text_cost_gemini + audio_cost_gemini

    # Gemini and Nova should be cheaper than OpenAI for audio-heavy workloads.
    assert total_cost_gemini < total_cost_openai


def test_token_usage_calculate_cost_unknown_model():
    usage = TokenUsage(input_text=1000, input_audio=5000, output_text=800, output_audio=4000)

    with pytest.raises(KeyError) as exc_info:
        usage.calculate_cost("unknown-model")

    assert "unknown-model" in str(exc_info.value)


def test_token_usage_cached_exceeds_total():
    usage = TokenUsage(
        input_text=100,
        cached_input_text=200,  # exceeds input_text
        input_audio=100,
        cached_input_audio=300,  # exceeds input_audio
        output_text=50,
        output_audio=50,
    )
    text_cost, audio_cost, _total_cost = usage.calculate_cost("gpt-realtime-1.5")

    # Document current behavior: negative non_cached reduces cost.
    pricing = get_realtime_pricing("gpt-realtime-1.5")
    expected_text = (
        (-100 * pricing.INPUT_TEXT_PER_M) + (200 * pricing.CACHED_INPUT_TEXT_PER_M) + (50 * pricing.OUTPUT_TEXT_PER_M)
    ) / 1_000_000
    expected_audio = (
        (-200 * pricing.INPUT_AUDIO_PER_M)
        + (300 * pricing.CACHED_INPUT_AUDIO_PER_M)
        + (50 * pricing.OUTPUT_AUDIO_PER_M)
    ) / 1_000_000

    assert text_cost == pytest.approx(expected_text)
    assert audio_cost == pytest.approx(expected_audio)


def test_token_usage_chat_only_model_raises():
    usage = TokenUsage(input_text=100, output_text=50)
    with pytest.raises(KeyError, match="no realtime pricing"):
        usage.calculate_cost("gpt-4o")


def test_token_usage_large_token_counts():
    usage = TokenUsage(
        input_text=10**12,
        input_audio=10**12,
        output_text=10**12,
        output_audio=10**12,
    )
    _text_cost, _audio_cost, total_cost = usage.calculate_cost("gpt-realtime-1.5")

    assert total_cost > 0
    assert isinstance(total_cost, float)
    # With 10^12 tokens at ~4-64 per M, cost should be in millions.
    assert total_cost > 1_000_000


def test_token_usage_to_dict():
    usage = TokenUsage(input_text=100, input_audio=500, output_text=80, output_audio=400)

    result = usage.to_dict()

    assert result["input_text"] == 100
    assert result["input_audio"] == 500
    assert "cached_input_text" in result
