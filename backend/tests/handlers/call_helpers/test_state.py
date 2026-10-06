import asyncio

import pytest

from src.handlers.call_helpers.state import (
    CallState,
    HeardSourceEnum,
    TaskState,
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


def test_task_state_cancel_all_with_no_tasks():
    state = TaskState()
    state.cancel_all(False)


@pytest.mark.parametrize("keep_session_heartbeat", [False, True])
async def test_task_state_cancel_all_with_active_tasks(keep_session_heartbeat):
    async def dummy_task():
        await asyncio.sleep(100)

    state = TaskState()
    state.master_failsafe = asyncio.create_task(dummy_task())
    state.call_timeout = asyncio.create_task(dummy_task())
    state.session_heartbeat = asyncio.create_task(dummy_task())

    state.cancel_all(keep_session_heartbeat)
    await asyncio.sleep(0.01)

    assert state.master_failsafe.cancelled() or state.master_failsafe.done()
    assert state.call_timeout.cancelled() or state.call_timeout.done()
    assert state.session_heartbeat.done() is not keep_session_heartbeat
    state.cancel_all(False)
    await asyncio.gather(state.session_heartbeat, return_exceptions=True)


async def test_task_state_cancel_all_skips_current_task():
    state = TaskState()

    async def dummy_task():
        await asyncio.sleep(100)

    other = asyncio.create_task(dummy_task())

    async def runs_cancel_all():
        state.call_timeout = asyncio.current_task()
        state.master_failsafe = other
        state.cancel_all(False)
        await asyncio.sleep(0.01)
        return "completed"

    result = await asyncio.create_task(runs_cancel_all())

    assert result == "completed"
    assert other.cancelled() or other.done()


def test_empty_tracker_summary():
    tracker = TurnLatencyTracker()
    summary = tracker.to_summary()

    assert summary["turn_count"] == 0
    assert summary["inference"]["values_ms"] == []
    assert summary["inference"]["mean"] == 0.0
    assert summary["inference"]["median"] == 0.0


def test_mark_speech_stopped_captures_pending():
    tracker = TurnLatencyTracker()
    tracker.mark_speech_stopped(100.2)

    assert tracker.to_summary()["turn_count"] == 1
    assert tracker.to_summary()["unanswered"] == 1
    assert tracker.turns[0].speech_stopped_at == 100.2


def test_single_turn_measurement():
    tracker = TurnLatencyTracker()

    tracker.mark_speech_stopped(1.200)
    turn = tracker.mark_first_audio(1.500, HeardSourceEnum.PROVIDER)

    assert turn is not None
    assert isinstance(turn, TurnLatency)
    assert turn.turn_index == 0
    assert turn.inference_ms == pytest.approx(300.0, abs=0.1)


def test_audio_delta_without_speech_stop_is_skipped():
    tracker = TurnLatencyTracker()
    result = tracker.mark_first_audio(1.5, HeardSourceEnum.PROVIDER)

    assert result is None
    assert tracker.turns == []


def test_unpaired_turns_excluded_from_median():
    tracker = TurnLatencyTracker()
    assert tracker.mark_first_audio(0.02, HeardSourceEnum.PROVIDER) is None
    for base in (1.0, 2.0):
        tracker.mark_speech_stopped(base + 0.02)
        assert tracker.mark_first_audio(base + 0.34, HeardSourceEnum.PROVIDER) is not None

    summary = tracker.to_summary()
    assert summary["turn_count"] == 2
    assert summary["inference"]["median"] == pytest.approx(320.0, abs=1.0)


def test_pending_consumed_after_audio_delta():
    tracker = TurnLatencyTracker()
    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio(1.4, HeardSourceEnum.PROVIDER)

    assert tracker.to_summary()["unanswered"] == 0


def test_multiple_turns_accumulate():
    tracker = TurnLatencyTracker()

    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio(1.4, HeardSourceEnum.PROVIDER)

    tracker.mark_speech_stopped(2.2)
    tracker.mark_first_audio(2.7, HeardSourceEnum.PROVIDER)

    assert len(tracker.turns) == 2
    assert tracker.turns[0].turn_index == 0
    assert tracker.turns[1].turn_index == 1


def test_turn_indices_sequential():
    tracker = TurnLatencyTracker()

    for i in range(5):
        base = float(i * 2)
        tracker.mark_speech_stopped(base + 0.1)
        tracker.mark_first_audio(base + 0.3, HeardSourceEnum.PROVIDER)

    indices = [t.turn_index for t in tracker.turns]
    assert indices == [0, 1, 2, 3, 4]


def test_summary_single_turn():
    tracker = TurnLatencyTracker()
    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio(1.4, HeardSourceEnum.PROVIDER)

    summary = tracker.to_summary()
    assert summary["turn_count"] == 1
    inf = summary["inference"]
    assert inf["min"] == inf["max"] == inf["mean"] == inf["median"]


def test_summary_multiple_turns_statistics():
    tracker = TurnLatencyTracker()

    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio(1.3, HeardSourceEnum.PROVIDER)

    tracker.mark_speech_stopped(2.1)
    tracker.mark_first_audio(2.5, HeardSourceEnum.PROVIDER)

    summary = tracker.to_summary()
    assert summary["turn_count"] == 2

    inf = summary["inference"]
    assert inf["min"] == pytest.approx(200.0, abs=0.2)
    assert inf["max"] == pytest.approx(400.0, abs=0.2)
    assert inf["mean"] == pytest.approx(300.0, abs=0.2)


def test_summary_consistent_shape():
    empty_summary = TurnLatencyTracker().to_summary()
    tracker = TurnLatencyTracker()
    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio(1.3, HeardSourceEnum.PROVIDER)
    filled_summary = tracker.to_summary()

    core_keys = {"turn_count", "inference"}
    assert core_keys.issubset(set(empty_summary.keys()))
    assert core_keys.issubset(set(filled_summary.keys()))
    for category in ["inference"]:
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
    tracker.mark_speech_stopped(1.1234)
    turn = tracker.mark_first_audio(1.4567, HeardSourceEnum.PROVIDER)
    assert turn.inference_ms == round(turn.inference_ms, 1)


def test_tool_timings_record_during_inflight_turn():
    tracker = TurnLatencyTracker()
    tracker.mark_speech_stopped(1.1)

    timing = {"tool": "search_knowledge", "total_ms": 150.0}
    tracker.record_tool_timing(timing)

    assert 0 in tracker.tool_timings
    assert tracker.tool_timings[0]["total_ms"] == 150.0


def test_tool_timings_keyed_by_turn_index():
    tracker = TurnLatencyTracker()

    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio(1.4, HeardSourceEnum.PROVIDER)

    tracker.mark_speech_stopped(2.1)
    timing = {"tool": "search_knowledge", "total_ms": 200.0}
    tracker.record_tool_timing(timing)

    assert 1 in tracker.tool_timings
    assert 0 not in tracker.tool_timings


def test_tool_timings_included_in_summary():
    tracker = TurnLatencyTracker()
    tracker.mark_speech_stopped(1.1)
    tracker.record_tool_timing({"tool": "search_knowledge", "total_ms": 100.0})
    tracker.mark_first_audio(1.5, HeardSourceEnum.PROVIDER)

    summary = tracker.to_summary()
    assert "tool_timings" in summary
    assert 0 in summary["tool_timings"]


def test_tool_timings_omitted_from_summary_when_empty():
    tracker = TurnLatencyTracker()
    tracker.mark_speech_stopped(1.1)
    tracker.mark_first_audio(1.4, HeardSourceEnum.PROVIDER)

    summary = tracker.to_summary()
    assert "tool_timings" not in summary
