from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from tests.handlers._parity import TEAM_LEG_IDS, TEAM_LEGS, _assert_lifecycle_history
from tests.handlers._replay import _lifecycle_audio, _lifecycle_done, _lifecycle_event, _Tape

from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.constants import AUDIO
from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE

LEGS = pytest.mark.parametrize("make_leg", TEAM_LEGS, ids=TEAM_LEG_IDS)

FIRST = "ну я спросил про партнерскую программу у меня сеть салонов стоматологии как подключить мою срм"
REVISED = FIRST.replace("сеть салонов", "сеть с салонов")
ANSWER = "Подключить CRM можно через интеграции в личном кабинете."
FAREWELL = "я понял на этом все спасибо пока"


async def transcribe(leg, text):
    await _lifecycle_event(
        leg,
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": str(uuid4()),
            "content_index": 0,
            "transcript": text,
        },
    )


async def answer(leg, text):
    response_id = f"resp_{uuid4().hex}"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    await _lifecycle_event(leg, _lifecycle_done(response_id, text))
    await leg.h._cp_await_tail()


@LEGS
async def test_a_revised_consumed_span_never_replays_old_questions(make_leg, lifecycle_leg, db_session, subtests):
    for aside, suffix in ((False, FAREWELL), (True, "нет не надо"), (False, FIRST)):
        with subtests.test(aside=aside, suffix=suffix):
            leg = await lifecycle_leg(make_leg)
            h = leg.h
            h._cp_launch_kb_prefetch = Mock()
            h._cp_launch_kb_speculation = Mock()
            await transcribe(leg, FIRST)
            if aside:
                h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
                h._cp_synthesize_reengagement = AsyncMock(return_value=b"\x02\x00" * 1200)
                await h._cp_play_reengagement(IDLE_REENGAGE_LINE)
                assert h._cp_answered_turn != h._cp_caller_turns
            else:
                await answer(leg, ANSWER)
                assert h._cp_answered_turn == h._cp_caller_turns
            await h._cp_drain_history()
            history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
            assert [row[0] for row in history] == [FIRST, IDLE_REENGAGE_LINE if aside else ANSWER]
            assert h._cp_transcript_consumed == FIRST

            h.clock.advance(3)
            await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
            await transcribe(leg, f"{REVISED} {suffix}")

            assert h._launch_control_decision.call_args.args[0][-1].content == suffix
            h._cp_launch_kb_prefetch.assert_called_with(suffix)
            offset = None if leg.name == "web" else int(h.clock.now() * 1000) - AUDIO.OFFSET_REWIND_MS
            await _assert_lifecycle_history(leg, db_session, [*history, (suffix, offset, None)])


@LEGS
async def test_a_fresh_session_keeps_a_deliberately_repeated_question(make_leg, lifecycle_leg, db_session, monkeypatch):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    await transcribe(leg, FIRST)
    await answer(leg, ANSWER)
    await h._cp_drain_history()
    history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
    assert h._cp_transcript_consumed == FIRST
    replacement = _Tape([])
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))

    await h._cp_reconnect_session()
    assert h.provider_ws is replacement
    await transcribe(leg, FIRST)

    assert h._launch_control_decision.call_args.args[0][-1].content == FIRST
    await _assert_lifecycle_history(leg, db_session, [*history, (FIRST, history[0][1], None)])


@LEGS
async def test_cumulative_echo_is_not_published_as_new_caller_speech(make_leg, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    await transcribe(leg, FIRST)
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    h._cp_synthesize_reengagement = AsyncMock(return_value=b"\x02\x00" * 1200)
    await h._cp_play_reengagement(IDLE_REENGAGE_LINE)
    await h._cp_drain_history()
    history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
    assert [row[0] for row in history] == [FIRST, IDLE_REENGAGE_LINE]
    turn = h._cp_caller_turns

    await transcribe(leg, f"{REVISED} {IDLE_REENGAGE_LINE}")

    assert h._cp_caller_turns == turn
    await _assert_lifecycle_history(leg, db_session, history)

    await transcribe(leg, f"{REVISED} {IDLE_REENGAGE_LINE} {FAREWELL}")

    assert h._launch_control_decision.call_args.args[0][-1].content == FAREWELL
    offset = None if leg.name == "web" else int(h.clock.now() * 1000) - AUDIO.OFFSET_REWIND_MS
    await _assert_lifecycle_history(leg, db_session, [*history, (FAREWELL, offset, None)])


@LEGS
async def test_an_older_revision_cannot_close_the_pending_caller_span(make_leg, lifecycle_leg, db_session, subtests):
    question = "а до скольки вы работаете"
    reply = "До девяти вечера."
    for arrives_before_answer in (True, False):
        with subtests.test(arrives_before_answer=arrives_before_answer):
            leg = await lifecycle_leg(make_leg)
            h = leg.h
            await transcribe(leg, FIRST)
            await answer(leg, ANSWER)
            await transcribe(leg, f"{REVISED} {question}")
            if arrives_before_answer:
                await transcribe(leg, REVISED)
            await answer(leg, reply)
            if not arrives_before_answer:
                await transcribe(leg, REVISED)
            await h._cp_drain_history()
            history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
            assert [row[0] for row in history] == [FIRST, ANSWER, question, reply]

            await transcribe(leg, f"{REVISED} {question} {FAREWELL}")

            assert h._launch_control_decision.call_args.args[0][-1].content == FAREWELL
            offset = None if leg.name == "web" else int(h.clock.now() * 1000) - AUDIO.OFFSET_REWIND_MS
            await _assert_lifecycle_history(leg, db_session, [*history, (FAREWELL, offset, None)])
