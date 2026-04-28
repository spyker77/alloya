import pytest

from src.handlers.call_helpers.latency import CallLatencyObserver
from src.handlers.call_helpers.state import TurnLatencyTracker


def _make_tracker_and_observer() -> tuple[TurnLatencyTracker, CallLatencyObserver]:
    tracker = TurnLatencyTracker()
    return tracker, CallLatencyObserver(tracker, call_id="test-call")


async def test_media_event_marks_media_received():
    tracker, _observer = _make_tracker_and_observer()
    tracker.mark_media_received(100.0)

    assert tracker._last_media_monotonic == 100.0


async def test_speech_stopped_marks_speech_stopped():
    tracker, observer = _make_tracker_and_observer()
    tracker.mark_media_received(100.0)
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 100.2)

    assert tracker._pending_speech_stop == 100.2
    assert tracker._pending_last_media == 100.0


async def test_audio_delta_marks_first_audio():
    tracker, observer = _make_tracker_and_observer()
    tracker.mark_media_received(1.0)
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 1.2)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "item_001", "delta": "base64..."}, 1.5)

    assert len(tracker.turns) == 1
    assert tracker.turns[0].turn_index == 0
    assert tracker.turns[0].vad_ms == pytest.approx(200.0, abs=0.1)
    assert tracker.turns[0].inference_ms == pytest.approx(300.0, abs=0.1)
    assert tracker.turns[0].pipeline_ms == pytest.approx(500.0, abs=0.1)


async def test_first_delta_gating_same_item_id():
    tracker, observer = _make_tracker_and_observer()
    tracker.mark_media_received(1.0)
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 1.2)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "item_001"}, 1.5)
    # Second delta with same item_id.
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "item_001"}, 1.6)

    assert len(tracker.turns) == 1  # still just 1 turn


async def test_first_delta_gating_new_item_id():
    tracker, observer = _make_tracker_and_observer()
    # Turn 0.
    tracker.mark_media_received(1.0)
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 1.2)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "item_001"}, 1.5)

    # Turn 1.
    tracker.mark_media_received(2.0)
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 2.1)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "item_002"}, 2.4)

    assert len(tracker.turns) == 2
    assert tracker.turns[0].turn_index == 0
    assert tracker.turns[1].turn_index == 1


async def test_audio_delta_without_speech_stop_creates_turn():
    tracker, observer = _make_tracker_and_observer()
    tracker.mark_media_received(1.0)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "item_001"}, 1.5)

    assert len(tracker.turns) == 1
    assert tracker.turns[0].pipeline_ms == 500.0
    assert tracker.turns[0].vad_ms == 0.0  # no speech_stopped = no VAD breakdown
    assert tracker.turns[0].inference_ms == 500.0  # pipeline = inference when no VAD


async def test_audio_delta_without_media_no_turn():
    tracker, observer = _make_tracker_and_observer()
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "item_001"}, 1.5)

    assert len(tracker.turns) == 0


async def test_observer_ignores_unknown_openai_events():
    tracker, observer = _make_tracker_and_observer()
    await observer.on_openai_event("session.created", {}, 1.0)
    await observer.on_openai_event("response.done", {}, 2.0)
    await observer.on_openai_event("error", {}, 3.0)

    assert tracker._pending_speech_stop is None
    assert len(tracker.turns) == 0


async def test_audio_delta_without_item_id_ignored():
    tracker, observer = _make_tracker_and_observer()
    tracker.mark_media_received(1.0)
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 1.2)
    await observer.on_openai_event("response.output_audio.delta", {"delta": "base64..."}, 1.5)

    assert len(tracker.turns) == 0  # no item_id, so no measurement


async def test_full_multi_turn_flow():
    tracker, observer = _make_tracker_and_observer()
    # Turn 0: short response.
    tracker.mark_media_received(10.0)
    tracker.mark_media_received(10.02)
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 10.03)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "resp_0"}, 10.5)

    # Turn 1: with tool call (longer gap).
    tracker.mark_media_received(15.0)
    tracker.mark_media_received(15.02)
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 15.03)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "resp_1"}, 16.5)

    assert len(tracker.turns) == 2
    assert tracker.turns[0].pipeline_ms < tracker.turns[1].pipeline_ms
