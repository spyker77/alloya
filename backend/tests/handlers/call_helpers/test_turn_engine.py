import ast
import base64
import inspect
from pathlib import Path
from unittest.mock import AsyncMock

import orjson
import pytest

from src.handlers.call_helpers import turn_engine
from src.handlers.call_helpers.realtime_provider import YandexRealtimeProvider
from src.handlers.call_helpers.session import BROWSER_BYTES_PER_MS
from src.handlers.call_helpers.turn_engine import (
    ForwardAudio,
    TruncateResponse,
    TurnEngine,
    send_truncate,
    truncate_command,
)

_TOOLS = frozenset({"end_call", "transfer_to_assistant"})
_CHUNK = base64.b64encode(b"\x00\x01" * 240).decode()


def _engine(clock_value=None):
    clock = {"t": 100.0} if clock_value is None else {"t": clock_value}
    eng = TurnEngine(clock=lambda: clock["t"])
    eng._clock_box = clock
    return eng


def _advance(eng, seconds):
    eng._clock_box["t"] += seconds


def test_clean_audio_is_forwarded():
    eng = _engine()
    assert eng.on_audio_delta("A", _CHUNK) == [ForwardAudio(_CHUNK)]


def test_leaked_turn_gates_audio():
    eng = _engine()
    for part in ["Соединяю", '{"name":', ' "end_call"}']:
        eng.on_text_delta(part, _TOOLS)
    assert eng.leak_guard.suppress_audio is True
    assert eng.on_audio_delta("A", _CHUNK) == []


def test_caller_speaking_gates_audio_then_new_response_recovers():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    eng.on_speech_started()
    assert eng.caller_speaking is True
    assert eng.on_audio_delta("A", _CHUNK) == []

    assert eng.on_audio_delta("B", _CHUNK) == [ForwardAudio(_CHUNK)]
    assert eng.caller_speaking is False


def test_barge_in_truncates_at_played_time_and_drops_tail():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    _advance(eng, 0.5)

    intents = eng.on_speech_started()
    assert intents == [TruncateResponse("A", 500)]
    assert eng.discarded_item_id == "A"

    assert eng.on_audio_delta("A", _CHUNK) == []


def test_speech_stopped_clears_caller_speaking():
    eng = _engine()
    eng.on_speech_started()
    assert eng.caller_speaking is True
    assert eng.on_speech_stopped() == []
    assert eng.caller_speaking is False


def test_speech_started_with_no_active_response_is_noop():
    eng = _engine()
    assert eng.on_speech_started() == []
    assert eng.caller_speaking is True


def test_played_ms_tracks_injected_clock():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    _advance(eng, 1.25)
    assert eng.played_ms() == 1250


def test_remaining_playback_ms_for_drain():
    eng = _engine()
    two_seconds = base64.b64encode(b"\x00\x01" * 24000 * 2).decode()
    eng.on_audio_delta("A", two_seconds)
    _advance(eng, 0.5)
    assert eng.remaining_playback_ms(BROWSER_BYTES_PER_MS) == 1500


def test_clocks_return_zero_with_no_active_response():
    eng = _engine()
    assert eng.played_ms() == 0
    assert eng.remaining_playback_ms(BROWSER_BYTES_PER_MS) == 0


def test_response_done_resets_leak_guard():
    eng = _engine()
    for part in ['{"name":', ' "end_call"}']:
        eng.on_text_delta(part, _TOOLS)
    assert eng.leak_guard.suppress_audio is True
    eng.on_response_done()
    assert eng.leak_guard.suppress_audio is False


def test_speaking_after_a_finished_response_does_not_truncate_it():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    _advance(eng, 3.0)
    eng.on_response_done()

    _advance(eng, 9.0)

    assert eng.on_speech_started() == []


def test_the_playback_clock_survives_response_done():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    eng.on_response_done()

    assert eng.remaining_playback_ms(BROWSER_BYTES_PER_MS) > 0


def test_a_finished_response_is_not_reported_as_interrupted():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    eng.on_response_done()

    eng.on_speech_started()

    assert eng.was_interrupted() is False


FRAGMENT = "мне нужно записаться на"
FINISHED = "хочу записаться на маникюр"


