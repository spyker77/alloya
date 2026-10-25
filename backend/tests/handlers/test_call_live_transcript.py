import asyncio
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select, update

from src.enums.telephony import SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers.messages import MessageBuilder
from src.infrastructure.db import db_context
from src.models.message import Message
from src.schemas.call import MessageResponse
from tests.handlers._factories import make_call_handler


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


async def test_an_in_progress_turn_replaces_its_row_rather_than_appending(db_session, create_call):
    handler = make_call_handler(call=await create_call())
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю", False)
    message_id = handler.state.messages[0].id
    assert message_id is not None
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", True)
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас внимательно", True)

    written = await rows(db_session, handler.call)
    assert [m.content for m in written] == ["слушаю вас внимательно"]
    assert written[0].id == handler.state.messages[0].id == message_id


async def test_a_revision_that_is_not_a_prefix_still_replaces(db_session, create_call):
    handler = make_call_handler(call=await create_call())
    await speak(handler, SpeakerEnum.CALLER, "на день", False)
    await speak(handler, SpeakerEnum.CALLER, "на девять утра", True)

    written = await rows(db_session, handler.call)
    assert [m.content for m in written] == ["на девять утра"]


async def test_a_closed_turn_is_never_overwritten_by_the_next_one(db_session, create_call):
    handler = make_call_handler(call=await create_call())
    await speak(handler, SpeakerEnum.OPERATOR, "первая реплика", False)
    await speak(handler, SpeakerEnum.OPERATOR, "вторая реплика", False)

    written = await rows(db_session, handler.call)
    assert [m.content for m in written] == ["первая реплика", "вторая реплика"]


async def test_turns_from_the_two_legs_interleave_without_overwriting_each_other(db_session, create_call):
    handler = make_call_handler(call=await create_call())
    await speak(handler, SpeakerEnum.CALLER, "здравствуйте", False)
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю", False)
    await speak(handler, SpeakerEnum.CALLER, "здравствуйте, у меня вопрос", True)
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", True)

    written = await rows(db_session, handler.call)
    assert [(m.speaker, m.content) for m in written] == [
        (SpeakerEnum.CALLER, "здравствуйте, у меня вопрос"),
        (SpeakerEnum.OPERATOR, "слушаю вас"),
    ]


async def test_the_operator_speaker_survives_the_round_trip(db_session, create_call):
    handler = make_call_handler(call=await create_call())
    await speak(handler, SpeakerEnum.OPERATOR, "проверка", False)

    written = await rows(db_session, handler.call)
    assert written[0].speaker is SpeakerEnum.OPERATOR


async def test_sequence_keeps_climbing_across_the_divider(db_session, create_call):
    handler = make_call_handler(call=await create_call())
    await handler.update_call_messages(MessageBuilder.caller_message("до перевода"))
    await speak(handler, SpeakerEnum.OPERATOR, "после перевода", False)

    written = await rows(db_session, handler.call)
    assert [m.sequence for m in written] == [0, 1]


async def test_an_identical_open_turn_revision_is_dropped_when_the_other_leg_spoke_between(db_session, create_call):
    handler = make_call_handler(call=await create_call())
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", False)
    await speak(handler, SpeakerEnum.CALLER, "здравствуйте", False)
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", True)

    written = await rows(db_session, handler.call)
    assert [(m.speaker, m.content) for m in written] == [
        (SpeakerEnum.OPERATOR, "слушаю вас"),
        (SpeakerEnum.CALLER, "здравствуйте"),
    ]


async def test_a_new_turn_that_extends_the_previous_final_appends_instead_of_rewriting_it(db_session, create_call):
    handler = make_call_handler(call=await create_call())
    await speak(handler, SpeakerEnum.CALLER, "да", False)
    await speak(handler, SpeakerEnum.CALLER, "да, я слушаю", False)

    written = await rows(db_session, handler.call)
    assert [m.content for m in written] == ["да", "да, я слушаю"]


async def test_the_realtime_path_still_appends_a_repeated_line_from_two_turns_apart(db_session, create_call):
    handler = make_call_handler(call=await create_call())
    await handler.update_call_messages(MessageBuilder.assistant_message("Секунду, уточняю."))
    await handler.update_call_messages(MessageBuilder.caller_message("а на вторник?"))
    await handler.update_call_messages(MessageBuilder.assistant_message("Секунду, уточняю."))

    written = await rows(db_session, handler.call)
    assert [m.content for m in written] == ["Секунду, уточняю.", "а на вторник?", "Секунду, уточняю."]


