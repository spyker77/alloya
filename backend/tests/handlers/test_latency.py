import pytest

from src.handlers.call_helpers.audio_clock import AudioClock
from src.handlers.call_helpers.latency import CallLatencyObserver
from src.handlers.call_helpers.state import TurnLatencyTracker


def _make_tracker_and_observer() -> tuple[TurnLatencyTracker, CallLatencyObserver]:
    tracker = TurnLatencyTracker()
    return tracker, CallLatencyObserver(tracker, AudioClock(), call_id="test-call")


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


async def test_vad_window_defaults_to_zero_pipeline_equals_inference():
    tracker = TurnLatencyTracker()
    observer = CallLatencyObserver(tracker, AudioClock(), call_id="test-call")
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {}, 1.0)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "r"}, 1.3)


async def test_eou_delay_is_measured_from_audio_end_ms_not_the_config_window():
    tracker = TurnLatencyTracker()
    clock = AudioClock()
    observer = CallLatencyObserver(tracker, clock, call_id="test-call")

    clock.on_append(100.0)  # first caller frame of this buffer window
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {"audio_end_ms": 1520}, 102.46)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "a"}, 102.76)

    turn = tracker.turns[-1]
    assert turn.eou_delay_ms == 940.0  # measured, not the 900 config constant
    assert turn.inference_ms == 300.0
    summary = tracker.to_summary()
    assert summary["eou_delay"]["median"] == 940.0
    assert summary["felt"]["median"] == 1240.0  # what the caller actually waited


async def test_eou_delay_is_absent_rather_than_guessed_when_unanchored():
    tracker = TurnLatencyTracker()
    observer = CallLatencyObserver(tracker, AudioClock(), call_id="test-call")

    await observer.on_openai_event("input_audio_buffer.speech_stopped", {"audio_end_ms": 1520}, 102.46)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "a"}, 102.76)

    assert tracker.turns[-1].eou_delay_ms is None
    assert "eou_delay" not in tracker.to_summary()
    assert "felt" not in tracker.to_summary()


async def test_a_committed_buffer_does_not_reuse_the_previous_anchor():
    tracker = TurnLatencyTracker()
    clock = AudioClock()
    observer = CallLatencyObserver(tracker, clock, call_id="test-call")

    clock.on_append(100.0)
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {"audio_end_ms": 1520}, 102.46)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "a"}, 102.76)

    clock.on_append(110.0)  # turn 2's first frame, after the commit
    await observer.on_openai_event("input_audio_buffer.speech_stopped", {"audio_end_ms": 520}, 111.4)
    await observer.on_openai_event("response.output_audio.delta", {"item_id": "b"}, 111.7)

    assert tracker.turns[-1].eou_delay_ms == 880.0  # 111.4 − (110.0 + 0.52)
