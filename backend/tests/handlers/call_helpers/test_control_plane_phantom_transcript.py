import asyncio
from unittest.mock import AsyncMock, Mock

import orjson
import pytest

from src.enums.assistant import EndpointReasonEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.caller_turn_engine import (
    CommitCallerTurn,
    ForwardCallerAudio,
    NotifyCallerSpeaking,
    ReplyKindEnum,
    RequestReply,
)
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.control_plane import (
    MAX_SPOKEN_CHARS_PER_SECOND,
    TRANSCRIPT_CHARS_SLACK,
    CutClip,
    transcript_outruns_forwarded_speech,
)
from src.handlers.call_helpers.response_output import ResponseOrigin, ResponsePurposeEnum
from src.handlers.call_helpers.state import HeardSourceEnum
from src.infrastructure.speechkit import SpeechWord, SynthesizedSpeech
from tests.handlers._factories import DrivenClock, make_call_handler, make_web_handler
from tests.handlers._turn_replay import hear, spoken_turn

QUESTION = "сколько бесплатных минут я получу после регистрации"
LATE_QUESTION = "а в субботу вы работаете с утра"

LEGS = pytest.mark.parametrize("factory", [make_call_handler, make_web_handler], ids=["telephony", "web"])


def quiet(handler):
    handler.clock.advance(10.0)
    handler.update_call_messages = AsyncMock(return_value=True)
    handler._launch_control_decision = Mock()
    handler._cp_provider_vad_forced = False
    handler._cp_launch_kb_prefetch = Mock()
    handler._cp_launch_kb_speculation = Mock()
    handler._cp_commit_assistant_turn = AsyncMock()
    handler._cp_persist_audio_history = AsyncMock()
    return handler


def caller_rows(h) -> list[str]:
    persisted = [call.args[0] for call in h.update_call_messages.await_args_list]
    return [m.content for m in [*h.state.messages, *persisted] if m.speaker is SpeakerEnum.CALLER]


async def caller_says(h, text: str, item_id: str) -> None:
    await h._cp_ingest_caller_transcript({"transcript": text, "item_id": item_id, "content_index": 0})


