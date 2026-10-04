from unittest.mock import AsyncMock

import pytest

from src.handlers.call_helpers.caller_turn_engine import MarkSpeechStopped
from src.handlers.call_helpers.constants import CALL_VAD_SILENCE_MS
from src.handlers.call_helpers.state import HeardSourceEnum, TurnLatencyTracker
from src.infrastructure.speechkit import SynthesizedSpeech
from tests.handlers._parity import TEAM_LEG_IDS, TEAM_LEGS, ParityLeg
from tests.handlers._replay import _lifecycle_audio, _lifecycle_event


@pytest.mark.parametrize("make_leg", TEAM_LEGS, ids=TEAM_LEG_IDS)
@pytest.mark.parametrize("held", [False, True])
async def test_latency_tracks_delivery_once_after_a_routing_hold(make_leg, held, lifecycle_leg):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    await h._cp_run_caller_intent(MarkSpeechStopped(h.clock.now(), CALL_VAD_SILENCE_MS))
    response_id = "resp_01K5NS5R1Z9YXT54QW8Q9K95R3"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    h.turn.routing_pending = held
    h.clock.advance(0.3)
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    if held:
        assert h.state.turn_latency.to_summary()["unanswered"] == 1
        h.clock.advance(0.5)
        h.turn.routing_pending = False
        assert await h._cp_release_patience_now()
    h.clock.advance(0.1)
    await _lifecycle_event(leg, _lifecycle_audio(response_id))

    summary = h.state.turn_latency.to_summary()
    latency = 800.0 if held else 300.0
    assert summary["turn_count"] == 1
    assert summary["unanswered"] == 0
    assert summary["inference"]["values_ms"] == [latency]
    assert summary["felt"]["values_ms"] == [latency + CALL_VAD_SILENCE_MS]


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


@pytest.mark.parametrize("next_answer", [False, True])
def test_silent_turns_remain_in_the_summary(next_answer):
    tracker = TurnLatencyTracker()
    tracker.mark_speech_stopped(1.0)
    if next_answer:
        tracker.mark_speech_stopped(5.0)
        tracker.mark_first_audio(5.8, HeardSourceEnum.PROVIDER)

    summary = tracker.to_summary()
    assert summary["turn_count"] == 1 + next_answer
    assert summary["unanswered"] == 1
    assert summary["first_audio"]["values_ms"] == ([800.0] if next_answer else [])
    assert summary["inference"]["values_ms"] == ([800.0] if next_answer else [])
    assert summary["turns"][0] == {
        "speech_stopped_at_ms": 1000,
        "first_audio_at_ms": None,
        "first_audio_source": None,
        "answer_at_ms": None,
        "answer_source": None,
    }


@pytest.mark.parametrize("make_leg", TEAM_LEGS, ids=TEAM_LEG_IDS)
@pytest.mark.parametrize("delivery", ["held", "rejected", "injected-rejected"])
async def test_unheard_audio_cannot_answer_a_latency_turn(make_leg, delivery, lifecycle_leg):
    team_leg = await lifecycle_leg(make_leg)
    h = team_leg.h
    leg = ParityLeg(team_leg.name, h)
    await h._cp_run_caller_intent(MarkSpeechStopped(h.clock.now(), CALL_VAD_SILENCE_MS))
    if delivery == "injected-rejected":
        h._cp_send_audio_chunk = AsyncMock(return_value=False)
        assert not await h._cp_play_pcm(
            SynthesizedSpeech(b"\x00\x10" * 480, ()),
            h._cp_audio_rate,
            "Стоимость 3200 рублей",
            None,
            HeardSourceEnum.OFF_BAND_ANSWER,
        )
    else:
        response_id = "resp_01K5NS5R1Z9YXT54QW8Q9K95R2"
        await _lifecycle_event(team_leg, {"type": "response.created", "response": {"id": response_id}})
        if delivery == "held":
            h.turn.routing_pending = True
        elif leg.name == "web":
            h.send_to_browser = AsyncMock(return_value=False)
        else:
            h.telephony.send_audio = AsyncMock(return_value=False)
        await _lifecycle_event(team_leg, _lifecycle_audio(response_id))

    summary = h.state.turn_summary()["turn_latency"]
    assert summary["turn_count"] == 1
    assert summary["unanswered"] == 1
    assert summary["first_audio"]["values_ms"] == []
    assert summary["inference"]["values_ms"] == []
    assert not h.turn.audio_forwarded
    if delivery == "held":
        assert not leg.audio_bytes()