def _armed(eng):
    assert eng.on_caller_transcript(FRAGMENT) is True
    return eng


PROD_CAP_FRAGMENTS = ["мы занимаемся", "я хотела бы", "у нас", "мне нужно", "это по поводу"]


@pytest.mark.parametrize("fragment", PROD_CAP_FRAGMENTS)
def test_the_prod_cap_fragments_hold_the_reply_instead_of_answering_half_a_sentence(fragment):
    eng = _engine()

    assert eng.on_caller_transcript(fragment) is True
    assert eng.patience_active() is True


def test_patience_arms_only_for_an_unfinished_turn():
    eng = _engine()
    assert eng.on_caller_transcript(FINISHED) is False
    assert eng.on_caller_transcript(FRAGMENT) is True


def test_patience_does_not_arm_while_a_reply_is_already_playing():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    assert eng.on_caller_transcript(FRAGMENT) is False


def test_patience_still_arms_after_a_previous_reply_has_finished():
    eng = _engine()
    eng.on_audio_delta("greeting", _CHUNK)
    eng.on_response_done()
    assert eng.on_caller_transcript(FRAGMENT) is True


def test_held_audio_is_not_forwarded_until_the_deadline():
    eng = _armed(_engine())
    assert eng.on_audio_delta("A", _CHUNK) == []
    assert eng.held_deltas == [_CHUNK]
    assert eng.release_due() == []


@pytest.mark.parametrize("classification_first", [True, False])
def test_routing_and_patience_must_both_release_the_same_buffer(classification_first):
    eng = _armed(_engine())
    eng.routing_pending = True
    eng.on_audio_delta("A", _CHUNK)
    eng.hold_commit("Ответ", None, False)
    eng.on_response_done()

    if classification_first:
        eng.routing_pending = False
    else:
        _advance(eng, 1.3)
    assert eng.release_due() == []

    if classification_first:
        _advance(eng, 1.3)
    else:
        eng.routing_pending = False
    assert eng.release_due() == [ForwardAudio(_CHUNK), turn_engine.CommitText("Ответ", None)]
    assert eng.release_due() == []


def test_an_unfinished_routing_decision_never_releases_audio_on_a_patience_timeout():
    eng = _engine()
    eng.routing_pending = True
    eng.on_response_started()
    assert eng.on_audio_delta("A", _CHUNK) == []
    _advance(eng, 20)
    assert eng.release_due() == []
    assert not eng.audio_forwarded


def test_barge_in_discards_a_routing_held_answer_without_recording_it_as_heard():
    eng = _engine()
    eng.routing_pending = True
    eng.on_audio_delta("A", _CHUNK)
    eng.hold_commit("Неверная цена", None, False)
    eng.on_response_done()

    assert eng.on_speech_started() == [TruncateResponse("A", 0)]
    assert eng.release_due() == []
    assert eng.held_commit is None
    assert not eng.audio_forwarded
    assert not eng.was_interrupted()


def test_release_after_the_deadline_forwards_everything_and_starts_the_playback_clock():
    eng = _armed(_engine())
    eng.on_audio_delta("A", _CHUNK)
    eng.on_audio_delta("A", _CHUNK)
    _advance(eng, 1.3)

    released = eng.release_due()

    assert released == [ForwardAudio(_CHUNK), ForwardAudio(_CHUNK)]
    assert eng.response_start_monotonic is not None
    assert eng.response_audio_bytes == 960
    assert eng.held_deltas == []


def test_deltas_after_release_flow_through_the_normal_path_on_the_same_clock():
    eng = _armed(_engine())
    eng.on_audio_delta("A", _CHUNK)
    _advance(eng, 1.3)
    eng.release_due()

    assert eng.on_audio_delta("A", _CHUNK) == [ForwardAudio(_CHUNK)]
    assert eng.response_audio_bytes == 960


def test_resume_inside_the_window_discards_the_held_reply_with_a_zero_truncate():
    eng = _armed(_engine())
    eng.on_audio_delta("A", _CHUNK)

    intents = eng.on_speech_started()

    assert intents == [TruncateResponse("A", 0)]
    assert eng.heard_ms is None
    assert eng.on_audio_delta("A", _CHUNK) == []
    assert eng.release_due() == []


