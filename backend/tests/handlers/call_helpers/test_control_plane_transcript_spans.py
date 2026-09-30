import asyncio
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from src.ai.agents.control_agent import CallerIntentEnum, ControlAction
from src.ai.control import ControlOutcome, IntentOutcome
from src.enums.telephony import SpeakerEnum, TurnPlacementEnum
from src.handlers.call import PROVIDER_SESSION_CLOSED_MESSAGE
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.constants import AUDIO
from src.handlers.call_helpers.lines import CALLER_REPEAT_LINE, IDLE_REENGAGE_LINE
from src.handlers.call_helpers.messages import MAX_TRANSCRIPT_CHARS, MessageBuilder
from src.handlers.call_helpers.realtime_provider import OpenAIRealtimeProvider, YandexRealtimeProvider
from src.handlers.call_helpers.response_output import ResponsePurposeEnum
from src.handlers.call_helpers.state import HeardSourceEnum
from src.infrastructure.speechkit import SynthesizedSpeech
from src.services.knowledge_backends import KbAnswer
from tests.handlers._parity import TEAM_LEG_IDS, TEAM_LEGS, _assert_lifecycle_history
from tests.handlers._replay import _lifecycle_audio, _lifecycle_done, _lifecycle_event, _Tape
from tests.handlers._turn_replay import spoken_turn

LEGS = pytest.mark.parametrize("make_leg", TEAM_LEGS, ids=TEAM_LEG_IDS)

FIRST = "ну я спросил про партнерскую программу у меня сеть салонов стоматологии как подключить мою срм"
REVISED = FIRST.replace("сеть салонов", "сеть с салонов")
ANSWER = "Подключить CRM можно через интеграции в личном кабинете."
FAREWELL = "я понял на этом все спасибо пока"


async def transcribe(leg, text):
    leg.h.realtime = YandexRealtimeProvider()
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
        (first.removesuffix("а"), "item_reissued_revision", False),
        (first.removesuffix("а"), "item_reissued_revision", True),
        (first + " сегодня", "item_open_revision", False),
        ("нужно пять лицензий, не десять", "item_open_revision", False),
    ):
        with subtests.test(latest=latest, item_id=item_id, new_onset=new_onset):
            leg = await lifecycle_leg(make_leg)
            h = leg.h
            h.realtime = YandexRealtimeProvider()
            h._cp_launch_kb_prefetch = Mock()
            h._cp_launch_kb_speculation = Mock()
            for index, text in enumerate((first, latest)):
                if index and new_onset:
                    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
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
                    await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
                case "reply":
                    await answer(leg, "Десять лицензий, верно?")
                case "reconnect":
                    replacement = _Tape([])
                    monkeypatch.setattr(
                        control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement)
                    )
                    await h._cp_reconnect_session()
            await h._cp_drain_history()
            history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
            await _lifecycle_event(leg, {**event, "transcript": latest})

            offset = None if leg.name == "web" else int(h.clock.now() * 1000) - AUDIO.OFFSET_REWIND_MS
            await _assert_lifecycle_history(leg, db_session, [*history, (latest, offset, None)])
            assert h._launch_control_decision.call_args.args[0][-1].content == latest


@LEGS
async def test_a_reissued_asr_item_uses_the_observed_speech_boundary(make_leg, lifecycle_leg, db_session, subtests):
    first = "да я здесь подскажите сколько стоит мой номер"
    latest = "да я здесь подскажите сколько стоит маникюр"
    for new_speech in (False, True):
        with subtests.test(new_speech=new_speech):
            leg = await lifecycle_leg(make_leg)
            await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
            await transcribe(leg, first)
            if new_speech:
                await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
            await transcribe(leg, latest)

            offset = None if leg.name == "web" else 2000 - AUDIO.OFFSET_REWIND_MS
            expected = [(first, offset, None)] if new_speech else []
            await _assert_lifecycle_history(leg, db_session, [*expected, (latest, offset, None)])
            assert leg.h._launch_control_decision.call_args.args[0][-1].content == latest


