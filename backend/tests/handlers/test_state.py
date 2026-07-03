import asyncio

import pytest

from src.ai.models import Unit, price_usage, serialize_units
from src.handlers.call_helpers.state import (
    CallState,
    HangupState,
    TaskState,
    TokenUsage,
    TurnLatency,
    TurnLatencyTracker,
)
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


async def test_task_state_cancel_all_skips_current_task():
    state = TaskState()

    async def dummy_task():
        await asyncio.sleep(100)

    other = asyncio.create_task(dummy_task())

    async def runs_cancel_all():
        # Simulate finalize being invoked from within a lifecycle task.
        state.call_timeout = asyncio.current_task()
        state.master_failsafe = other
        state.cancel_all()
        # If cancel_all cancelled us, this await would raise CancelledError.
        await asyncio.sleep(0.01)
        return "completed"

    result = await asyncio.create_task(runs_cancel_all())

    assert result == "completed"  # the running task finished its post-cancel_all work
    assert other.cancelled() or other.done()  # sibling tasks are still cancelled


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


def test_token_usage_update_survives_explicit_nulls():
    usage = TokenUsage()

    usage.update_from_openai(
        {
            "input_token_details": {"text_tokens": 100, "audio_tokens": None, "cached_tokens_details": None},
            "output_token_details": None,
        }
    )

    assert usage.input_text == 100
    assert usage.input_audio == 0
    assert usage.output_audio == 0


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
    cost = price_usage("gpt-realtime-2", usage.to_units())

    expected_text = (400 * 4.0 + 600 * 0.40 + 800 * 24.0) / 1_000_000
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


def test_to_units_priced_model_specific():
    usage = TokenUsage(input_text=1000, input_audio=5000, output_text=800, output_audio=4000)

    total_openai = price_usage("gpt-realtime-2", usage.to_units())
    total_yandex = price_usage("speech-realtime-260528", usage.to_units())

    # Same usage prices differently per model (Yandex bills audio per second, not per token).
    assert total_openai > 0
    assert total_openai != total_yandex


def test_price_usage_unknown_model_raises_from_to_units():
    usage = TokenUsage(input_text=1000, output_text=800)
    with pytest.raises(KeyError, match="unknown-model"):
        price_usage("unknown-model", usage.to_units())


def test_chat_only_model_prices_only_text_units():
    # A non-realtime model has no audio rates → audio facts cost nothing (no crash).
    usage = TokenUsage(input_text=100, input_audio=500, output_text=50, output_audio=400)
    cost = price_usage("gpt-5.4", usage.to_units())
    assert cost == pytest.approx((100 * 2.50 + 50 * 15.0) / 1_000_000)


def test_to_units_large_token_counts():
    usage = TokenUsage(
        input_text=10**12,
        input_audio=10**12,
        output_text=10**12,
        output_audio=10**12,
    )
    total = price_usage("gpt-realtime-2", usage.to_units())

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
    assert price_usage("gpt-realtime-2", units) >= 0


def test_empty_tracker_summary():
    tracker = TurnLatencyTracker()
    summary = tracker.to_summary()

    assert summary["turn_count"] == 0
    assert summary["inference"]["values_ms"] == []
    assert summary["pipeline"]["mean"] == 0.0
    assert summary["vad"]["median"] == 0.0


def test_mark_media_updates_timestamp():
    tracker = TurnLatencyTracker()
    tracker.mark_media_received(100.0)
    assert tracker._last_media_monotonic == 100.0

    tracker.mark_media_received(100.5)
    assert tracker._last_media_monotonic == 100.5


def test_mark_speech_stopped_captures_pending():
    tracker = TurnLatencyTracker()
    tracker.mark_media_received(100.0)
    tracker.mark_speech_stopped(100.2)

    assert tracker._pending_speech_stop == 100.2
    assert tracker._pending_last_media == 100.0


def test_single_turn_measurement():
    tracker = TurnLatencyTracker()

    tracker.mark_media_received(1.000)
    tracker.mark_speech_stopped(1.200)  # VAD fires 200ms after last media
    turn = tracker.mark_first_audio_delta(1.500)  # inference takes 300ms

    assert turn is not None
    assert isinstance(turn, TurnLatency)
    assert turn.turn_index == 0
    assert turn.vad_ms == pytest.approx(200.0, abs=0.1)
    assert turn.inference_ms == pytest.approx(300.0, abs=0.1)
    assert turn.pipeline_ms == pytest.approx(500.0, abs=0.1)


def test_pipeline_equals_vad_plus_inference():
    tracker = TurnLatencyTracker()
    tracker.mark_media_received(10.0)
    tracker.mark_speech_stopped(10.1)
    turn = tracker.mark_first_audio_delta(10.4)

    assert turn.pipeline_ms == pytest.approx(turn.vad_ms + turn.inference_ms, abs=0.2)


def test_audio_delta_without_speech_stop_creates_turn():
    tracker = TurnLatencyTracker()
    tracker.mark_media_received(1.0)
    result = tracker.mark_first_audio_delta(1.5)

    assert result is not None
    assert result.pipeline_ms == 500.0
    assert result.vad_ms == 0.0
    assert result.inference_ms == 500.0


def test_audio_delta_without_any_media_returns_none():
    tracker = TurnLatencyTracker()
    result = tracker.mark_first_audio_delta(1.5)
    assert result is None


def test_no_media_before_speech_stop():
    tracker = TurnLatencyTracker()
    # mark_media_received never called → _last_media_monotonic = None
    tracker.mark_speech_stopped(1.0)
    turn = tracker.mark_first_audio_delta(1.3)

    # No media anchor → no turn.
    assert turn is None


