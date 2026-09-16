import pytest

from src.handlers.call_helpers.constants import CALL_VAD_SILENCE_MS
from src.handlers.call_helpers.latency import CallLatencyObserver
from src.handlers.call_helpers.state import HeardSourceEnum, TurnLatencyTracker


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
    assert tracker.turns[0].first_audio_source is HeardSourceEnum.PROVIDER
    assert tracker.turns[0].answer_source is HeardSourceEnum.PROVIDER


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


def test_a_filler_is_the_first_heard_audio_but_the_provider_is_the_answer():
    tracker = TurnLatencyTracker()
    tracker.mark_speech_stopped(1.0)

    assert tracker.mark_first_audio(2.2, HeardSourceEnum.FILLER) is None
    turn = tracker.mark_first_audio(4.5, HeardSourceEnum.PROVIDER)

    assert turn is tracker.turns[0]
    assert turn.first_audio_source is HeardSourceEnum.FILLER
    assert turn.first_audio_ms == pytest.approx(1200.0)
    assert turn.answer_source is HeardSourceEnum.PROVIDER
    assert turn.inference_ms == pytest.approx(3500.0)
    assert turn.felt_ms == pytest.approx(3500.0 + tracker.vad_window_ms)


def test_an_off_band_answer_closes_the_turn_as_answered():
    tracker = TurnLatencyTracker()
    tracker.mark_speech_stopped(1.0)

    turn = tracker.mark_first_audio(2.0, HeardSourceEnum.OFF_BAND_ANSWER)

    assert turn is tracker.turns[0]
    assert turn.first_audio_ms == pytest.approx(1000.0)
    assert turn.inference_ms == pytest.approx(1000.0)
    assert turn.answer_source is HeardSourceEnum.OFF_BAND_ANSWER


@pytest.mark.parametrize(
    "source",
    [
        HeardSourceEnum.FILLER,
        HeardSourceEnum.CHECK_IN,
        HeardSourceEnum.REPEAT_REQUEST,
        HeardSourceEnum.ROUTE_ANNOUNCEMENT,
        HeardSourceEnum.NOTICE,
    ],
)
def test_holding_lines_never_close_a_turn_as_answered(source):
    tracker = TurnLatencyTracker()
    tracker.mark_speech_stopped(1.0)

    assert tracker.mark_first_audio(1.5, source) is None
    assert tracker.mark_first_audio(1.9, source) is None

    (turn,) = tracker.turns
    assert turn.first_audio_source is source
    assert turn.first_audio_ms == pytest.approx(500.0)
    assert turn.answer_source is None
    assert turn.inference_ms is None
    assert turn.felt_ms is None


def test_the_next_caller_turn_closes_an_unanswered_turn_and_the_summary_reports_it():
    tracker = TurnLatencyTracker()
    tracker.mark_speech_stopped(1.0)
    tracker.mark_first_audio(2.0, HeardSourceEnum.FILLER)
    tracker.mark_speech_stopped(6.0)

    turn = tracker.mark_first_audio(6.5, HeardSourceEnum.PROVIDER)

    assert turn is tracker.turns[1]
    assert tracker.turns[0].answer_source is None
    summary = tracker.to_summary()
    assert summary["turn_count"] == 2
    assert summary["unanswered"] == 1
    assert summary["inference"]["values_ms"] == [pytest.approx(500.0)]
    assert summary["felt"]["values_ms"] == [pytest.approx(500.0 + tracker.vad_window_ms)]
    assert summary["first_audio"]["values_ms"] == [pytest.approx(1000.0), pytest.approx(500.0)]
    assert summary["sources"] == {"first_audio": {"filler": 1, "provider": 1}, "answer": {"provider": 1}}
    assert summary["turns"] == [
        {
            "speech_stopped_at_ms": 1000,
            "first_audio_at_ms": 2000,
            "first_audio_source": "filler",
            "answer_at_ms": None,
            "answer_source": None,
        },
        {
            "speech_stopped_at_ms": 6000,
            "first_audio_at_ms": 6500,
            "first_audio_source": "provider",
            "answer_at_ms": 6500,
            "answer_source": "provider",
        },
    ]


def test_audio_before_any_caller_turn_is_not_attributed():
    tracker = TurnLatencyTracker()

    assert tracker.mark_first_audio(0.5, HeardSourceEnum.FILLER) is None
    assert tracker.mark_first_audio(0.9, HeardSourceEnum.PROVIDER) is None
    assert tracker.turns == []


def test_summary_keeps_its_full_shape_without_turns():
    assert TurnLatencyTracker().to_summary() == {
        "turn_count": 0,
        "unanswered": 0,
        "inference": {"values_ms": [], "min": 0.0, "max": 0.0, "mean": 0.0, "median": 0.0},
        "felt": {"values_ms": [], "min": 0.0, "max": 0.0, "mean": 0.0, "median": 0.0},
        "first_audio": {"values_ms": [], "min": 0.0, "max": 0.0, "mean": 0.0, "median": 0.0},
        "sources": {"first_audio": {}, "answer": {}},
        "turns": [],
    }
