from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from tests.handlers._factories import make_call_handler

from src.enums.telephony import SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers.messages import MessageBuilder
from src.models.message import Message


@pytest.fixture
async def handler(create_call):
    call = await create_call()
    return make_call_handler(call=call)


async def rows(db_session, call) -> list[Message]:
    result = await db_session.execute(select(Message).where(Message.call_id == call.id).order_by(Message.sequence))
    return list(result.scalars().all())


async def speak(handler, speaker: SpeakerEnum, text: str, turn_open: bool) -> bool:
    return await handler.update_call_messages(
        MessageBuilder.live_speech_message(
            speaker,
            text,
            audio_offset_ms=None,
            turn=TurnPlacementEnum.OPEN_TURN if turn_open else TurnPlacementEnum.NEW_TURN,
        )
    )


async def test_an_in_progress_turn_replaces_its_row_rather_than_appending(db_session, handler):
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю", False)
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", True)
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас внимательно", True)

    written = await rows(db_session, handler.call)
    assert [m.content for m in written] == ["слушаю вас внимательно"]


async def test_a_revision_that_is_not_a_prefix_still_replaces(db_session, handler):
    await speak(handler, SpeakerEnum.CALLER, "на день", False)
    await speak(handler, SpeakerEnum.CALLER, "на девять утра", True)

    written = await rows(db_session, handler.call)
    assert [m.content for m in written] == ["на девять утра"]


async def test_a_closed_turn_is_never_overwritten_by_the_next_one(db_session, handler):
    await speak(handler, SpeakerEnum.OPERATOR, "первая реплика", False)
    await speak(handler, SpeakerEnum.OPERATOR, "вторая реплика", False)

    written = await rows(db_session, handler.call)
    assert [m.content for m in written] == ["первая реплика", "вторая реплика"]


async def test_turns_from_the_two_legs_interleave_without_overwriting_each_other(db_session, handler):
    await speak(handler, SpeakerEnum.CALLER, "здравствуйте", False)
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю", False)
    await speak(handler, SpeakerEnum.CALLER, "здравствуйте, у меня вопрос", True)
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", True)

    written = await rows(db_session, handler.call)
    assert [(m.speaker, m.content) for m in written] == [
        (SpeakerEnum.CALLER, "здравствуйте, у меня вопрос"),
        (SpeakerEnum.OPERATOR, "слушаю вас"),
    ]


async def test_the_operator_speaker_survives_the_round_trip(db_session, handler):
    await speak(handler, SpeakerEnum.OPERATOR, "проверка", False)

    written = await rows(db_session, handler.call)
    assert written[0].speaker is SpeakerEnum.OPERATOR


async def test_sequence_keeps_climbing_across_the_divider(db_session, handler):
    await handler.update_call_messages(MessageBuilder.caller_message("до перевода"))
    await speak(handler, SpeakerEnum.OPERATOR, "после перевода", False)

    written = await rows(db_session, handler.call)
    assert [m.sequence for m in written] == [0, 1]


async def test_an_identical_repeat_from_one_leg_is_dropped_even_when_the_other_leg_spoke_between(db_session, handler):
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", False)
    await speak(handler, SpeakerEnum.CALLER, "здравствуйте", False)
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", False)

    written = await rows(db_session, handler.call)
    assert [(m.speaker, m.content) for m in written] == [
        (SpeakerEnum.OPERATOR, "слушаю вас"),
        (SpeakerEnum.CALLER, "здравствуйте"),
    ]


async def test_a_new_turn_that_extends_the_previous_final_appends_instead_of_rewriting_it(db_session, handler):
    await speak(handler, SpeakerEnum.CALLER, "да", False)
    await speak(handler, SpeakerEnum.CALLER, "да, я слушаю", False)

    written = await rows(db_session, handler.call)
    assert [m.content for m in written] == ["да", "да, я слушаю"]


async def test_the_realtime_path_still_appends_a_repeated_line_from_two_turns_apart(db_session, handler):
    await handler.update_call_messages(MessageBuilder.assistant_message("Секунду, уточняю."))
    await handler.update_call_messages(MessageBuilder.caller_message("а на вторник?"))
    await handler.update_call_messages(MessageBuilder.assistant_message("Секунду, уточняю."))

    written = await rows(db_session, handler.call)
    assert [m.content for m in written] == ["Секунду, уточняю.", "а на вторник?", "Секунду, уточняю."]


async def test_stt_turn_logic_never_reaches_across_the_handover_divider(db_session, handler):
    await handler.update_call_messages(MessageBuilder.caller_message("да"))
    await handler.update_call_messages(MessageBuilder.transfer_message("+79995556677"))
    written_new = await speak(handler, SpeakerEnum.CALLER, "да", False)

    written = await rows(db_session, handler.call)
    assert written_new
    assert [m.content for m in written if m.speaker is SpeakerEnum.CALLER] == ["да", "да"]


async def test_a_dropped_duplicate_reports_false_so_the_turn_stays_closed(db_session, handler):
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", False)

    assert await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", False) is False


async def test_a_rewrite_publishes_the_replace_flag_and_an_append_does_not(handler):
    handler._publish_live_transcript = AsyncMock()

    await speak(handler, SpeakerEnum.OPERATOR, "слушаю", False)
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", True)

    flags = [call.kwargs["replaces_open_turn"] for call in handler._publish_live_transcript.await_args_list]
    assert flags == [False, True]