@LEGS
async def test_new_speech_consumes_the_previous_span_before_an_assistant_answer(make_leg, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    first = "попросите пожалуйста перезвонить мне на другой номер как можно скорее"
    next_turn = "я продиктую восемь ноль ноль ноль девятьсот пятьдесят три"
    raw = ""
    expected = []
    offset = None if leg.name == "web" else 2000 - AUDIO.OFFSET_REWIND_MS
    for text in (first, next_turn, next_turn):
        await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
        raw = f"{raw} {text}".strip()
        await transcribe(leg, raw)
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
            backend.answer = AsyncMock(return_value=KbAnswer(reply))
            monkeypatch.setattr(control_plane_module, "get_knowledge_backend", Mock(return_value=backend))
            monkeypatch.setattr(control_plane_module.CostService, "record_chat_completion", AsyncMock())
            speech = SynthesizedSpeech(b"\x01\x00" * 2400, ())
            h._cp_synthesize_line = AsyncMock(return_value=speech)
            h._cp_synthesize_reengagement = AsyncMock(return_value=speech)
            raw = ""
            for segment in segments:
                await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
                await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_stopped"})
                raw = f"{raw} {segment}".strip()
                await transcribe(leg, raw)
                await h._cp_kb_speculation

            assert h._cp_pending_caller_text() == query
            assert backend.search.await_args.args == ("vs-segmented", query)
            assert backend.answer.await_args.args[1] == query
            assert await h._cp_answer_off_band(h.provider_ws, query, "")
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

            await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
            assert h._cp_pending_caller_text() is None
            await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_stopped"})
            next_question = "А по воскресеньям вы работаете?"
            await transcribe(leg, f"{raw} {next_question}")
            await h._cp_kb_speculation
            assert backend.search.await_args.args == ("vs-segmented", next_question)
            assert h._cp_pending_caller_text() == next_question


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
    assert h._cp_caller_transcript.consumed == FIRST
    replacement = _Tape([])
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))

    await h._cp_reconnect_session()
    assert h.provider_ws is replacement
    await transcribe(leg, FIRST)

    assert h._launch_control_decision.call_args.args[0][-1].content == FIRST
    offset = None if leg.name == "web" else int(h.clock.now() * 1000) - AUDIO.OFFSET_REWIND_MS
    await _assert_lifecycle_history(leg, db_session, [*history, (FIRST, offset, None)])


