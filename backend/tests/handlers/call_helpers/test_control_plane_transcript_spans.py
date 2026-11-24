import asyncio
import base64
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import orjson
import pytest

from src.ai.conversation_turn import FACTUAL_ANSWER_INSTRUCTION
from src.ai.eou.detector import EndOfUtterance
from src.enums.telephony import CallerIntentEnum, SpeakerEnum, TurnPlacementEnum
from src.handlers.call import PROVIDER_SESSION_CLOSED_MESSAGE
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.caller_turn_engine import NotifyCallerSpeaking
from src.handlers.call_helpers.caller_vad import VadEvent
from src.handlers.call_helpers.cascade import CallerInput
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.constants import AUDIO
from src.handlers.call_helpers.lines import CALLER_REPEAT_LINE, IDLE_REENGAGE_LINE
from src.handlers.call_helpers.messages import MAX_TRANSCRIPT_CHARS, MessageBuilder
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.response_output import ResponsePurposeEnum
from src.handlers.call_helpers.state import HeardSourceEnum
from src.infrastructure.speechkit import SynthesizedSpeech
from tests.handlers._factories import native_response_created, run_native_turn
from tests.handlers._parity import TEAM_LEG_IDS, TEAM_LEGS, _assert_lifecycle_history
from tests.handlers._replay import _lifecycle_audio, _lifecycle_done, _lifecycle_event, _Tape
from tests.handlers._turn_replay import hear, spoken_turn
from tests.handlers._wire import wire_frames

LEGS = pytest.mark.parametrize("make_leg", TEAM_LEGS, ids=TEAM_LEG_IDS)

FIRST = "ну я спросил про партнерскую программу у меня сеть салонов стоматологии как подключить мою срм"
REVISED = FIRST.replace("сеть салонов", "сеть с салонов")
ANSWER = "Подключить CRM можно через интеграции в личном кабинете."
FAREWELL = "я понял на этом все спасибо пока"


async def transcribe(leg, text, input_id):
    await _lifecycle_event(
        leg,
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": input_id,
            "content_index": 0,
            "transcript": text,
        },
    )


async def answer(leg, text):
    response_id = f"resp_{uuid4().hex}"
    await _lifecycle_event(leg, native_response_created(leg.h, response_id))
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    await _lifecycle_event(leg, _lifecycle_done(response_id, text))
    await leg.h._cp_await_tail()
    leg.h.clock.advance(1.1)


@LEGS
async def test_open_asr_revisions_amend_only_the_current_caller_span(
    make_leg,
    lifecycle_leg,
    db_session,
    subtests,
):
    first = "напомните мое имя компанию и сколько лицензий я в итоге попросила"
    for latest, item_id, new_onset in (
        (first.removesuffix("а"), "item_open_revision", False),
        (first.removesuffix("а"), "item_reissued_revision", True),
        (first + " сегодня", "item_open_revision", False),
        ("нужно пять лицензий, не десять", "item_open_revision", False),
    ):
        with subtests.test(latest=latest, item_id=item_id, new_onset=new_onset):
            leg = await lifecycle_leg(make_leg)
            h = leg.h
            h.realtime = CascadeProvider()
            h._cp_launch_kb_prefetch = Mock()
            for index, text in enumerate((first, latest)):
                if index and new_onset:
                    await h._cp_run_caller_intent(NotifyCallerSpeaking(True))
                    await h._cp_run_caller_intent(NotifyCallerSpeaking(False))
                await _lifecycle_event(
                    leg,
                    {
                        "type": "conversation.item.input_audio_transcription.completed",
                        "item_id": item_id if index else "item_open_revision",
                        "content_index": 0,
                        "transcript": text,
                    },
                )
            offset = None if leg.name == "web" else 2000 - AUDIO.OFFSET_REWIND_MS
            expected = [(first, offset, None)] if new_onset else []
            await _assert_lifecycle_history(leg, db_session, [*expected, (latest, offset, None)])
            assert h._launch_control_decision.call_args.args[0][-1].content == latest


