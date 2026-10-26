import asyncio
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from src.enums.assistant import EndpointReasonEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers import cascade
from src.handlers.call_helpers.caller_turn_engine import (
    CommitCallerTurn,
    ForwardCallerAudio,
    NotifyCallerSpeaking,
    RequestReply,
)
from src.handlers.call_helpers.cascade import CallerInput, CascadeSession
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.control_plane import WORDS_WAIT_MS
from src.handlers.call_helpers.provider import provider_event
from src.infrastructure.transcription import TranscriptUpdate
from src.models.message import Message
from src.services.cost_tracking import CostService
from tests.handlers._factories import (
    DrivenClock,
    drain_handlers,
    make_call_handler,
    make_web_handler,
    native_response_created,
)
from tests.handlers._parity import ParityLeg
from tests.handlers._replay import _lifecycle_audio, _lifecycle_done, _lifecycle_event

QUESTION = "сколько бесплатных минут я получу после регистрации"

LEGS = pytest.mark.parametrize("factory", [make_call_handler, make_web_handler], ids=["telephony", "web"])


def quiet(handler):
    handler.update_call_messages = AsyncMock(return_value=True)
    handler._launch_control_decision = Mock()
    handler._deliver_released_audio = AsyncMock(return_value=(True, None))
    handler._cp_launch_kb_prefetch = Mock()
    handler._cp_compensate = Mock(wraps=handler._cp_compensate)
    handler.provider_ws.reply = None
    return handler


def sent(handler) -> list[dict]:
    return [provider_event(call.args[0]) for call in handler.provider_ws.send.call_args_list]


def retractions(handler) -> list[str]:
    return [
        call.args[1]
        for call in handler._cp_compensate.call_args_list
        if call.args[0] is CompensationEnum.WORDLESS_TURN_RETRACTED
    ]