@LEGS
@pytest.mark.parametrize("initial", ["", FIRST])
async def test_cumulative_echo_is_not_published_as_new_caller_speech(make_leg, initial, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    if initial:
        await transcribe(leg, initial)
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    h._cp_synthesize_reengagement = AsyncMock(return_value=SynthesizedSpeech(b"\x02\x00" * 1200, ()))
    await h._cp_play_reengagement(IDLE_REENGAGE_LINE, HeardSourceEnum.CHECK_IN, ResponsePurposeEnum.CONTROL)
    await h._cp_drain_history()
    history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
    assert [row[0] for row in history] == ([initial] if initial else []) + [IDLE_REENGAGE_LINE]
    turn = h._cp_caller_turns

    raw = f"{REVISED if initial else ''} {IDLE_REENGAGE_LINE}".strip()
    await transcribe(leg, raw)

    assert h._cp_caller_turns == turn
    await _assert_lifecycle_history(leg, db_session, history)

    await transcribe(leg, f"{raw} {FAREWELL}")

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


@LEGS
@pytest.mark.parametrize("realtime", [OpenAIRealtimeProvider, YandexRealtimeProvider])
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
            await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
        await _lifecycle_event(
            leg,
            {"type": "conversation.item.input_audio_transcription.completed", "item_id": item_id, "transcript": text},
        )
    offset = None if leg.name == "web" else 2000 - AUDIO.OFFSET_REWIND_MS
    await _assert_lifecycle_history(leg, db_session, [("Цены?", offset, None), ("Цены?", offset, None)])
    assert h._launch_control_decision.call_count == 3


@LEGS
@pytest.mark.parametrize("realtime", [OpenAIRealtimeProvider, YandexRealtimeProvider])
async def test_a_new_spoken_repetition_is_not_a_late_revision(make_leg, realtime, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h.realtime = realtime()
    for item in ("item_original", "item_repeat"):
        await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_started"})
        await _lifecycle_event(leg, {"type": "input_audio_buffer.speech_stopped"})
        await _lifecycle_event(
            leg,
            {"type": "conversation.item.input_audio_transcription.completed", "item_id": item, "transcript": "Цена?"},
        )
        h._cp_mark_turn_answered(h._cp_caller_turns)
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
    h._cp_provider_vad_forced = False
    h._cp_launch_kb_prefetch = Mock()
    h._cp_launch_kb_speculation = Mock()
    first = "нужно десять лицензий"
    await spoken_turn(h, 3.5, 0.99)
    if delayed:
        await spoken_turn(h, 3.5, 0.99)
    await transcribe(leg, first)
    assert len(h._cp_replay.segments()) == int(delayed)
    if not delayed:
        await spoken_turn(h, 3.5, 0.99)
    await transcribe(leg, f"{first} {latest}")
    await h._cp_drain_history()

    expected = [f"{first} {latest}"] if delayed else [first, latest]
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
    h._cp_provider_vad_forced = False
    h._cp_launch_kb_prefetch = Mock()
    h._cp_launch_kb_speculation = Mock()
    explanation = ("Расскажу подробно, что произошло с нашим заказом и почему нужна ваша помощь. " * 16)[:1100]
    followup = "А сколько это стоит?"

    await spoken_turn(h, 60.0, 0.99)
    assert h._cp_replay.buffered_seconds() <= 30.0
    await transcribe(leg, explanation)
    await h._cp_drain_history()
    assert [row.content for row in h.state.messages] == [explanation]
    await _assert_lifecycle_history(leg, db_session, [(explanation, h.state.messages[0].audio_offset_ms, None)])

    await answer(leg, ANSWER)
    await spoken_turn(h, 0.2, 0.99)
    await transcribe(leg, "Подскажите пожалуйста сколько стоит стрижка вместе с окрашиванием")
    await spoken_turn(h, 2.0, 0.99)
    await transcribe(leg, followup)
    await h._cp_drain_history()

    assert [row.content for row in h.state.messages if row.speaker is SpeakerEnum.CALLER] == [explanation, followup]
    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    await _assert_lifecycle_history(
        leg,
        db_session,
        [(row.content, row.audio_offset_ms, row.citations) for row in h.state.messages],
    )


@LEGS
async def test_coalesced_words_do_not_spend_the_followup_speech_allowance(make_leg, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    h._cp_provider_vad_forced = False
    h._cp_launch_kb_prefetch = Mock()
    h._cp_launch_kb_speculation = Mock()
    first = "мне нужен мастер на завтра"
    followup = "а подскажите пожалуйста сколько стоит стрижка вместе с окрашиванием"
    await spoken_turn(h, 2.0, 0.99)
    await spoken_turn(h, 0.6, 0.99)
    await transcribe(leg, first)
    assert len(h._cp_replay.segments()) == 1
    await spoken_turn(h, 4.0, 0.99)
    await transcribe(leg, f"{first} {followup}")
    await h._cp_drain_history()

    await _assert_lifecycle_history(
        leg,
        db_session,
        [
            (text, message.audio_offset_ms, None)
            for text, message in zip((first, followup), h.state.messages, strict=True)
        ],
    )
    assert h._launch_control_decision.call_args.args[0][-1].content == followup
    assert h._cp_open_span_forwarded_ms < 1000
    assert len(h._cp_replay.segments()) == 1


@LEGS
async def test_uncertain_cumulative_boundary_requests_repetition_without_replaying_actions(
    make_leg,
    lifecycle_leg,
    db_session,
    subtests,
):
    for raw in (
        "новый текст " * (MAX_TRANSCRIPT_CHARS // 10),
        "нет " + FIRST + " совершенно другое начало " + FAREWELL,
    ):
        with subtests.test(oversized=len(raw) > MAX_TRANSCRIPT_CHARS):
            leg = await lifecycle_leg(make_leg)
            h = leg.h
            h.realtime = YandexRealtimeProvider()
            await transcribe(leg, FIRST)
            await answer(leg, ANSWER)
            await transcribe(leg, f"{FIRST} Есть парковка?")
            await answer(leg, "Да, бесплатная.")
            history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
            h._launch_control_decision.reset_mock()
            h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
            h._cp_synthesize_reengagement = AsyncMock(return_value=SynthesizedSpeech(b"\x01\x00" * 1200, ()))

            await transcribe(leg, raw)
            await h._cp_await_tail()
            await h._cp_drain_history()

            h._launch_control_decision.assert_not_called()
            assert h._cp_compensations[CompensationEnum.TRANSCRIPT_AMBIGUOUS.value] == 1
            assert h.state.messages[-1].content == CALLER_REPEAT_LINE
            offset = h.state.messages[-1].audio_offset_ms
            await _assert_lifecycle_history(leg, db_session, [*history, (CALLER_REPEAT_LINE, offset, None)])
            await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_uncertain"}})
            await _lifecycle_event(leg, _lifecycle_audio("resp_uncertain"))
            assert "resp_uncertain" not in h._cp_response_origins
            h._cp_on_caller_speech()
            await transcribe(leg, "Можно узнать ваш адрес?")
            assert h._launch_control_decision.call_args.args[0][-1].content == "Можно узнать ваш адрес?"


@LEGS
async def test_repeating_an_ambiguous_snapshot_establishes_a_new_spoken_boundary(make_leg, lifecycle_leg):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    await transcribe(leg, FIRST)
    await answer(leg, ANSWER)
    await transcribe(leg, f"{FIRST} Есть парковка?")
    await answer(leg, "Да, бесплатная.")
    repeated = "Расскажите про доставку"
    await transcribe(leg, repeated)
    await h._cp_await_tail()
    assert h._cp_compensations[CompensationEnum.TRANSCRIPT_AMBIGUOUS.value] == 1
    h._launch_control_decision.reset_mock()

    h._cp_on_caller_speech()
    await transcribe(leg, repeated)

    assert h._launch_control_decision.call_args.args[0][-1].content == repeated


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
async def test_late_intent_cannot_extend_silence_in_a_replacement_context(make_leg, change, lifecycle_leg, monkeypatch):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    entered, release = asyncio.Event(), asyncio.Event()

    async def classify(*args):
        entered.set()
        await release.wait()
        return ControlOutcome(ControlAction.STAY, None, None, intent=CallerIntentEnum.HOLD)

    monkeypatch.setattr(control_plane_module, "decide_action", classify)
    monkeypatch.setattr(
        control_plane_module,
        "decide_intent",
        AsyncMock(return_value=IntentOutcome(CallerIntentEnum.HOLD, 0.95, None, False)),
    )
    await h._cp_commit_caller_turn("Подождите, посмотрю календарь", TurnPlacementEnum.NEW_TURN)
    task = h._start_control(list(h.state.messages), False)
    try:
        await asyncio.wait_for(entered.wait(), 1)
        match change:
            case "caller":
                h._cp_on_caller_speech()
            case "assistant":
                h._cp_tool_generation = Mock(return_value=h._cp_tool_generation() + 1)
            case "socket":
                h.provider_ws = _Tape([])
            case "end":
                h.state.finalized = True
        release.set()
        await task
        assert h._cp_holding is (change == "none")
        assert h._cp_caller_intent is (CallerIntentEnum.HOLD if change == "none" else CallerIntentEnum.UNKNOWN)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


@LEGS
async def test_a_two_commit_turn_does_not_make_the_next_spoken_turn_ambiguous(make_leg, lifecycle_leg, db_session):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    await transcribe(leg, "Сначала помогите")
    h._cp_on_caller_speech()
    await transcribe(leg, "Сначала помогите с ошибкой семнадцать в приложении")
    await answer(leg, "Отключите VPN и перезапустите приложение.")
    await h._cp_drain_history()
    history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
    h._launch_control_decision.reset_mock()

    h._cp_on_caller_speech()
    for transcript in (
        "Вернёмся к покупке. Напомните цену за тринадцать лицензий",
        "Вернёмся к покупке. Напомните цену за тринадцать лицензий в месяц",
        "Вернёмся к покупке. Напомните цену за девять лицензий в месяц",
    ):
        await transcribe(leg, transcript)
        await h._cp_await_tail()

        assert CompensationEnum.TRANSCRIPT_AMBIGUOUS.value not in (h._cp_compensations or {})
        assert h._launch_control_decision.call_args.args[0][-1].content == transcript
        offset = h.state.messages[-1].audio_offset_ms
        await _assert_lifecycle_history(leg, db_session, [*history, (transcript, offset, None)])