def test_pending_consumed_after_audio_delta():
    tracker = TurnLatencyTracker()
    tracker.mark_media_received(1.0)
    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio_delta(1.4)

    assert tracker._pending_speech_stop is None
    assert tracker._pending_last_media is None


def test_multiple_turns_accumulate():
    tracker = TurnLatencyTracker()

    # Turn 0
    tracker.mark_media_received(1.0)
    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio_delta(1.4)

    # Turn 1
    tracker.mark_media_received(2.0)
    tracker.mark_speech_stopped(2.2)
    tracker.mark_first_audio_delta(2.7)

    assert len(tracker.turns) == 2
    assert tracker.turns[0].turn_index == 0
    assert tracker.turns[1].turn_index == 1


def test_turn_indices_sequential():
    tracker = TurnLatencyTracker()

    for i in range(5):
        base = float(i * 2)
        tracker.mark_media_received(base)
        tracker.mark_speech_stopped(base + 0.1)
        tracker.mark_first_audio_delta(base + 0.3)

    indices = [t.turn_index for t in tracker.turns]
    assert indices == [0, 1, 2, 3, 4]


def test_summary_single_turn():
    tracker = TurnLatencyTracker()
    tracker.mark_media_received(1.0)
    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio_delta(1.4)

    summary = tracker.to_summary()
    assert summary["turn_count"] == 1
    # Single turn: min = max = mean = median.
    inf = summary["inference"]
    assert inf["min"] == inf["max"] == inf["mean"] == inf["median"]


def test_summary_multiple_turns_statistics():
    tracker = TurnLatencyTracker()

    # Turn 0: inference = 200ms.
    tracker.mark_media_received(1.0)
    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio_delta(1.3)

    # Turn 1: inference = 400ms.
    tracker.mark_media_received(2.0)
    tracker.mark_speech_stopped(2.1)
    tracker.mark_first_audio_delta(2.5)

    summary = tracker.to_summary()
    assert summary["turn_count"] == 2

    inf = summary["inference"]
    assert inf["min"] == pytest.approx(200.0, abs=0.2)
    assert inf["max"] == pytest.approx(400.0, abs=0.2)
    assert inf["mean"] == pytest.approx(300.0, abs=0.2)


def test_summary_consistent_shape():
    empty_summary = TurnLatencyTracker().to_summary()
    tracker = TurnLatencyTracker()
    tracker.mark_media_received(1.0)
    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio_delta(1.3)
    filled_summary = tracker.to_summary()

    # Both must have the core keys (tool_timings only present when non-empty).
    core_keys = {"turn_count", "inference", "pipeline", "vad"}
    assert core_keys.issubset(set(empty_summary.keys()))
    assert core_keys.issubset(set(filled_summary.keys()))
    for category in ["inference", "pipeline", "vad"]:
        assert set(empty_summary[category].keys()) == set(filled_summary[category].keys())


def test_stats_helper():
    values = [10.0, 20.0, 30.0]
    result = TurnLatencyTracker._stats(values)
    assert result["min"] == 10.0
    assert result["max"] == 30.0
    assert result["mean"] == 20.0
    assert result["median"] == 20.0
    assert result["values_ms"] == values


def test_stats_single_value():
    result = TurnLatencyTracker._stats([42.0])
    assert result["min"] == result["max"] == result["mean"] == result["median"] == 42.0


def test_empty_stats_shape():
    result = TurnLatencyTracker._empty_stats()
    assert result["values_ms"] == []
    assert result["min"] == 0.0
    assert result["max"] == 0.0
    assert result["mean"] == 0.0
    assert result["median"] == 0.0


def test_latency_values_rounded_to_one_decimal():
    tracker = TurnLatencyTracker()
    tracker.mark_media_received(1.0)
    tracker.mark_speech_stopped(1.1234)
    turn = tracker.mark_first_audio_delta(1.4567)

    assert turn.vad_ms == round(turn.vad_ms, 1)
    assert turn.inference_ms == round(turn.inference_ms, 1)
    assert turn.pipeline_ms == round(turn.pipeline_ms, 1)


def test_tool_timings_record_during_inflight_turn():
    tracker = TurnLatencyTracker()
    # Simulate speech stopped (in-flight turn 0).
    tracker.mark_media_received(1.0)
    tracker.mark_speech_stopped(1.1)

    timing = {"tool": "search_knowledge", "total_ms": 150.0}
    tracker.record_tool_timing(timing)

    assert 0 in tracker.tool_timings
    assert tracker.tool_timings[0]["total_ms"] == 150.0


def test_tool_timings_keyed_by_turn_index():
    tracker = TurnLatencyTracker()

    # Complete turn 0 without tools.
    tracker.mark_media_received(1.0)
    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio_delta(1.4)

    # Start turn 1, record tool timing before it completes.
    tracker.mark_media_received(2.0)
    tracker.mark_speech_stopped(2.1)
    timing = {"tool": "search_knowledge", "total_ms": 200.0}
    tracker.record_tool_timing(timing)

    # Tool timing is keyed to turn 1 (the in-flight turn).
    assert 1 in tracker.tool_timings
    assert 0 not in tracker.tool_timings


def test_tool_timings_included_in_summary():
    tracker = TurnLatencyTracker()
    tracker.mark_media_received(1.0)
    tracker.mark_speech_stopped(1.1)
    tracker.record_tool_timing({"tool": "search_knowledge", "total_ms": 100.0})
    tracker.mark_first_audio_delta(1.5)

    summary = tracker.to_summary()
    assert "tool_timings" in summary
    assert 0 in summary["tool_timings"]


def test_tool_timings_omitted_from_summary_when_empty():
    tracker = TurnLatencyTracker()
    tracker.mark_media_received(1.0)
    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio_delta(1.4)

    summary = tracker.to_summary()
    assert "tool_timings" not in summary
