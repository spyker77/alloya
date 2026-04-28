import pytest

from src.handlers.call_helpers.state import TurnLatency, TurnLatencyTracker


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
