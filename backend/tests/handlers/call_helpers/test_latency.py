import pytest

from src.handlers.call_helpers.constants import CALL_VAD_SILENCE_MS
from src.handlers.call_helpers.latency import CallLatencyObserver
from src.handlers.call_helpers.state import TurnLatencyTracker


def _make_tracker_and_observer() -> tuple[TurnLatencyTracker, CallLatencyObserver]:
    tracker = TurnLatencyTracker()
    return tracker, CallLatencyObserver(tracker, call_id="test-call")


async def test_speech_stopped_marks_speech_stopped():
    tracker, observer = _make_tracker_and_observer()
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 100.2)

    assert tracker._pending_speech_stop == 100.2


async def test_audio_delta_records_perceived_latency():
    tracker, observer = _make_tracker_and_observer()
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 1.2)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "item_001", "delta": "base64..."}, 1.5)

    assert len(tracker.turns) == 1
    assert tracker.turns[0].turn_index == 0
    assert tracker.turns[0].inference_ms == pytest.approx(300.0, abs=0.1)  # speech_stopped → first audio


async def test_first_delta_gating_same_item_id():
    tracker, observer = _make_tracker_and_observer()
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 1.2)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "item_001"}, 1.5)
    # Second delta with same item_id.
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "item_001"}, 1.6)

    assert len(tracker.turns) == 1  # still just 1 turn


async def test_first_delta_gating_new_item_id():
    tracker, observer = _make_tracker_and_observer()
    # Turn 0.
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 1.2)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "item_001"}, 1.5)

    # Turn 1.
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 2.1)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "item_002"}, 2.4)

    assert len(tracker.turns) == 2
    assert tracker.turns[0].turn_index == 0
    assert tracker.turns[1].turn_index == 1


async def test_audio_delta_without_speech_stop_is_skipped():
    tracker, observer = _make_tracker_and_observer()
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "item_001"}, 1.5)

    assert len(tracker.turns) == 0  # no paired speech_stopped → not a caller-response turn


async def test_greeting_then_real_turn_excludes_greeting():
    tracker, observer = _make_tracker_and_observer()
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "greeting"}, 0.02)  # skipped
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 1.02)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "turn_1"}, 1.34)

    assert len(tracker.turns) == 1
    assert tracker.turns[0].inference_ms == pytest.approx(320.0, abs=1.0)


async def test_observer_ignores_unknown_openai_events():
    tracker, observer = _make_tracker_and_observer()
    await observer.on_openai_event("session.created", {}, 1.0)
    await observer.on_openai_event("response.done", {}, 2.0)
    await observer.on_openai_event("error", {}, 3.0)

    assert tracker._pending_speech_stop is None
    assert len(tracker.turns) == 0


async def test_audio_delta_without_item_id_ignored():
    tracker, observer = _make_tracker_and_observer()
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 1.2)
    await observer.on_openai_event("response.output_audio.delta", {"delta": "base64..."}, 1.5)

    assert len(tracker.turns) == 0  # no item_id, so no measurement


async def test_full_multi_turn_flow():
    tracker, observer = _make_tracker_and_observer()
    # Turn 0: short response.
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 10.03)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "resp_0"}, 10.5)

    # Turn 1: with tool call (longer gap).
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 15.03)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "resp_1"}, 16.5)

    assert len(tracker.turns) == 2
    assert tracker.turns[0].inference_ms < tracker.turns[1].inference_ms  # longer inference on turn 2


async def test_felt_is_inference_plus_the_configured_silence_window():
    tracker, observer = _make_tracker_and_observer()

    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 102.46)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "a"}, 102.76)

    turn = tracker.turns[-1]
    assert turn.inference_ms == pytest.approx(300.0, abs=0.1)
    assert turn.felt_ms == pytest.approx(300.0 + CALL_VAD_SILENCE_MS, abs=0.1)
    summary = tracker.to_summary()
    assert summary["felt"]["median"] == turn.felt_ms
    assert "eou_delay" not in summary


async def test_felt_never_dips_below_inference():
    tracker, observer = _make_tracker_and_observer()

    await observer.on_openai_event("input_audio_buffer.speech_stopped", {"audio_end_ms": 1520}, 10.0)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "a"}, 10.2)

    turn = tracker.turns[-1]
    assert turn.felt_ms > turn.inference_ms