async def test_stt_turn_logic_never_reaches_across_the_handover_divider(db_session, create_call):
    handler = make_call_handler(call=await create_call())
    await handler.update_call_messages(MessageBuilder.caller_message("да"))
    await handler.update_call_messages(MessageBuilder.transfer_message("+79995556677"))
    written_new = await speak(handler, SpeakerEnum.CALLER, "да", False)

    written = await rows(db_session, handler.call)
    assert written_new
    assert [m.content for m in written if m.speaker is SpeakerEnum.CALLER] == ["да", "да"]


async def test_turn_placement_distinguishes_a_revision_from_deliberate_repetition(db_session, create_call):
    handler = make_call_handler(call=await create_call())
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", False)

    assert await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", True) is False
    assert await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", False) is True
    assert [row.content for row in await rows(db_session, handler.call)] == ["слушаю вас", "слушаю вас"]


async def test_a_rewrite_publishes_the_replace_flag_and_an_append_does_not(create_call):
    handler = make_call_handler(call=await create_call())
    handler._publish_live_transcript = AsyncMock()

    await speak(handler, SpeakerEnum.OPERATOR, "слушаю", False)
    await speak(handler, SpeakerEnum.OPERATOR, "слушаю вас", True)

    flags = [call.kwargs["replaces_open_turn"] for call in handler._publish_live_transcript.await_args_list]
    assert flags == [False, True]


async def test_live_revisions_match_committed_sql_rows_with_microsecond_ordering(
    db_session, fresh_session_db, monkeypatch, create_call
):
    handler = make_call_handler(call=await create_call())
    published = AsyncMock()
    monkeypatch.setattr("src.handlers.call.publish_workspace_event", published)
    await db_session.commit()
    await speak(handler, SpeakerEnum.CALLER, "первая реплика", False)
    message_id = handler.state.messages[0].id

    async with db_context() as db:
        persisted = await db.get(Message, message_id)
        initial_revision = persisted.updated_at
        created_at = persisted.created_at
        assert created_at is not None
        assert published.await_args.args[1].message.created_at == created_at
        assert published.await_args.args[1].message.updated_at == initial_revision
        assert MessageResponse.model_validate(persisted).updated_at == initial_revision
        base = datetime(2099, 1, 1, microsecond=123400, tzinfo=UTC)
        await db.execute(update(Message).where(Message.id == message_id).values(updated_at=base))
        await db.commit()

    monkeypatch.setattr("src.handlers.call.utcnow", lambda: base - timedelta(seconds=1))
    for index, content in enumerate(["первая правка", "вторая правка"], 1):
        await speak(handler, SpeakerEnum.CALLER, content, True)
        async with db_context() as db:
            persisted = await db.get(Message, message_id)
            snapshot = MessageResponse.model_validate(persisted)
        event = published.await_args.args[1].message
        expected = base + timedelta(microseconds=index)
        assert event.created_at == snapshot.created_at == created_at
        assert event.updated_at == snapshot.updated_at == expected
        assert handler.state.messages[0].updated_at == expected
        assert event.message == snapshot.content == content
        assert event.sequence == snapshot.sequence == 0
        assert event.model_dump(mode="json")["updated_at"] == snapshot.model_dump(mode="json")["updated_at"]
    assert published.await_count == 3


@pytest.mark.parametrize("turn_open", [False, True], ids=["append", "rewrite"])
async def test_a_failed_commit_never_publishes_an_uncommitted_message_revision(
    db_session, fresh_session_db, monkeypatch, turn_open, create_call
):
    handler = make_call_handler(call=await create_call())
    published = AsyncMock()
    monkeypatch.setattr("src.handlers.call.publish_workspace_event", published)
    await db_session.commit()
    await speak(handler, SpeakerEnum.CALLER, "сохранённый текст", False)
    message_id = handler.state.messages[0].id
    initial_revision = published.await_args.args[1].message.updated_at
    assert initial_revision is not None

    @asynccontextmanager
    async def failing_commit():
        async with db_context() as db:

            async def reject_commit():
                await db.flush()
                raise OSError("commit rejected")

            with patch.object(db, "commit", reject_commit):
                yield db

    monkeypatch.setattr("src.handlers.call.db_context", failing_commit)
    assert await speak(handler, SpeakerEnum.CALLER, "несохранённый текст", turn_open)
    event = published.await_args.args[1].message
    assert event.message == "несохранённый текст"
    assert event.updated_at is None
    assert handler.state.messages[-1].id is not None
    assert (handler.state.messages[-1].id == message_id) is turn_open
    async with db_context() as db:
        persisted = await db.get(Message, message_id)
        assert persisted.content == "сохранённый текст"
        assert persisted.updated_at == initial_revision
        stored = (await db.execute(select(Message).where(Message.call_id == handler.call.id))).scalars().all()
        assert len(stored) == 1