@LEGS
async def test_asr_item_identity_does_not_merge_a_different_utterance(
    make_leg,
    lifecycle_leg,
    db_session,
    subtests,
    monkeypatch,
):
    first = "нужно десять лицензий"
    latest = "нет, пять лицензий"
    for boundary in ("item", "content", "speech", "reply", "reconnect"):
        with subtests.test(boundary=boundary):
            leg = await lifecycle_leg(make_leg)
            h = leg.h
            event = {
                "type": "conversation.item.input_audio_transcription.completed",
                "item_id": "item_utterance",
                "content_index": 0,
                "transcript": first,
            }
            await _lifecycle_event(leg, event)
            match boundary:
                case "item":
                    event = {**event, "item_id": "item_next_utterance"}
                case "content":
                    event = {**event, "content_index": 1}
                case "speech":
                    await h._cp_run_caller_intent(NotifyCallerSpeaking(True))
                    await h._cp_run_caller_intent(NotifyCallerSpeaking(False))
                    event = {**event, "item_id": CallerInput(None).identity}
                case "reply":
                    await answer(leg, "Десять лицензий, верно?")
                    before = list(h.state.messages)
                    await _lifecycle_event(leg, {**event, "transcript": latest})
                    assert h.state.messages == before
                    event = {**event, "item_id": CallerInput(None).identity}
                case "reconnect":
                    replacement = _Tape([])
                    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=replacement))
                    await h._cp_reconnect_session()
            await h._cp_drain_history()
            history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
            await _lifecycle_event(leg, {**event, "transcript": latest})

            offset = None if leg.name == "web" else int(h.clock.now() * 1000) - AUDIO.OFFSET_REWIND_MS
            await _assert_lifecycle_history(leg, db_session, [*history, (latest, offset, None)])
            assert h._launch_control_decision.call_args.args[0][-1].content == latest


@LEGS
async def test_native_input_identity_distinguishes_a_revision_from_new_speech(
    make_leg, lifecycle_leg, db_session, subtests
):
    first = "да я здесь подскажите сколько стоит мой номер"
    latest = "да я здесь подскажите сколько стоит маникюр"
    for new_speech, held_reply in ((False, False), (True, False), (False, True)):
        with subtests.test(new_speech=new_speech, held_reply=held_reply):
            leg = await lifecycle_leg(make_leg)
            h = leg.h
            input_id = CallerInput(None).identity
            await transcribe(leg, first, input_id)
            if held_reply:
                response_id = f"resp_held_revision_{uuid4().hex}"
                await _lifecycle_event(leg, native_response_created(h, response_id))
                assert await h._cp_admit_composed_reply(response_id, True) is not None
                origin = h._cp_response_origins[response_id]
                assert origin.caller_source == (0, first)
                h.turn.awaiting_words = True
                await _lifecycle_event(leg, _lifecycle_audio(response_id))
                await _lifecycle_event(leg, _lifecycle_done(response_id, "Цена номера — тысяча рублей."))
                assert h.turn.held_deltas and h.turn.held_commit is not None
                assert h.turn.awaiting_words and not origin.audio_admitted
                assert origin.history is None
                h._cp_orphan_until = h.clock.now() + 1
                before = len(wire_frames(h.provider_ws))
            if new_speech:
                await leg.h._cp_run_caller_intent(NotifyCallerSpeaking(True))
                await leg.h._cp_run_caller_intent(NotifyCallerSpeaking(False))
                input_id = CallerInput(None).identity
            await transcribe(leg, latest, input_id)

            if held_reply:
                assert origin.retired and origin.caller_source == (0, first)
                assert not h.turn.held_deltas and h.turn.held_commit is None
                assert h.debt.answered_turn != h._cp_caller_turns
                assert h.debt.answered_by is None
                assert origin.history is None and not origin.audio_admitted
                if leg.name == "web":
                    assert not any(call.args[0].get("type") == "audio" for call in h.send_to_browser.await_args_list)
                else:
                    h.telephony.send_audio.assert_not_awaited()
                requests = [
                    event for event in wire_frames(h.provider_ws)[before:] if event["type"] == "response.create"
                ]
                assert len(requests) == 1

            offset = None if leg.name == "web" else 2000 - AUDIO.OFFSET_REWIND_MS
            expected = [(first, offset, None)] if new_speech else []
            await _assert_lifecycle_history(leg, db_session, [*expected, (latest, offset, None)])
            assert leg.h._launch_control_decision.call_args.args[0][-1].content == latest