async def forward(h, seconds: float) -> None:
    rate = h._cp_audio_rate
    frame = b"\x00\x00" * (rate // 50)
    count = int(seconds * 50)
    await h._cp_run_caller_intent(ForwardCallerAudio((frame,) * count, rate, count))


async def commit(h) -> None:
    await h._cp_run_caller_intent(CommitCallerTurn(EndpointReasonEnum.MODEL, 0.99, 1.0, 0, False))


async def onset(h) -> None:
    await h._cp_run_caller_intent(NotifyCallerSpeaking(True))


def test_the_bound_follows_the_fastest_human_speech_and_judges_only_forwarded_speech():
    assert transcript_outruns_forwarded_speech(QUESTION, 1160) is True
    assert transcript_outruns_forwarded_speech(QUESTION, 3000) is False
    assert transcript_outruns_forwarded_speech("да", 40) is False
    assert transcript_outruns_forwarded_speech("да да да", 200) is False
    assert transcript_outruns_forwarded_speech("х" * (TRANSCRIPT_CHARS_SLACK + 1), 20) is True
    assert transcript_outruns_forwarded_speech(QUESTION, None) is False
    assert transcript_outruns_forwarded_speech(QUESTION, 0) is True
    assert (
        transcript_outruns_forwarded_speech("х" * (MAX_SPOKEN_CHARS_PER_SECOND + TRANSCRIPT_CHARS_SLACK), 1000) is False
    )


@LEGS
async def test_on_the_real_engine_a_breath_cannot_borrow_a_whole_question_but_a_spoken_repeat_can(factory):
    h = quiet(factory(clock=DrivenClock()))

    await spoken_turn(h, 3.5, 0.99)
    await caller_says(h, QUESTION, "item-1")
    assert caller_rows(h) == [QUESTION]
    assert h._launch_control_decision.call_count == 1

    await spoken_turn(h, 0.2, 0.99)
    await caller_says(h, QUESTION, "item-2")

    assert caller_rows(h) == [QUESTION]
    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    assert h._cp_caller_transcript.open_source == ("item-1", 0)

    h._cp_mark_turn_answered(h._cp_last_accepted_turn)
    h.clock.advance(9.0)
    await spoken_turn(h, 3.5, 0.99)
    await caller_says(h, QUESTION, "item-3")

    assert caller_rows(h) == [QUESTION, QUESTION]
    assert h._launch_control_decision.call_count == 2
    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1


@LEGS
@pytest.mark.parametrize("awaiting_reply", [False, True])
async def test_idle_audio_cannot_fund_a_reissued_question(factory, awaiting_reply):
    h = quiet(factory(clock=DrivenClock()))
    await spoken_turn(h, 3.5, 0.99)
    await caller_says(h, QUESTION, "item-question")
    if not awaiting_reply:
        h.caller_turn.reply_finished()
    await hear(h, 3.0)

    for index in range(8):
        await spoken_turn(h, 0.2, 0.99)
        await caller_says(h, QUESTION, f"item-reissued-{index}")

    assert caller_rows(h) == [QUESTION]
    assert h._launch_control_decision.call_count == 1
    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 8


@LEGS
async def test_on_the_real_engine_a_breath_cannot_carry_new_words_it_had_no_time_to_say(factory):
    h = quiet(factory(clock=DrivenClock()))
    await spoken_turn(h, 3.5, 0.99)
    await caller_says(h, QUESTION, "item-1")

    await spoken_turn(h, 0.2, 0.99)
    await caller_says(h, "возьми мне латте пожалуйста и круассан", "item-2")

    assert caller_rows(h) == [QUESTION]
    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    assert h._launch_control_decision.call_count == 1


@LEGS
async def test_a_revision_of_the_open_item_is_never_a_phantom(factory):
    h = quiet(factory(clock=DrivenClock()))

    await onset(h)
    await forward(h, 1.0)
    await commit(h)
    await caller_says(h, "сколько бесплатных", "item-1")
    await caller_says(h, QUESTION, "item-1")

    assert caller_rows(h)[-1] == QUESTION
    assert CompensationEnum.WORDLESS_TURN_RETRACTED.value not in (h._cp_compensations or {})


CONFIRMED = "да все верно спасибо"
CONFIRMED_AND_GOODBYE = "да все верно спасибо до свидания"


@LEGS
async def test_a_confirmation_split_across_commits_is_heard_whole_not_retracted(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 1.8)
    await commit(h)
    await onset(h)
    await caller_says(h, CONFIRMED, "item-1")

    await forward(h, 0.64)
    await commit(h)
    await caller_says(h, CONFIRMED_AND_GOODBYE, "item-2")

    assert caller_rows(h)[-1] == CONFIRMED_AND_GOODBYE
    assert CompensationEnum.WORDLESS_TURN_RETRACTED.value not in (h._cp_compensations or {})
    assert h._launch_control_decision.call_count == 2
    assert h._cp_caller_transcript.open_source == ("item-2", 0)


@LEGS
async def test_a_reissued_span_still_cannot_outrun_all_the_speech_behind_it(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 0.3)
    await commit(h)
    await onset(h)
    await caller_says(h, "да", "item-1")

    await forward(h, 0.3)
    await commit(h)
    await caller_says(h, f"да {QUESTION}", "item-2")

    assert caller_rows(h)[-1] == "да"
    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    assert h._launch_control_decision.call_count == 1


@LEGS
async def test_a_bystanders_words_cannot_borrow_the_callers_open_span(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 2.0)
    await commit(h)
    await onset(h)
    await caller_says(h, QUESTION, "item-1")

    await forward(h, 0.44)
    await commit(h)
    await caller_says(h, "возьми мне латте пожалуйста", "item-2")

    assert caller_rows(h)[-1] == QUESTION
    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    assert h._launch_control_decision.call_count == 1


GREETING = "здравствуйте хочу"
BOOKING = f"{GREETING} записаться"
BOOKING_HAIRCUT = f"{BOOKING} на стрижку"


@LEGS
async def test_words_spoken_before_a_late_transcript_still_back_the_next_one(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 1.3)
    await commit(h)
    await caller_says(h, GREETING, "item-1")
    h._cp_mark_turn_answered(h._cp_last_accepted_turn)
    await onset(h)
    await forward(h, 0.8)
    await commit(h)
    await onset(h)
    await forward(h, 0.8)

    await caller_says(h, BOOKING, "item-2")
    h._cp_mark_turn_answered(h._cp_last_accepted_turn)
    await forward(h, 0.02)
    await commit(h)
    await caller_says(h, BOOKING_HAIRCUT, "item-3")

    assert caller_rows(h)[-1] == "на стрижку"
    assert CompensationEnum.WORDLESS_TURN_RETRACTED.value not in (h._cp_compensations or {})


def requests(h) -> int:
    return [orjson.loads(call.args[0])["type"] for call in h.provider_ws.send.call_args_list].count("response.create")


@LEGS
async def test_a_spoken_repeat_while_the_reply_is_still_owed_is_a_new_caller_turn(factory):
    h = quiet(factory(clock=DrivenClock()))
    await spoken_turn(h, 3.5, 0.99)
    await caller_says(h, QUESTION, "item-1")
    assert h.debt.owed is True

    await spoken_turn(h, 3.5, 0.99)
    await caller_says(h, QUESTION, "item-2")

    assert caller_rows(h) == [QUESTION, QUESTION]
    assert h._launch_control_decision.call_count == 2
    assert CompensationEnum.WORDLESS_TURN_RETRACTED.value not in (h._cp_compensations or {})


@LEGS
async def test_the_providers_own_commit_reissuing_the_owed_question_never_retracts_it(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 3.5)
    await commit(h)
    await caller_says(h, QUESTION, "item-1")
    await asyncio.gather(*h._caller_side_tasks)
    assert h.debt.owed is True

    await forward(h, 0.16)
    await caller_says(h, QUESTION, "item-2")

    assert CompensationEnum.WORDLESS_TURN_RETRACTED.value not in (h._cp_compensations or {})
    assert h.debt.owed is True
    assert caller_rows(h) == [QUESTION]


@LEGS
async def test_a_delayed_spoken_repeat_is_a_new_caller_turn(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 3.5)
    await commit(h)
    await caller_says(h, QUESTION, "item-1")

    h.clock.advance(9.0)
    await onset(h)
    await forward(h, 3.5)
    await commit(h)
    await caller_says(h, QUESTION, "item-2")

    assert caller_rows(h) == [QUESTION, QUESTION]


@LEGS
async def test_the_held_words_reissued_after_a_written_off_commit_are_not_booked_twice(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 3.5)
    await commit(h)
    await caller_says(h, QUESTION, "item-1")
    h._cp_mark_turn_answered(h._cp_last_accepted_turn)

    h.clock.advance(9.0)
    await onset(h)
    await forward(h, 0.2)
    await commit(h)
    await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    await asyncio.gather(*h._caller_side_tasks)
    await h._cp_on_response_created({"type": "response.created", "response": {"id": "resp-2"}})
    h.turn.gate_audio("reply-2", "AAAA")
    await h._words_task

    await caller_says(h, QUESTION, "item-2")
    await asyncio.gather(*h._caller_side_tasks)

    assert caller_rows(h) == [QUESTION]


@LEGS
async def test_a_late_question_after_two_written_off_commits_is_still_answered(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 3.5)
    await commit(h)
    await caller_says(h, QUESTION, "item-1")
    h._cp_mark_turn_answered(h._cp_last_accepted_turn)

    h.clock.advance(9.0)
    for reply in ("resp-2", "resp-3"):
        await onset(h)
        await forward(h, 3.5 if reply == "resp-2" else 0.2)
        await commit(h)
        await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
        await asyncio.gather(*h._caller_side_tasks)
        await h._cp_on_response_created({"type": "response.created", "response": {"id": reply}})
        h.turn.gate_audio(f"reply-{reply}", "AAAA")
        await h._words_task

    await caller_says(h, LATE_QUESTION, "item-2")
    await asyncio.gather(*h._caller_side_tasks)

    assert caller_rows(h) == [QUESTION, LATE_QUESTION]


@LEGS
async def test_a_reissue_with_no_commit_behind_it_is_never_booked_twice(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 1.0)
    await commit(h)
    await caller_says(h, "алло", "item-1")

    await onset(h)
    await forward(h, 1.0)
    await caller_says(h, "алло", "item-2")

    assert caller_rows(h) == ["алло"]


@LEGS
async def test_retracting_a_noise_turn_gives_back_the_reply_the_caller_was_owed(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 3.5)
    await commit(h)
    await caller_says(h, QUESTION, "item-1")
    await asyncio.gather(*h._caller_side_tasks)
    before = requests(h)
    assert h.debt.owed is True

    await onset(h)
    await forward(h, 0.5)
    await commit(h)
    await caller_says(h, "", "item-2")
    await asyncio.gather(*h._caller_side_tasks)

    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    assert h._cp_compensations[CompensationEnum.OWED_REPLY_REDRIVEN.value] == 1
    assert requests(h) == before + 1
    assert h.debt.owed is True
    assert h.turn.awaiting_words is False


@LEGS
async def test_a_noise_turn_after_a_delivered_answer_owes_nothing_back(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 3.5)
    await commit(h)
    await caller_says(h, QUESTION, "item-1")
    await asyncio.gather(*h._caller_side_tasks)
    h._cp_mark_turn_answered(h._cp_caller_turns)
    before = requests(h)

    await onset(h)
    await forward(h, 0.5)
    await commit(h)
    await caller_says(h, "", "item-2")
    await asyncio.gather(*h._caller_side_tasks)

    assert CompensationEnum.OWED_REPLY_REDRIVEN.value not in h._cp_compensations
    assert requests(h) == before


@LEGS
async def test_a_spoken_repeat_while_the_answer_is_still_playing_is_a_new_caller_turn(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 3.5)
    await commit(h)
    await caller_says(h, QUESTION, "item-1")
    h._cp_mark_turn_answered(h._cp_caller_turns)
    h.turn.audio_forwarded = True

    await onset(h)
    await forward(h, 3.5)
    await commit(h)
    await caller_says(h, QUESTION, "item-2")

    assert caller_rows(h) == [QUESTION, QUESTION]
    assert h._launch_control_decision.call_count == 2
    assert CompensationEnum.WORDLESS_TURN_RETRACTED.value not in (h._cp_compensations or {})


CALLBACK_NUMBER = (
    "перезвоните мне пожалуйста на другой номер как можно скорее номер восемь ноль ноль ноль "
    "девятьсот пятьдесят три ноль ноль девяносто восемь"
)
ANY_TIME = "мне будет удобно принять звонок в любое время"
WHOLE = f"{CALLBACK_NUMBER} {ANY_TIME}"


async def request(h) -> None:
    await h._cp_run_caller_intent(RequestReply(ReplyKindEnum.TURN, False))
    await asyncio.gather(*h._caller_side_tasks)


async def reply_created(h, response_id: str) -> None:
    await h._cp_on_response_created({"type": "response.created", "response": {"id": response_id}})


async def silence(h) -> None:
    await h._cp_run_caller_intent(NotifyCallerSpeaking(False))


async def number_answered_then_time_with_a_breath_first(h) -> None:
    await onset(h)
    await forward(h, 5.0)
    await silence(h)
    await commit(h)
    await caller_says(h, CALLBACK_NUMBER, "item-1")
    h._cp_mark_turn_answered(h._cp_caller_turns)
    await onset(h)
    await forward(h, 2.9)
    await silence(h)
    await commit(h)
    await onset(h)
    await caller_says(h, WHOLE, "item-2")
    await asyncio.gather(*h._caller_side_tasks)
    await forward(h, 0.4)
    await silence(h)
    await commit(h)


@LEGS
async def test_a_breath_that_outran_the_words_gives_them_back_their_reply_when_it_brings_no_new_words(factory):
    h = quiet(factory(clock=DrivenClock()))
    h._deliver_released_audio = AsyncMock(return_value=(True, None))
    await number_answered_then_time_with_a_breath_first(h)
    assert caller_rows(h) == [CALLBACK_NUMBER, ANY_TIME]
    await request(h)
    await reply_created(h, "resp-breath")
    assert h.turn.gate_audio("item-breath", "AAAA") == []
    before = requests(h)

    await caller_says(h, WHOLE, "item-3")
    await asyncio.gather(*h._caller_side_tasks)

    assert caller_rows(h) == [CALLBACK_NUMBER, ANY_TIME]
    h._deliver_released_audio.assert_not_awaited()
    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    assert h._cp_compensations[CompensationEnum.OWED_REPLY_REDRIVEN.value] == 1
    assert requests(h) == before + 1
    assert h.debt.owed is True
    assert h._launch_control_decision.call_count == 2


@LEGS
async def test_a_noise_turn_whose_onset_outran_the_words_still_gives_back_their_reply(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 3.5)
    await commit(h)
    await onset(h)
    await caller_says(h, QUESTION, "item-1")
    await asyncio.gather(*h._caller_side_tasks)
    before = requests(h)
    assert h.debt.owed is True

    await forward(h, 0.5)
    await commit(h)
    await caller_says(h, "", "item-2")
    await asyncio.gather(*h._caller_side_tasks)

    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    assert h._cp_compensations[CompensationEnum.OWED_REPLY_REDRIVEN.value] == 1
    assert requests(h) == before + 1
    assert h.debt.owed is True


@LEGS
async def test_a_noise_turn_after_the_outrun_words_were_answered_owes_nothing_back(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 3.5)
    await commit(h)
    await onset(h)
    await caller_says(h, QUESTION, "item-1")
    await asyncio.gather(*h._caller_side_tasks)
    h._cp_mark_turn_answered(h._cp_caller_turns)
    before = requests(h)

    await forward(h, 0.5)
    await commit(h)
    await caller_says(h, "", "item-2")
    await asyncio.gather(*h._caller_side_tasks)

    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    assert CompensationEnum.OWED_REPLY_REDRIVEN.value not in h._cp_compensations
    assert requests(h) == before


@LEGS
async def test_the_whole_transcript_reissued_for_a_breath_is_a_wordless_turn_not_an_unclear_one(factory):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 5.0)
    await commit(h)
    await caller_says(h, CALLBACK_NUMBER, "item-1")
    h._cp_mark_turn_answered(h._cp_caller_turns)
    await onset(h)
    await forward(h, 2.9)
    await commit(h)
    await caller_says(h, WHOLE, "item-2")
    await asyncio.gather(*h._caller_side_tasks)
    assert h._cp_caller_transcript.cumulative_seen is True
    before = requests(h)

    await onset(h)
    await forward(h, 0.4)
    await commit(h)
    await caller_says(h, WHOLE, "item-3")
    await asyncio.gather(*h._caller_side_tasks)

    assert caller_rows(h) == [CALLBACK_NUMBER, ANY_TIME]
    assert CompensationEnum.TRANSCRIPT_AMBIGUOUS.value not in h._cp_compensations
    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    assert h._cp_compensations[CompensationEnum.OWED_REPLY_REDRIVEN.value] == 1
    assert requests(h) == before + 1

    await caller_says(h, WHOLE, "item-4")
    await asyncio.gather(*h._caller_side_tasks)

    assert caller_rows(h) == [CALLBACK_NUMBER, ANY_TIME]
    assert CompensationEnum.TRANSCRIPT_AMBIGUOUS.value not in h._cp_compensations
    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    assert requests(h) == before + 1
    assert h.debt.owed is True