def test_resume_before_any_audio_condemns_the_in_flight_reply():
    eng = _armed(_engine())
    eng.mark_provider_event("response.created")

    assert eng.on_speech_started() == []
    assert eng.condemn_response is True
    assert eng.gate_audio("A", _CHUNK) == [TruncateResponse("A", 0)]
    assert eng.on_audio_delta("A", _CHUNK) == []


def test_a_condemned_response_never_reaches_the_next_legitimate_one():
    eng = _armed(_engine())
    eng.mark_provider_event("response.created")
    eng.on_speech_started()

    eng.on_response_done()

    assert eng.condemn_response is False
    assert eng.on_audio_delta("B", _CHUNK) == [ForwardAudio(_CHUNK)]


def test_resume_with_nothing_in_flight_condemns_nothing():
    eng = _armed(_engine())

    assert eng.on_speech_started() == []
    assert eng.condemn_response is False


def test_a_reply_completed_while_held_still_truncates_on_resume():
    eng = _armed(_engine())
    eng.on_audio_delta("A", _CHUNK)
    eng.on_response_done()

    assert eng.held_response_done is True
    assert eng.on_speech_started() == [TruncateResponse("A", 0)]
    assert eng.last_assistant_item is None


def test_a_reply_completed_while_held_finishes_its_bookkeeping_on_release():
    eng = _armed(_engine())
    eng.on_audio_delta("A", _CHUNK)
    eng.on_response_done()
    _advance(eng, 1.3)

    released = eng.release_due()

    assert released == [ForwardAudio(_CHUNK)]
    assert eng.held_response_done is False
    assert eng.last_assistant_item == "A"
    assert eng.audio_forwarded is True
    assert eng.response_in_flight is False


def test_barge_in_during_released_playback_truncates_at_the_played_position():
    eng = _armed(_engine())
    eng.on_audio_delta("A", _CHUNK)
    _advance(eng, 1.3)
    eng.release_due()
    _advance(eng, 0.4)

    intents = eng.on_speech_started()

    assert intents == [TruncateResponse("A", 400)]


@pytest.mark.parametrize("completed", [False, True])
def test_a_leaked_tool_call_response_is_not_released(completed):
    eng = _armed(_engine())
    eng.on_audio_delta("A", _CHUNK)
    for part in ["Соединяю", '{"name":', ' "end_call"}']:
        eng.on_text_delta(part, _TOOLS)
    if completed:
        eng.on_response_done()
    _advance(eng, 1.3)

    assert eng.release_due() == []


def test_patience_does_not_rearm_while_already_armed():
    eng = _armed(_engine())
    assert eng.on_caller_transcript(FRAGMENT) is False


CUT = TruncateResponse("item-7", 1200)


async def test_a_cut_reaches_the_provider_in_the_shared_shape():
    ws = AsyncMock()

    sent = await send_truncate(ws, CUT, "Call test", YandexRealtimeProvider().send)

    assert sent is True
    assert orjson.loads(ws.send.await_args.args[0]) == truncate_command(CUT)


async def test_a_failed_cut_never_takes_the_call_down_with_it():
    ws = AsyncMock()
    ws.send = AsyncMock(side_effect=ConnectionResetError("socket gone"))

    sent = await send_truncate(ws, CUT, "Call test", YandexRealtimeProvider().send)

    assert sent is False


async def test_a_closed_leg_is_not_a_failure_to_report():
    assert await send_truncate(None, CUT, "Call test", YandexRealtimeProvider().send) is False


def test_production_never_builds_a_clockless_turn_engine():
    src = Path(inspect.getfile(turn_engine)).resolve().parents[1]
    clockless = []
    built = 0
    for path in src.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "TurnEngine":
                built += 1
                if not node.args and not node.keywords:
                    clockless.append(f"{path.relative_to(src)}:{node.lineno}")

    assert built >= 3
    assert clockless == []