@LEGS
async def test_new_speech_consumes_the_previous_span_before_an_assistant_answer(make_leg, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    first = "попросите пожалуйста перезвонить мне на другой номер как можно скорее"
    next_turn = "я продиктую восемь ноль ноль ноль девятьсот пятьдесят три"
    expected = []
    offset = None if leg.name == "web" else 2000 - AUDIO.OFFSET_REWIND_MS
    for text in (first, next_turn, next_turn):
        await leg.h._cp_run_caller_intent(NotifyCallerSpeaking(True))
        await leg.h._cp_run_caller_intent(NotifyCallerSpeaking(False))
        await transcribe(leg, text, CallerInput(None).identity)
        expected.append((text, offset, None))
        await _assert_lifecycle_history(leg, db_session, expected)
        assert leg.h._launch_control_decision.call_args.args[0][-1].content == text


@LEGS
async def test_segmented_question_reaches_retrieval_and_playback_as_one_request(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
    subtests,
    native_vendor_seams,
):
    for segments, reply in (
        (
            ("Пользуюсь личным агентом Опенклоу", "Хочу подключить его к вашим звонкам", "Как начать?"),
            "Создайте API-ключ в аллое и добавьте её MCP-сервер в OpenClaw.",
        ),
        (
            ("Нужно тринадцать лицензий", "Нет, девять лицензий", "Сколько будет за одну?"),
            "Для девяти лицензий цена одной — 3700 рублей.",
        ),
    ):
        with subtests.test(segments=segments):
            leg = await lifecycle_leg(make_leg)
            h = leg.h
            leg.dispatcher.vector_store_id = "vs-segmented"
            query = "\n".join(segments)
            backend = Mock()
            backend.search = AsyncMock(return_value=reply)
            monkeypatch.setattr(control_plane_module, "get_knowledge_backend", Mock(return_value=backend))
            monkeypatch.setattr(control_plane_module.CostService, "record_chat_completion", AsyncMock())
            native_vendor_seams.reply["speech"] = reply
            native_vendor_seams.prime_prepared_lines(h)
            for segment in segments:
                await h._cp_run_caller_intent(NotifyCallerSpeaking(True))
                await h._cp_run_caller_intent(NotifyCallerSpeaking(False))
                await transcribe(leg, segment, CallerInput(None).identity)
                await h._cp_kb_prefetch.task

            assert h._cp_pending_caller_text() == query
            assert backend.search.await_args.args == ("vs-segmented", " ".join(segments))
            await run_native_turn(h, b"", [])
            request = native_vendor_seams.requests[-1]
            assert [
                orjson.loads(message["content"]) for message in request["messages"] if message["role"] == "user"
            ] == [
                *({"speaker": "caller", "turn": turn, "content": segment} for turn, segment in enumerate(segments)),
                {
                    "source": "Результат поиска платформы",
                    "query": query,
                    "result": f"<tool_result>\n{reply}\n</tool_result>",
                    "presentation": FACTUAL_ANSWER_INSTRUCTION,
                },
            ]
            assert not any(message.get("role") == "tool" for message in request["messages"])
            payloads = (
                [
                    call.args[0]["audio"]
                    for call in h.send_to_browser.await_args_list
                    if call.args[0].get("type") == "audio"
                ]
                if leg.name == "web"
                else [call.args[1] for call in h.telephony.send_audio.await_args_list]
            )
            assert b"".join(base64.b64decode(payload) for payload in payloads)
            await h._cp_drain_history()
            assert [message.content for message in h.state.messages] == [*segments, reply]
            await _assert_lifecycle_history(
                leg,
                db_session,
                [(message.content, message.audio_offset_ms, message.citations) for message in h.state.messages],
            )
            assert h.debt.answered_turn == h._cp_caller_turns
            assert h._cp_pending_caller_text() is None
            assert h._cp_last_caller_text() == segments[-1]
            assert h._cp_caller_question() == query

            await h._cp_run_caller_intent(NotifyCallerSpeaking(True))
            assert h._cp_pending_caller_text() is None
            await h._cp_run_caller_intent(NotifyCallerSpeaking(False))
            next_question = "А по воскресеньям вы работаете?"
            await transcribe(leg, next_question, CallerInput(None).identity)
            await h._cp_kb_prefetch.task
            assert backend.search.await_args.args == ("vs-segmented", next_question)
            assert h._cp_pending_caller_text() == next_question


@LEGS
async def test_a_revised_consumed_span_never_replays_old_questions(make_leg, lifecycle_leg, db_session, subtests):
    for aside, suffix in ((False, FAREWELL), (True, "нет не надо"), (False, FIRST)):
        with subtests.test(aside=aside, suffix=suffix):
            leg = await lifecycle_leg(make_leg)
            h = leg.h
            h._cp_launch_kb_prefetch = Mock()
            input_id = CallerInput(None).identity
            await transcribe(leg, FIRST, input_id)
            if aside:
                h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
                h._cp_synthesize_reengagement = AsyncMock(return_value=SynthesizedSpeech(b"\x02\x00" * 1200, ()))
                await h._cp_play_reengagement(IDLE_REENGAGE_LINE, HeardSourceEnum.CHECK_IN, ResponsePurposeEnum.CONTROL)
                assert h.debt.answered_turn != h._cp_caller_turns
            else:
                await answer(leg, ANSWER)
                assert h.debt.answered_turn == h._cp_caller_turns
            await h._cp_drain_history()
            history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
            assert [row[0] for row in history] == [FIRST, IDLE_REENGAGE_LINE if aside else ANSWER]
            assert h._cp_caller_transcript.consumed == FIRST

            h.clock.advance(3)
            await h._cp_run_caller_intent(NotifyCallerSpeaking(True))
            await h._cp_run_caller_intent(NotifyCallerSpeaking(False))
            await transcribe(leg, REVISED, input_id)
            await _assert_lifecycle_history(leg, db_session, history)
            await transcribe(leg, suffix, CallerInput(None).identity)

            assert h._launch_control_decision.call_args.args[0][-1].content == suffix
            h._cp_launch_kb_prefetch.assert_called_with(suffix)
            offset = None if leg.name == "web" else int(h.clock.now() * 1000) - AUDIO.OFFSET_REWIND_MS
            await _assert_lifecycle_history(leg, db_session, [*history, (suffix, offset, None)])


@LEGS
async def test_a_fresh_session_keeps_a_deliberately_repeated_question(make_leg, lifecycle_leg, db_session, monkeypatch):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    await transcribe(leg, FIRST, CallerInput(None).identity)
    await answer(leg, ANSWER)
    await h._cp_drain_history()
    history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
    assert h._cp_caller_transcript.consumed == FIRST
    replacement = _Tape([])
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=replacement))

    await h._cp_reconnect_session()
    assert h.provider_ws is replacement
    await transcribe(leg, FIRST, CallerInput(None).identity)

    assert h._launch_control_decision.call_args.args[0][-1].content == FIRST
    offset = None if leg.name == "web" else int(h.clock.now() * 1000) - AUDIO.OFFSET_REWIND_MS
    await _assert_lifecycle_history(leg, db_session, [*history, (FIRST, offset, None)])


