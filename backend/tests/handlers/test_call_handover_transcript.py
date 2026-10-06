from unittest.mock import AsyncMock

from sqlalchemy import select

from src.enums.telephony import MessageKindEnum, SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers.messages import MessageBuilder
from src.infrastructure.db import db_context
from src.infrastructure.transcription import TranscriptUpdate
from src.models.message import Message
from tests.handlers._factories import make_call_handler


def _handler():
    call_handler = make_call_handler()
    call_handler.update_call_messages = AsyncMock(return_value=True)
    return call_handler


def written(handler) -> list:
    return [call.args[0] for call in handler.update_call_messages.await_args_list]


async def test_a_partial_is_written_as_an_in_progress_turn():
    handler = _handler()
    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 1, TranscriptUpdate("слушаю", False))

    message = written(handler)[0]
    assert message.speaker == SpeakerEnum.OPERATOR
    assert message.content == "слушаю"
    assert message.turn is TurnPlacementEnum.NEW_TURN
    assert message.kind == MessageKindEnum.SPEECH


async def test_a_final_rewrites_the_open_turn_then_closes_it():
    handler = _handler()
    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 1, TranscriptUpdate("слушаю", False))
    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 1, TranscriptUpdate("слушаю вас", True))
    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 1, TranscriptUpdate("следующая реплика", True))

    assert [m.turn for m in written(handler)] == [
        TurnPlacementEnum.NEW_TURN,
        TurnPlacementEnum.OPEN_TURN,
        TurnPlacementEnum.NEW_TURN,
    ]


async def test_a_revising_partial_still_replaces_rather_than_appends():
    handler = _handler()
    await handler._commit_handover_transcript(SpeakerEnum.CALLER, 1, TranscriptUpdate("на день", False))
    await handler._commit_handover_transcript(SpeakerEnum.CALLER, 1, TranscriptUpdate("на девять утра", False))

    assert [m.turn for m in written(handler)] == [TurnPlacementEnum.NEW_TURN, TurnPlacementEnum.OPEN_TURN]


async def test_a_new_recognition_stream_cannot_replace_the_old_streams_partial(committed_handler):
    handler = committed_handler
    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 1, TranscriptUpdate("номер прежнего заказа", False))
    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 2, TranscriptUpdate("другой заказ", False))
    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 2, TranscriptUpdate("другой заказ готов", True))
    async with db_context() as db:
        rows = list(
            (
                await db.scalars(select(Message).where(Message.call_id == handler.call.id).order_by(Message.sequence))
            ).all()
        )
    assert [row.content for row in rows] == ["номер прежнего заказа", "другой заказ готов"]
    assert all(row.speaker is SpeakerEnum.OPERATOR for row in rows)


async def test_both_legs_keep_their_own_in_progress_turn():
    handler = _handler()
    await handler._commit_handover_transcript(SpeakerEnum.CALLER, 1, TranscriptUpdate("здравствуйте", False))
    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 1, TranscriptUpdate("слушаю", False))

    assert [m.speaker for m in written(handler)] == [SpeakerEnum.CALLER, SpeakerEnum.OPERATOR]


async def test_junk_transcripts_never_become_messages():
    handler = _handler()
    for junk in (" ", "…", "?!"):
        await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 1, TranscriptUpdate(junk, True))

    assert written(handler) == []


async def test_an_offset_is_captured_once_per_turn_and_reused_across_partials():
    handler = _handler()
    offsets = iter([1000, 2000, 3000])
    handler.recorder = type("Recorder", (), {"get_offset_ms": staticmethod(lambda: next(offsets))})()

    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 1, TranscriptUpdate("слушаю", False))
    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 1, TranscriptUpdate("слушаю вас", False))
    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 1, TranscriptUpdate("слушаю вас внимательно", True))

    assert [m.audio_offset_ms for m in written(handler)] == [1000, 1000, 1000]


async def test_the_next_turn_takes_a_fresh_offset():
    handler = _handler()
    offsets = iter([1000, 5000])
    handler.recorder = type("Recorder", (), {"get_offset_ms": staticmethod(lambda: next(offsets))})()

    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 1, TranscriptUpdate("первое", True))
    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 1, TranscriptUpdate("второе", True))

    assert [m.audio_offset_ms for m in written(handler)] == [1000, 5000]


async def test_a_call_without_recording_still_transcribes():
    handler = _handler()
    handler.recorder = None

    await handler._commit_handover_transcript(SpeakerEnum.OPERATOR, 1, TranscriptUpdate("слушаю", True))

    assert written(handler)[0].audio_offset_ms is None


def test_live_speech_messages_are_not_rewound_like_realtime_ones():
    live = MessageBuilder.live_speech_message(
        SpeakerEnum.OPERATOR,
        "текст",
        audio_offset_ms=1000,
        turn=TurnPlacementEnum.NEW_TURN,
    )
    realtime = MessageBuilder.caller_message("текст", audio_offset_ms=1000)

    assert live.audio_offset_ms == 1000
    assert realtime.audio_offset_ms < live.audio_offset_ms


async def test_a_dropped_write_does_not_open_the_turn():
    handler = _handler()
    handler.update_call_messages = AsyncMock(return_value=False)
    await handler._commit_handover_transcript(SpeakerEnum.CALLER, 1, TranscriptUpdate("да", False))

    handler.update_call_messages = AsyncMock(return_value=True)
    await handler._commit_handover_transcript(SpeakerEnum.CALLER, 1, TranscriptUpdate("да, я слушаю", False))

    assert written(handler)[0].turn is TurnPlacementEnum.NEW_TURN