async def commit(handler) -> str:
    rate = handler._cp_audio_rate
    frames = (b"\x10\x27" * (rate // 50),) * 100
    await handler._cp_run_caller_intent(ForwardCallerAudio(frames, rate, len(frames)))
    input_id = (
        handler.provider_ws.input.identity
        if isinstance(handler.provider_ws, CascadeSession)
        else CallerInput(None).identity
    )
    await handler._cp_run_caller_intent(CommitCallerTurn(EndpointReasonEnum.MODEL, 0.99, 1.0, 0, False, None))
    return input_id


async def request(handler) -> None:
    await handler._cp_run_caller_intent(RequestReply(False))
    await asyncio.gather(*handler._caller_side_tasks)


async def reply_created(handler, response_id: str) -> None:
    await handler._cp_dispatch_provider_event(native_response_created(handler, response_id))


async def transcribe(handler, text: str, input_id: str) -> None:
    await handler._cp_dispatch_provider_event(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": input_id,
            "content_index": 0,
            "transcript": text,
        }
    )


async def spoke(handler) -> None:
    await handler._cp_run_caller_intent(NotifyCallerSpeaking(True))
    await handler._cp_run_caller_intent(NotifyCallerSpeaking(False))


@LEGS
async def test_a_reply_to_a_commit_without_words_is_held_and_then_dropped_on_both_legs(factory):
    handler = quiet(factory(clock=DrivenClock()))

    await commit(handler)
    await request(handler)
    assert [frame["type"] for frame in sent(handler)] == ["input_audio_buffer.commit", "response.create"]
    await reply_created(handler, "resp-1")

    assert handler.turn.awaiting_words is True
    assert handler.turn.gate_audio("item-1", "AAAA") == []
    assert handler.turn.held_deltas == ["AAAA"]
    turn = handler._cp_caller_turns
    await handler._words_task

    handler._deliver_released_audio.assert_not_awaited()
    assert handler.turn.awaiting_words is False
    assert handler.turn.held_deltas == []
    assert retractions(handler) == [f"turn={turn} no_transcript"]
    truncates = [frame for frame in sent(handler) if frame["type"] == "conversation.item.truncate"]
    assert truncates == [
        {
            "type": "conversation.item.truncate",
            "item_id": "item-1",
            "content_index": 0,
            "audio_end_ms": 0,
        }
    ]


@LEGS
async def test_a_transcript_that_arrives_after_the_drop_is_answered_at_once(factory):
    handler = quiet(factory(clock=DrivenClock()))
    input_id = await commit(handler)
    await request(handler)
    await reply_created(handler, "resp-1")
    handler.turn.gate_audio("item-1", "AAAA")
    await handler._words_task

    await transcribe(handler, QUESTION, input_id)
    await asyncio.gather(*handler._caller_side_tasks)

    assert [frame["type"] for frame in sent(handler)].count("response.create") == 2
    assert handler.turn.awaiting_words is False


@LEGS
async def test_the_held_reply_is_released_the_moment_the_callers_words_arrive(factory):
    handler = quiet(factory(clock=DrivenClock()))

    input_id = await commit(handler)
    await request(handler)
    await reply_created(handler, "resp-1")
    assert handler.turn.gate_audio("item-1", "AAAA") == []
    await transcribe(handler, QUESTION, input_id)

    handler._deliver_released_audio.assert_awaited_once()
    released = handler._deliver_released_audio.await_args.args[0]
    assert [intent.delta for intent in released] == ["AAAA"]
    assert handler.turn.awaiting_words is False
    await asyncio.sleep(0)
    assert handler._words_task.done()
    assert retractions(handler) == []


@LEGS
async def test_words_that_land_between_the_request_and_the_reply_hold_nothing(factory):
    handler = quiet(factory(clock=DrivenClock()))

    input_id = await commit(handler)
    await request(handler)
    await transcribe(handler, QUESTION, input_id)
    await reply_created(handler, "resp-1")

    assert handler.turn.awaiting_words is False
    assert handler.turn.gate_audio("item-1", "AAAA") is None
    assert handler._words_task is None


@LEGS
async def test_a_transcript_that_arrives_before_the_request_holds_nothing(factory):
    handler = quiet(factory(clock=DrivenClock()))

    input_id = await commit(handler)
    await transcribe(handler, QUESTION, input_id)
    await request(handler)
    await reply_created(handler, "resp-1")

    assert handler.turn.awaiting_words is False
    assert handler.turn.gate_audio("item-1", "AAAA") is None
    assert handler._words_task is None


@LEGS
async def test_a_reply_nobody_committed_for_is_never_held(factory):
    handler = quiet(factory(clock=DrivenClock()))

    await handler._cp_send_provider(handler.provider_ws, {"type": "response.create"})
    await reply_created(handler, "resp-greeting")

    assert handler.turn.awaiting_words is False
    assert handler.turn.gate_audio("item-0", "AAAA") is None


@LEGS
async def test_an_empty_transcript_during_the_hold_retracts_the_turn_once(factory):
    handler = quiet(factory(clock=DrivenClock()))

    input_id = await commit(handler)
    await request(handler)
    await reply_created(handler, "resp-1")
    assert handler.turn.gate_audio("item-1", "AAAA") == []
    turn = handler._cp_caller_turns
    await transcribe(handler, "", input_id)

    handler._deliver_released_audio.assert_not_awaited()
    assert handler.turn.awaiting_words is False
    assert retractions(handler) == [f"turn={turn} empty_transcript"]
    await asyncio.sleep(0)
    assert handler._words_task.done()


@LEGS
async def test_a_late_revision_of_a_closed_item_leaves_the_next_turns_hold_armed(factory):
    handler = quiet(factory(clock=DrivenClock()))
    input_ids = []
    for words in ("Сколько стоит подключение?", QUESTION):
        await spoke(handler)
        input_id = await commit(handler)
        input_ids.append(input_id)
        await transcribe(handler, words, input_id)
    await spoke(handler)
    input_id = await commit(handler)
    await request(handler)

    await transcribe(handler, "Сколько стоит подключение к телефонии?", input_ids[0])
    await reply_created(handler, "resp-3")

    assert handler.turn.awaiting_words is True
    assert handler.turn.gate_audio("item-3", "AAAA") == []
    assert retractions(handler) == []
    await transcribe(handler, "А по времени?", input_id)
    assert handler.turn.awaiting_words is False
    released = handler._deliver_released_audio.await_args.args[0]
    assert [intent.delta for intent in released] == ["AAAA"]


@LEGS
@pytest.mark.parametrize("wordless", ["", "…"], ids=["empty", "junk"])
async def test_a_wordless_transcript_no_commit_of_ours_awaited_leaves_the_owed_answer_alone(factory, wordless):
    handler = quiet(factory(clock=DrivenClock()))
    handler.clock.advance(1)
    input_id = await commit(handler)
    await request(handler)
    await transcribe(handler, QUESTION, input_id)
    await reply_created(handler, "resp-1")
    await handler._cp_send_provider(handler.provider_ws, {"type": "response.create"})

    await transcribe(handler, wordless, CallerInput(None).identity)

    assert retractions(handler) == []
    assert handler.debt.owed
    assert handler.debt.answered_turn != handler._cp_caller_turns


@LEGS
@pytest.mark.parametrize("completed,drained", [(False, False), (True, False), (True, True)])
async def test_restored_debt_after_wordless_input_retains_its_bounded_recovery(
    factory,
    lifecycle_leg,
    db_session,
    completed,
    drained,
):
    name = "telephony" if factory is make_call_handler else "web"
    leg = await lifecycle_leg(lambda clock: ParityLeg(name, quiet(factory(clock=clock))))
    handler = leg.h
    input_id = await commit(handler)
    await request(handler)
    await transcribe(handler, QUESTION, input_id)
    await handler._cp_drain_history()
    await reply_created(handler, "resp_question")
    if completed:
        audio = _lifecycle_audio("resp_question")
        audio["delta"] = base64.b64encode(b"\x10\x27" * 24000 * 4).decode()
        await _lifecycle_event(leg, audio)
        await _lifecycle_event(leg, _lifecycle_done("resp_question", "После регистрации получите шестьдесят минут."))
        await handler._cp_await_tail()
        assert handler.debt.answered_by is handler._cp_response_origins["resp_question"]
        if drained:
            handler.clock.advance(10)
        assert handler.turn.still_reaching_the_caller() is not drained
    before = sum(frame["type"] == "response.create" for frame in sent(handler))

    await spoke(handler)
    input_id = await commit(handler)
    await request(handler)
    await transcribe(handler, "", input_id)
    await asyncio.gather(*handler._caller_side_tasks)
    await handler._cp_drain_history()

    assert handler._cp_last_caller_text() == QUESTION
    if name == "telephony":
        assert (
            await db_session.execute(
                select(Message.content)
                .where(Message.call_id == handler.call.id, Message.speaker == SpeakerEnum.CALLER)
                .order_by(Message.sequence)
            )
        ).scalars().all() == [QUESTION]
    assert retractions(handler)
    if drained:
        assert not handler.debt.owed
        assert sum(frame["type"] == "response.create" for frame in sent(handler)) == before + 1
        return
    assert handler.debt.owed
    assert handler.debt.answered_turn != handler._cp_caller_turns
    requests_before = sum(frame["type"] == "response.create" for frame in sent(handler))
    assert requests_before == before + 2
    await handler._cp_redrive_answer(handler.provider_ws, {"type": "response.create"})
    assert sum(frame["type"] == "response.create" for frame in sent(handler)) == requests_before + 1
    assert "invariant_remedy_on_answered" not in (handler._cp_compensations or {})


@LEGS
@pytest.mark.parametrize("wordless", ["", "…"], ids=["empty", "junk"])
async def test_native_recognition_owns_the_words_deadline_until_its_input_is_resolved(
    factory,
    wordless,
    monkeypatch,
    quiet_handler,
    silent_line_synthesis,
):
    handler = quiet(quiet_handler(factory(clock=DrivenClock())))
    finished, release = asyncio.Event(), asyncio.Event()
    received = bytearray()

    class Recognizer:
        async def send(self, pcm):
            received.extend(pcm)

        async def finish(self):
            finished.set()

        async def __aiter__(self):
            await finished.wait()
            await release.wait()
            yield TranscriptUpdate(wordless, True)

    monkeypatch.setattr(cascade, "get_speech_transcriber", lambda: SimpleNamespace(open=lambda *args: Recognizer()))
    generation = Mock(side_effect=AssertionError("Wordless input cannot authorize generation"))
    synthesis = Mock(side_effect=AssertionError("Wordless input cannot authorize speech"))
    monkeypatch.setattr(cascade, "get_yandex_vector_store_client", generation)
    monkeypatch.setattr(cascade, "stream_speech", synthesis)
    monkeypatch.setattr(CostService, "record_cost", AsyncMock())
    session = CascadeSession(handler)
    handler.provider_ws = session
    await session.send(handler.realtime.build_session_update(handler.assistant_config, handler.system_message, []))
    events = []
    started, completed = asyncio.Event(), asyncio.Event()

    async def consume():
        async for event in session:
            events.append(event)
            await handler._cp_dispatch_provider_event(event)
            if event["type"] == "response.created":
                started.set()
            elif event["type"] == "response.done":
                completed.set()

    pump = asyncio.create_task(consume())
    try:
        input_id = await commit(handler)
        await request(handler)
        await asyncio.wait_for(started.wait(), 1)
        await asyncio.wait_for(finished.wait(), 1)
        reply = session.reply
        origin = handler._cp_response_origins[reply.identity]
        assert reply.recognized is session.recognized
        assert handler.realtime.owns_response_timeout(session, reply.identity)
        assert handler.turn.awaiting_words
        assert handler._words_task is None
        assert received
        handler.clock.advance(WORDS_WAIT_MS / 1000 + 0.1)
        await asyncio.sleep(0)
        assert not reply.recognized.done()
        assert handler.turn.awaiting_words and not origin.retired
        assert retractions(handler) == []
        handler._deliver_released_audio.assert_not_awaited()
        release.set()
        await asyncio.wait_for(completed.wait(), 1)
        await asyncio.wait_for(reply.task, 1)
        assert not handler.realtime.owns_response_timeout(session, reply.identity)
        assert not handler.turn.awaiting_words
        assert origin.retired
        assert len(retractions(handler)) == 1
        assert retractions(handler)[0].endswith("empty_transcript" if not wordless else "junk_transcript")
        transcription = next(event for event in events if event["type"].endswith("transcription.completed"))
        assert transcription["item_id"] == input_id
        assert transcription["transcript"] == wordless and not transcription["incomplete"]
        assert events[-1]["response"]["status"] == "cancelled"
        generation.assert_not_called()
        synthesis.assert_not_called()
        handler._deliver_released_audio.assert_not_awaited()
    finally:
        release.set()
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
        await drain_handlers([handler])