FILLER = SynthesizedSpeech(b"\x00\x00" * 4800, (SpeechWord("Секунду,", 0, 900), SpeechWord("уточняю.", 900, 1800)))


@LEGS
@pytest.mark.parametrize("played_ms", [1200, 1800], ids=["words-left", "nothing-left"])
async def test_a_cut_filler_never_stands_in_for_the_answer_a_retraction_owes(factory, played_ms):
    h = quiet(factory(clock=DrivenClock()))
    await onset(h)
    await forward(h, 3.5)
    await silence(h)
    await commit(h)
    await caller_says(h, QUESTION, "item-1")
    await asyncio.gather(*h._caller_side_tasks)
    before = requests(h)

    await onset(h)
    h._cp_cut_clip = CutClip(
        FILLER,
        "Секунду, уточняю.",
        played_ms,
        HeardSourceEnum.FILLER,
        ResponseOrigin(h._cp_tool_generation(), h._cp_caller_turns, h._cp_tools, ResponsePurposeEnum.CONTROL),
        h.clock.now(),
        0,
    )
    await forward(h, 0.5)
    await silence(h)
    await commit(h)
    await caller_says(h, "", "item-2")
    await asyncio.gather(*h._caller_side_tasks)

    assert h._cp_compensations[CompensationEnum.WORDLESS_TURN_RETRACTED.value] == 1
    assert h._cp_compensations[CompensationEnum.OWED_REPLY_REDRIVEN.value] == 1
    assert requests(h) == before + 1
    assert CompensationEnum.CLIP_RESUMED.value not in h._cp_compensations