async def test_an_unacknowledged_insert_can_still_be_revised(committed_handler, monkeypatch):
    handler = committed_handler
    published = AsyncMock()
    monkeypatch.setattr("src.handlers.call.publish_workspace_event", published)

    @asynccontextmanager
    async def lost_acknowledgement():
        async with db_context() as db:
            commit = db.commit

            async def commit_then_disconnect():
                await commit()
                raise OSError("commit acknowledgement lost")

            with patch.object(db, "commit", commit_then_disconnect):
                yield db

    monkeypatch.setattr("src.handlers.call.db_context", lost_acknowledgement)
    assert await speak(handler, SpeakerEnum.CALLER, "на день", False)
    assert published.await_args.args[1].message.updated_at is None
    async with db_context() as db:
        stored = (await db.execute(select(Message).where(Message.call_id == handler.call.id))).scalar_one()
        message_id = stored.id
        initial_revision = stored.updated_at
        assert stored.content == "на день"
    assert handler.state.messages[0].id == message_id

    monkeypatch.setattr("src.handlers.call.db_context", db_context)
    assert await speak(handler, SpeakerEnum.CALLER, "на девять утра", True)
    async with db_context() as db:
        stored = (await db.execute(select(Message).where(Message.call_id == handler.call.id))).scalar_one()
        assert stored.id == message_id
        assert stored.content == handler.state.messages[0].content == "на девять утра"
        assert stored.updated_at > initial_revision
        event = published.await_args.args[1].message
        assert event.updated_at == stored.updated_at == handler.state.messages[0].updated_at
        assert event.sequence == stored.sequence == 0
        assert event.replaces_open_turn


@pytest.mark.parametrize("existing", [False, True], ids=["pending-insert", "existing-row"])
@pytest.mark.parametrize("pause", ["before_sql", "before_commit", "after_commit"])
async def test_concurrent_transcript_writes_keep_arrival_and_commit_order(
    committed_handler,
    monkeypatch,
    existing,
    pause,
):
    handler = committed_handler
    if existing:
        await speak(handler, SpeakerEnum.CALLER, "начало", False)
    published = AsyncMock()
    monkeypatch.setattr("src.handlers.call.publish_workspace_event", published)
    entered = asyncio.Event()
    release = asyncio.Event()
    second_started = asyncio.Event()
    second_entered_db = asyncio.Event()
    first = None
    sessions = 0

    @asynccontextmanager
    async def paused_session():
        nonlocal sessions
        sessions += 1
        is_first = sessions == 1
        if not is_first:
            second_entered_db.set()
        if is_first and pause == "before_sql":
            entered.set()
            await release.wait()
        async with db_context() as db:
            commit = db.commit

            async def paused_commit():
                if pause == "after_commit":
                    await commit()
                entered.set()
                await release.wait()
                if pause == "before_commit":
                    await commit()

            if is_first and pause != "before_sql":
                with patch.object(db, "commit", paused_commit):
                    yield db
            else:
                yield db

    monkeypatch.setattr("src.handlers.call.db_context", paused_session)

    async def second_write():
        second_started.set()
        return await speak(handler, SpeakerEnum.CALLER, "последняя правка", True)

    first = asyncio.create_task(speak(handler, SpeakerEnum.CALLER, "первая правка", existing))
    second = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        second = asyncio.create_task(second_write())
        await asyncio.wait_for(second_started.wait(), 5)
        assert not second_entered_db.is_set()
        assert handler.state.messages[0].content == "последняя правка"
        assert (handler.state.messages[0].id is None) is (not existing and pause == "before_sql")
        release.set()
        assert await asyncio.wait_for(asyncio.gather(first, second), 5) == [True, True]
        async with db_context() as db:
            stored = (await db.execute(select(Message).where(Message.call_id == handler.call.id))).scalars().all()
        assert len(stored) == 1
        assert handler.state.messages[0].id == stored[0].id
        first_event, second_event = [entry.args[1].message for entry in published.await_args_list]
        assert first_event.message == "первая правка"
        assert second_event.message == stored[0].content == handler.state.messages[0].content == "последняя правка"
        assert first_event.updated_at < second_event.updated_at
        assert second_event.updated_at == stored[0].updated_at == handler.state.messages[0].updated_at
        assert first_event.sequence == second_event.sequence == 0
    finally:
        release.set()
        pending = [task for task in (first, second) if task is not None]
        for task in pending:
            if not task.done():
                task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