@LEGS
@pytest.mark.parametrize("initial", ["", FIRST])
async def test_native_item_provenance_preserves_caller_repetition_but_not_carrier_echo(
    make_leg,
    initial,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    if initial:
        await transcribe(leg, initial, CallerInput(None).identity)
    input_id = CallerInput(None).identity

    async def hear_during_playback(seconds):
        h.clock.on_wait = None
        assert h._cp_self_speech == IDLE_REENGAGE_LINE
        await spoken_turn(h, 2.0, 0.99)
        h._cp_replay.bind_input(input_id)
        assert h.caller_turn.provisional_pending

    if leg.name == "telephony":
        h.clock.on_wait = hear_during_playback
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    h._cp_synthesize_reengagement = AsyncMock(return_value=SynthesizedSpeech(b"\x02\x00" * 1200, ()))
    await h._cp_play_reengagement(IDLE_REENGAGE_LINE, HeardSourceEnum.CHECK_IN, ResponsePurposeEnum.CONTROL)
    assert h.clock.on_wait is None
    await h._cp_drain_history()
    history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
    assert [row[0] for row in history] == ([initial] if initial else []) + [IDLE_REENGAGE_LINE]
    turn = h._cp_caller_turns
    if leg.name == "web":
        await spoken_turn(h, 2.0, 0.99)
        h._cp_replay.bind_input(input_id)
        assert not h.caller_turn.provisional_pending
        assert h._cp_caller_turns == turn + 1
    assert h._cp_replay.is_current_input(input_id)
    turn = h._cp_caller_turns

    await transcribe(leg, IDLE_REENGAGE_LINE, input_id)

    assert h._cp_caller_turns == turn + int(leg.name == "web")
    if leg.name == "web":
        history.append((IDLE_REENGAGE_LINE, None, None))
    await _assert_lifecycle_history(leg, db_session, history)

    farewell_started_at = h.clock.now()
    await spoken_turn(h, 2.0, 0.99)
    assert h.clock.now() > farewell_started_at
    if leg.name == "telephony":
        assert h.state.speech.last_speech_start_offset_ms == int(farewell_started_at * 1000)
    farewell_id = CallerInput(None).identity
    h._cp_replay.bind_input(farewell_id)
    await transcribe(leg, FAREWELL, farewell_id)

    assert h._launch_control_decision.call_args.args[0][-1].content == FAREWELL
    offset = None if leg.name == "web" else int(farewell_started_at * 1000) - AUDIO.OFFSET_REWIND_MS
    await _assert_lifecycle_history(leg, db_session, [*history, (FAREWELL, offset, None)])


@LEGS
async def test_late_words_release_only_their_own_provisional_wait(make_leg, lifecycle_leg, monkeypatch):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    monkeypatch.setattr(control_plane_module, "score_caller_window", lambda *_: EndOfUtterance(True, 0.99))
    await h._cp_own_playout(True)
    await spoken_turn(h, 0.20 if leg.name == "web" else 1.0, 0.99)
    await asyncio.gather(*(h._caller_side_tasks or ()))
    first = CallerInput(None).identity
    h._cp_replay.bind_input(first)
    assert h.caller_turn.provisional_pending
    await h._cp_own_playout(False)
    await h._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
    await hear(h, 0.36)
    assert not h._cp_replay.is_current_input(first)
    assert h.caller_turn.silence_began() == []

    await transcribe(leg, "Нет.", first)
    assert h.state.messages[-1].content == "Нет."
    assert not h.caller_turn.provisional_pending
    assert not h._launch_control_decision.called
    (score,) = h.caller_turn.silence_began()
    h.caller_turn.endpoint_scored(score.score_id, True, 0.99)
    await h._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    second = CallerInput(None).identity
    h._cp_replay.bind_input(second)
    await transcribe(leg, "На пять.", second)
    assert h._launch_control_decision.call_args.args[0][-1].content == "На пять."


@LEGS
async def test_an_older_revision_cannot_close_the_pending_caller_span(make_leg, lifecycle_leg, db_session, subtests):
    question = "а до скольки вы работаете"
    reply = "До девяти вечера."
    for arrives_before_answer in (True, False):
        with subtests.test(arrives_before_answer=arrives_before_answer):
            leg = await lifecycle_leg(make_leg)
            h = leg.h
            input_id = CallerInput(None).identity
            await transcribe(leg, FIRST, input_id)
            await answer(leg, ANSWER)
            await transcribe(leg, question, CallerInput(None).identity)
            if arrives_before_answer:
                await transcribe(leg, REVISED, input_id)
            await answer(leg, reply)
            if not arrives_before_answer:
                await transcribe(leg, REVISED, input_id)
            await h._cp_drain_history()
            history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
            assert [row[0] for row in history] == [FIRST, ANSWER, question, reply]

            await transcribe(leg, FAREWELL, CallerInput(None).identity)

            assert h._launch_control_decision.call_args.args[0][-1].content == FAREWELL
            offset = None if leg.name == "web" else int(h.clock.now() * 1000) - AUDIO.OFFSET_REWIND_MS
            await _assert_lifecycle_history(leg, db_session, [*history, (FAREWELL, offset, None)])


@LEGS
@pytest.mark.parametrize("realtime", [CascadeProvider])
async def test_transcript_sources_preserve_repetition_and_ignore_closed_item_revisions(
    make_leg,
    realtime,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h.realtime = realtime()
    for item_id, text in (
        ("item_first", "Цена?"),
        ("item_first", "Цены?"),
        ("item_second", "Цены?"),
        ("item_first", "Цена? Старое исправление"),
    ):
        if item_id == "item_second":
            await h._cp_run_caller_intent(NotifyCallerSpeaking(True))
            await h._cp_run_caller_intent(NotifyCallerSpeaking(False))
        await _lifecycle_event(
            leg,
            {"type": "conversation.item.input_audio_transcription.completed", "item_id": item_id, "transcript": text},
        )
    offset = None if leg.name == "web" else 2000 - AUDIO.OFFSET_REWIND_MS
    await _assert_lifecycle_history(leg, db_session, [("Цены?", offset, None), ("Цены?", offset, None)])
    assert h._launch_control_decision.call_count == 3


@LEGS
@pytest.mark.parametrize("realtime", [CascadeProvider])
async def test_a_new_spoken_repetition_is_not_a_late_revision(make_leg, realtime, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h.realtime = realtime()
    for item in ("item_original", "item_repeat"):
        await h._cp_run_caller_intent(NotifyCallerSpeaking(True))
        await h._cp_run_caller_intent(NotifyCallerSpeaking(False))
        await _lifecycle_event(
            leg,
            {"type": "conversation.item.input_audio_transcription.completed", "item_id": item, "transcript": "Цена?"},
        )
        h._cp_mark_turn_answered(h._cp_caller_turns, None)
    offset = None if leg.name == "web" else 2000 - AUDIO.OFFSET_REWIND_MS
    await _assert_lifecycle_history(leg, db_session, [("Цена?", offset, None), ("Цена?", offset, None)])


@LEGS
@pytest.mark.parametrize("latest", ["нужно десять лицензий", "нет, пять лицензий"])
@pytest.mark.parametrize("delayed", [False, True])
async def test_delayed_words_and_a_spoken_repeat_reach_persisted_history(
    make_leg,
    latest,
    delayed,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h._cp_launch_kb_prefetch = Mock()
    first = "нужно десять лицензий"
    await spoken_turn(h, 3.5, 0.99)
    if delayed:
        await spoken_turn(h, 3.5, 0.99)
    await transcribe(leg, first, CallerInput(None).identity)
    assert len(h._cp_replay.segments()) == int(delayed)
    if not delayed:
        await spoken_turn(h, 3.5, 0.99)
    await transcribe(leg, latest, CallerInput(None).identity)
    await h._cp_drain_history()

    expected = [first, latest]
    await _assert_lifecycle_history(
        leg,
        db_session,
        [(text, message.audio_offset_ms, None) for text, message in zip(expected, h.state.messages, strict=True)],
    )
    assert h._launch_control_decision.call_count == 2
    assert h._cp_replay.buffered_seconds() == 0.0


@LEGS
async def test_a_long_explanation_survives_replay_eviction_without_funding_the_next_turn(
    make_leg,
    lifecycle_leg,
    db_session,
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h._cp_launch_kb_prefetch = Mock()
    explanation = ("Расскажу подробно, что произошло с нашим заказом и почему нужна ваша помощь. " * 16)[:1100]
    followup = "А сколько это стоит?"

    await spoken_turn(h, 60.0, 0.99)
    assert h._cp_replay.buffered_seconds() <= 30.0
    await transcribe(leg, explanation, CallerInput(None).identity)
    await h._cp_drain_history()
    assert [row.content for row in h.state.messages] == [explanation]
    await _assert_lifecycle_history(leg, db_session, [(explanation, h.state.messages[0].audio_offset_ms, None)])

    await answer(leg, ANSWER)
    await spoken_turn(h, 0.2, 0.99)
    await transcribe(
        leg, "Подскажите пожалуйста сколько стоит стрижка вместе с окрашиванием", CallerInput(None).identity
    )
    await spoken_turn(h, 2.0, 0.99)
    await transcribe(leg, followup, CallerInput(None).identity)
    await h._cp_drain_history()

    assert [row.content for row in h.state.messages if row.speaker is SpeakerEnum.CALLER] == [explanation, followup]
    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    await _assert_lifecycle_history(
        leg,
        db_session,
        [(row.content, row.audio_offset_ms, row.citations) for row in h.state.messages],
    )


@LEGS
async def test_delayed_input_does_not_spend_the_next_commits_speech_allowance(make_leg, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h._cp_launch_kb_prefetch = Mock()
    first = "мне нужен мастер на завтра"
    followup = "а подскажите пожалуйста сколько стоит стрижка вместе с окрашиванием"
    await spoken_turn(h, 2.0, 0.99)
    await spoken_turn(h, 0.6, 0.99)
    await transcribe(leg, first, CallerInput(None).identity)
    assert len(h._cp_replay.segments()) == 1
    await spoken_turn(h, 4.0, 0.99)
    followup_speech_ms = (h._cp_replay._commits[-1].speech_seconds - h._cp_replay._commits[-2].speech_seconds) * 1000
    assert followup_speech_ms >= 4000
    await transcribe(leg, "да", CallerInput(None).identity)
    assert len(h._cp_replay.segments()) == 1
    await transcribe(leg, followup, CallerInput(None).identity)
    await h._cp_drain_history()

    await _assert_lifecycle_history(
        leg,
        db_session,
        [
            (text, message.audio_offset_ms, None)
            for text, message in zip((first, "да", followup), h.state.messages, strict=True)
        ],
    )
    assert h._launch_control_decision.call_args.args[0][-1].content == followup
    assert h._cp_open_span_forwarded_ms == pytest.approx(followup_speech_ms)
    assert len(h._cp_replay.segments()) == 0


@LEGS
async def test_incomplete_or_oversized_native_input_requests_repetition_without_authorizing_actions(
    make_leg,
    lifecycle_leg,
    db_session,
    subtests,
):
    for raw, incomplete in (
        ("новый текст " * (MAX_TRANSCRIPT_CHARS // 10), False),
        ("нет " + FIRST + " совершенно другое начало " + FAREWELL, True),
    ):
        with subtests.test(oversized=len(raw) > MAX_TRANSCRIPT_CHARS):
            leg = await lifecycle_leg(make_leg)
            h = leg.h
            h.realtime = CascadeProvider()
            await transcribe(leg, FIRST, CallerInput(None).identity)
            await answer(leg, ANSWER)
            await transcribe(leg, "Есть парковка?", CallerInput(None).identity)
            await answer(leg, "Да, бесплатная.")
            history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
            h._launch_control_decision.reset_mock()
            h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
            h._cp_synthesize_reengagement = AsyncMock(return_value=SynthesizedSpeech(b"\x01\x00" * 1200, ()))

            await _lifecycle_event(
                leg,
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "item_id": CallerInput(None).identity,
                    "transcript": raw,
                    "incomplete": incomplete,
                },
            )
            await h._cp_await_tail()
            await h._cp_drain_history()

            h._launch_control_decision.assert_not_called()
            assert h._cp_compensations[CompensationEnum.TRANSCRIPT_AMBIGUOUS.value] == 1
            assert h.state.messages[-1].content == CALLER_REPEAT_LINE
            offset = h.state.messages[-1].audio_offset_ms
            await _assert_lifecycle_history(leg, db_session, [*history, (CALLER_REPEAT_LINE, offset, None)])
            await _lifecycle_event(leg, native_response_created(h, "resp_uncertain"))
            await _lifecycle_event(leg, _lifecycle_audio("resp_uncertain"))
            assert "resp_uncertain" not in h._cp_response_origins
            h._cp_on_caller_speech()
            await transcribe(leg, "Можно узнать ваш адрес?", CallerInput(None).identity)
            assert h._launch_control_decision.call_args.args[0][-1].content == "Можно узнать ваш адрес?"


@LEGS
async def test_replaced_socket_cannot_supply_new_speech_or_responses(make_leg, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    replacement = _Tape([])

    class ReplacedSocket(_Tape):
        async def _iter(self):
            h.provider_ws = replacement
            async for raw in super()._iter():
                yield raw

    h.provider_ws = ReplacedSocket(
        [
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "item_id": "item_old",
                "transcript": "Перезвоните завтра",
            },
            {"type": "response.created", "response": {"id": "resp_old"}},
            _lifecycle_audio("resp_old"),
            _lifecycle_done("resp_old", "Перезвоню завтра"),
        ]
    )
    h._cp_record_response_usage = AsyncMock()
    if leg.name == "telephony":
        h.lifecycle_manager.wait_for_playback_then_hangup = AsyncMock()
    await h._cp_pump_provider()
    ended_by_the_replacement = (
        [(PROVIDER_SESSION_CLOSED_MESSAGE, None, None), (MessageBuilder.hangup_request_message(1).content, None, None)]
        if leg.name == "telephony"
        else []
    )
    await _assert_lifecycle_history(leg, db_session, ended_by_the_replacement)
    assert not h._cp_response_origins
    h._launch_control_decision.assert_not_called()
    h._cp_record_response_usage.assert_awaited_once()


@LEGS
@pytest.mark.parametrize("change", ["none", "caller", "assistant", "socket", "end"])
async def test_native_hold_receipt_cannot_extend_silence_in_a_replacement_context(
    make_leg, change, lifecycle_leg, db_session
):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h._cp_spawn_control_tail = type(h)._cp_spawn_control_tail.__get__(h)
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn("Подождите, посмотрю календарь", TurnPlacementEnum.NEW_TURN, None, False)
    history = [(message.content, message.audio_offset_ms, message.citations) for message in h.state.messages]
    response_id = "resp_native_hold"
    await _lifecycle_event(leg, native_response_created(h, response_id))
    receipt = _lifecycle_done(response_id, "")
    receipt["response"]["output"] = []
    receipt["control"] = {"action": "stay", "target": None, "actions": [], "intent": "hold"}
    h._cp_tail_lock = asyncio.Lock()
    await h._cp_tail_lock.acquire()
    try:
        await _lifecycle_event(leg, receipt)
        assert h._cp_caller_intent is CallerIntentEnum.HOLD
        assert not h._cp_holding
        decision = h._cp_response_origins[response_id].control
        assert decision is not None and decision.intent is CallerIntentEnum.HOLD
        match change:
            case "caller":
                h._cp_on_caller_speech()
            case "assistant":
                h._cp_tool_generation = Mock(return_value=h._cp_tool_generation() + 1)
            case "socket":
                h.provider_ws = _Tape([])
            case "end":
                h.state.finalized = True
    finally:
        h._cp_tail_lock.release()
    await h._cp_await_tail()
    assert h._cp_response_origins[response_id].control is decision
    assert h._cp_holding is (change == "none")
    assert (h._cp_compensations or {}).get(CompensationEnum.HOLD_GRANTED.value, 0) == int(change == "none")
    if change == "none":
        assert h.debt.answered_turn == h._cp_caller_turns
    else:
        assert h.debt.answered_turn != h._cp_caller_turns
    await _assert_lifecycle_history(leg, db_session, history)


@LEGS
async def test_a_two_commit_turn_does_not_make_the_next_spoken_turn_ambiguous(make_leg, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    await transcribe(leg, "Сначала помогите", CallerInput(None).identity)
    h._cp_on_caller_speech()
    await transcribe(leg, "с ошибкой семнадцать в приложении", CallerInput(None).identity)
    await answer(leg, "Отключите VPN и перезапустите приложение.")
    await h._cp_drain_history()
    history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
    h._launch_control_decision.reset_mock()

    h._cp_on_caller_speech()
    input_id = CallerInput(None).identity
    for transcript in (
        "Вернёмся к покупке. Напомните цену за тринадцать лицензий",
        "Вернёмся к покупке. Напомните цену за тринадцать лицензий в месяц",
        "Вернёмся к покупке. Напомните цену за девять лицензий в месяц",
    ):
        await transcribe(leg, transcript, input_id)
        await h._cp_await_tail()

        assert CompensationEnum.TRANSCRIPT_AMBIGUOUS.value not in (h._cp_compensations or {})
        assert h._launch_control_decision.call_args.args[0][-1].content == transcript
        offset = h.state.messages[-1].audio_offset_ms
        await _assert_lifecycle_history(leg, db_session, [*history, (transcript, offset, None)])