def test_a_barge_in_still_cuts_a_response_the_caller_is_only_part_way_through():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    eng.hold_playback_until(eng._clock_box["t"] + 50.0)
    _advance(eng, 2.0)
    eng.on_response_done()

    _advance(eng, 4.0)
    intents = eng.on_speech_started()

    assert [i for i in intents if isinstance(i, TruncateResponse)]


def test_cutting_the_previous_answers_tail_does_not_mark_the_next_answer_interrupted():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    eng.hold_playback_until(eng._clock_box["t"] + 50.0)
    eng.on_response_done()
    _advance(eng, 4.0)
    eng.on_speech_started()
    assert eng.heard_ms is not None

    eng.on_audio_delta("B", _CHUNK)

    assert eng.heard_ms is None
    assert eng.was_interrupted() is False


def test_speaking_after_the_playback_window_lapses_never_stamps_the_finished_answer():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    eng.hold_playback_until(eng._clock_box["t"] + 2.0)
    eng.on_response_done()
    _advance(eng, 5.0)

    assert eng.on_speech_started() == []
    assert eng.heard_ms is None
    assert eng.was_interrupted() is False


def test_speaking_inside_the_playback_window_still_truncates_the_tail():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    eng.hold_playback_until(eng._clock_box["t"] + 30.0)
    eng.on_response_done()
    _advance(eng, 3.0)

    intents = eng.on_speech_started()

    assert len(intents) == 1
    assert eng.heard_ms is not None


def test_the_browsers_playhead_shrinks_the_playback_window():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    eng.hold_playback_until(eng._clock_box["t"] + 30.0)

    eng.on_playback_position("A", 1500)

    assert eng.playback_until == eng.response_start_monotonic + 1.5
    _advance(eng, 3.0)
    assert eng.played_ms() == 1500


def test_a_playhead_report_never_grows_the_window():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    eng.hold_playback_until(eng._clock_box["t"] + 2.0)

    eng.on_playback_position("A", 60_000)

    assert eng.playback_until == eng.response_start_monotonic + 2.0


def test_a_stale_playhead_report_for_a_finished_item_is_ignored():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    eng.hold_playback_until(eng._clock_box["t"] + 30.0)
    eng.on_audio_delta("B", _CHUNK)
    before = eng.playback_until

    eng.on_playback_position("A", 100)
    eng.on_playback_position(None, 100)

    assert eng.playback_until == before


def test_a_reply_awaiting_the_callers_words_is_held_until_they_arrive():
    engine = _engine()
    engine.awaiting_words = True

    assert engine.gate_audio("item-1", "AAAA") == []
    assert engine.release_due() == []
    engine.awaiting_words = False
    released = engine.release_due()

    assert [intent.delta for intent in released] == ["AAAA"]
    assert engine.audio_forwarded is True


def test_a_barge_in_during_the_words_hold_discards_the_held_reply_with_a_zero_truncate():
    engine = _engine()
    engine.awaiting_words = True
    engine.gate_audio("item-1", "AAAA")

    truncates = engine.on_speech_started()

    assert truncates == [TruncateResponse("item-1", 0)]
    assert engine.awaiting_words is False
    assert engine.held_deltas == []


def test_a_new_response_forgets_the_previous_words_hold():
    engine = _engine()
    engine.awaiting_words = True

    engine.on_response_started()

    assert engine.awaiting_words is False


def test_a_reply_awaiting_the_control_pre_verdict_is_held_until_it_lands():
    engine = _engine()
    engine.awaiting_verdict = True

    assert engine.gate_audio("item-1", "AAAA") == []
    assert engine.release_due() == []
    engine.awaiting_verdict = False
    released = engine.release_due()

    assert [intent.delta for intent in released] == ["AAAA"]


def test_a_barge_in_during_the_verdict_hold_discards_the_held_reply():
    engine = _engine()
    engine.awaiting_verdict = True
    engine.gate_audio("item-1", "AAAA")

    truncates = engine.discard_reply()

    assert engine.awaiting_verdict is False
    assert engine.held_deltas == []
    assert [t.item_id for t in truncates] == ["item-1"]


def test_a_created_response_consumes_one_admitted_request():
    eng = _engine()
    eng.mark_response_requested()
    eng.mark_response_requested()

    assert [eng.take_reply_request() for _ in range(3)] == [True, True, False]