async def test_delayed_live_publication_cannot_hold_or_rewind_a_newer_sql_revision(committed_handler, monkeypatch):
    handler = committed_handler
    await speak(handler, SpeakerEnum.CALLER, "начало", False)
    entered = asyncio.Event()
    release = asyncio.Event()
    delivered = []

    async def publish(workspace_id, event):
        if event.message.message == "первая правка":
            entered.set()
            await release.wait()
        delivered.append(event.message)

    monkeypatch.setattr("src.handlers.call.publish_workspace_event", publish)
    first = asyncio.create_task(
        handler._cp_commit_caller_turn("первая правка", TurnPlacementEnum.OPEN_TURN, None, True)
    )
    drain = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await asyncio.wait_for(asyncio.shield(first), 5)
        async with db_context() as db:
            stored = (await db.execute(select(Message).where(Message.call_id == handler.call.id))).scalar_one()
        assert stored.content == "первая правка"
        assert await asyncio.wait_for(speak(handler, SpeakerEnum.CALLER, "последняя правка", True), 5)
        async with db_context() as db:
            stored = (await db.execute(select(Message).where(Message.call_id == handler.call.id))).scalar_one()
        assert stored.content == handler.state.messages[0].content == "последняя правка"
        revision = stored.updated_at
        assert delivered[0].updated_at == handler.state.messages[0].updated_at == revision
        drain = asyncio.create_task(handler._cp_flush_history())
        await asyncio.sleep(0)
        assert not drain.done()
        release.set()
        await asyncio.wait_for(drain, 5)
        assert [event.message for event in delivered] == ["последняя правка", "первая правка"]
        assert delivered[1].updated_at < revision
        assert handler.state.messages[0].content == "последняя правка"
        assert handler.state.messages[0].updated_at == revision
        assert not handler._cp_history_tasks
    finally:
        release.set()
        if not first.done():
            first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        if drain is not None:
            await drain
        await handler._cp_flush_history()


async def test_older_sql_write_reproduces_rollback_without_handler_serialization(committed_handler, monkeypatch):
    handler = committed_handler
    await speak(handler, SpeakerEnum.CALLER, "начало", False)
    handler._transcript_write_lock = nullcontext()
    published = AsyncMock()
    monkeypatch.setattr("src.handlers.call.publish_workspace_event", published)
    entered = asyncio.Event()
    release = asyncio.Event()
    first = None
    sessions = 0

    @asynccontextmanager
    async def delayed_first_session():
        nonlocal sessions
        sessions += 1
        if sessions == 1:
            entered.set()
            await release.wait()
        async with db_context() as db:
            yield db

    monkeypatch.setattr("src.handlers.call.db_context", delayed_first_session)
    first = asyncio.create_task(speak(handler, SpeakerEnum.CALLER, "устаревшая правка", True))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert await asyncio.wait_for(speak(handler, SpeakerEnum.CALLER, "свежая правка", True), 5)
        async with db_context() as db:
            stored = (await db.execute(select(Message).where(Message.call_id == handler.call.id))).scalar_one()
            assert stored.content == "свежая правка"
            newer_input_revision = stored.updated_at
        release.set()
        assert await asyncio.wait_for(first, 5)
        async with db_context() as db:
            stored = (await db.execute(select(Message).where(Message.call_id == handler.call.id))).scalar_one()
            assert stored.content == "устаревшая правка"
            assert stored.updated_at > newer_input_revision
        events = [entry.args[1].message for entry in published.await_args_list]
        assert [event.message for event in events] == ["свежая правка", "устаревшая правка"]
        assert events[0].updated_at == newer_input_revision
        assert events[1].updated_at == stored.updated_at
    finally:
        release.set()
        if not first.done():
            first.cancel()
        await asyncio.gather(first, return_exceptions=True)
