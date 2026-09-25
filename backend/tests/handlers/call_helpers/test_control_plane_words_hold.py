import asyncio
from unittest.mock import AsyncMock, Mock

import orjson
import pytest

from src.enums.assistant import EndpointReasonEnum
from src.handlers.call_helpers.caller_turn_engine import (
    CommitCallerTurn,
    NotifyCallerSpeaking,
    ReplyKindEnum,
    RequestReply,
)
from src.handlers.call_helpers.compensation import CompensationEnum
from tests.handlers._factories import DrivenClock, make_call_handler, make_web_handler

QUESTION = "сколько бесплатных минут я получу после регистрации"

LEGS = pytest.mark.parametrize("factory", [make_call_handler, make_web_handler], ids=["telephony", "web"])


def quiet(handler):
    handler.update_call_messages = AsyncMock(return_value=True)
    handler._launch_control_decision = Mock()
    handler._deliver_released_audio = AsyncMock(return_value=(True, None))
    handler._cp_launch_kb_prefetch = Mock()
    handler._cp_launch_kb_speculation = Mock()
    handler._cp_compensate = Mock(wraps=handler._cp_compensate)
    return handler


def sent(handler) -> list[dict]:
    return [orjson.loads(call.args[0]) for call in handler.provider_ws.send.call_args_list]


def retractions(handler) -> list[str]:
    return [
        call.args[1]
        for call in handler._cp_compensate.call_args_list
        if call.args[0] is CompensationEnum.WORDLESS_TURN_RETRACTED
    ]


async def commit(handler) -> None:
    await handler._cp_run_caller_intent(CommitCallerTurn(EndpointReasonEnum.MODEL, 0.99, 1.0, 0, False))


async def request(handler) -> None:
    await handler._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    await asyncio.gather(*handler._caller_side_tasks)


async def reply_created(handler, response_id: str) -> None:
    await handler._cp_on_response_created({"type": "response.created", "response": {"id": response_id}})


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
    await commit(handler)
    await request(handler)
    await reply_created(handler, "resp-1")
    handler.turn.gate_audio("item-1", "AAAA")
    await handler._words_task

    await handler._cp_ingest_caller_transcript({"transcript": QUESTION})
    await asyncio.gather(*handler._caller_side_tasks)

    assert [frame["type"] for frame in sent(handler)].count("response.create") == 2
    assert handler.turn.awaiting_words is False


@LEGS
async def test_the_held_reply_is_released_the_moment_the_callers_words_arrive(factory):
    handler = quiet(factory(clock=DrivenClock()))

    await commit(handler)
    await request(handler)
    await reply_created(handler, "resp-1")
    assert handler.turn.gate_audio("item-1", "AAAA") == []
    await handler._cp_ingest_caller_transcript({"transcript": QUESTION})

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

    await commit(handler)
    await request(handler)
    await handler._cp_ingest_caller_transcript({"transcript": QUESTION})
    await reply_created(handler, "resp-1")

    assert handler.turn.awaiting_words is False
    assert handler.turn.gate_audio("item-1", "AAAA") is None
    assert handler._words_task is None


@LEGS
async def test_a_transcript_that_arrives_before_the_request_holds_nothing(factory):
    handler = quiet(factory(clock=DrivenClock()))

    await commit(handler)
    await handler._cp_ingest_caller_transcript({"transcript": QUESTION})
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

    await commit(handler)
    await request(handler)
    await reply_created(handler, "resp-1")
    assert handler.turn.gate_audio("item-1", "AAAA") == []
    turn = handler._cp_caller_turns
    await handler._cp_ingest_caller_transcript({"transcript": ""})

    handler._deliver_released_audio.assert_not_awaited()
    assert handler.turn.awaiting_words is False
    assert retractions(handler) == [f"turn={turn} empty_transcript"]
    await asyncio.sleep(0)
    assert handler._words_task.done()


@LEGS
async def test_a_late_revision_of_a_closed_item_leaves_the_next_turns_hold_armed(factory):
    handler = quiet(factory(clock=DrivenClock()))
    for item_id, words in (("item-a", "Сколько стоит подключение?"), ("item-b", QUESTION)):
        await spoke(handler)
        await handler._cp_ingest_caller_transcript({"transcript": words, "item_id": item_id, "content_index": 0})
    await spoke(handler)
    await commit(handler)
    await request(handler)

    await handler._cp_ingest_caller_transcript(
        {"transcript": "Сколько стоит подключение к телефонии?", "item_id": "item-a", "content_index": 0}
    )
    await reply_created(handler, "resp-3")

    assert handler.turn.awaiting_words is True
    assert handler.turn.gate_audio("item-3", "AAAA") == []
    assert retractions(handler) == []
    await handler._cp_ingest_caller_transcript({"transcript": "А по времени?", "item_id": "item-c", "content_index": 0})
    assert handler.turn.awaiting_words is False
    released = handler._deliver_released_audio.await_args.args[0]
    assert [intent.delta for intent in released] == ["AAAA"]


@LEGS
@pytest.mark.parametrize("wordless", ["", "м"], ids=["empty", "junk"])
async def test_a_wordless_transcript_no_commit_of_ours_awaited_leaves_the_owed_answer_alone(factory, wordless):
    handler = quiet(factory(clock=DrivenClock()))
    handler.clock.advance(1)
    await commit(handler)
    await request(handler)
    await handler._cp_ingest_caller_transcript({"transcript": QUESTION})
    await reply_created(handler, "resp-1")
    await handler._cp_send_provider(handler.provider_ws, {"type": "response.create"})

    await handler._cp_ingest_caller_transcript({"transcript": wordless})

    assert retractions(handler) == []
    assert handler.debt.owed
    assert handler.debt.answered_turn != handler._cp_caller_turns
