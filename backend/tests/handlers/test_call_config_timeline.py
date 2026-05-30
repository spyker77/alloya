from uuid import uuid4

from src.handlers.call import CallWebSocketHandler
from src.models.call import Call


def _handler_with_call(call: Call) -> CallWebSocketHandler:
    # _record_config_segment only touches self.call + its own db_context — skip the full constructor.
    handler = object.__new__(CallWebSocketHandler)
    handler.call = call
    return handler


async def test_record_config_segment_first_swap_seeds_entry(
    db_session,
    create_call,
    create_assistant,
    assistant_config_factory,
):
    entry = await create_assistant(name="Reception")  # real assistant — call.assistant_id is an FK
    designer_id = uuid4()
    call = await create_call(assistant_id=entry.id)
    handler = _handler_with_call(call)
    target = assistant_config_factory(name="Designer", assistant_id=designer_id)

    await handler._record_config_segment(target)

    await db_session.refresh(call)
    history = call.assistant_config_history
    assert len(history) == 2
    # The entry assistant is back-filled from the call's existing snapshot on the first swap.
    assert history[0]["assistant_id"] == str(entry.id)
    assert history[0]["name"] == call.assistant_config["name"]
    assert history[0]["config"] == call.assistant_config
    # The swapped-in teammate is appended with its own immutable snapshot.
    assert history[1]["assistant_id"] == str(designer_id)
    assert history[1]["name"] == "Designer"
    assert history[1]["config"]["name"] == "Designer"


async def test_record_config_segment_appends_without_reseeding(db_session, create_call, assistant_config_factory):
    a_id, b_id, c_id = uuid4(), uuid4(), uuid4()
    # Pre-existing timeline (segment assistant_ids are plain JSON, not FKs) — call.assistant_id left null.
    call = await create_call(
        assistant_config_history=[
            {"assistant_id": str(a_id), "name": "A", "config": {"name": "A"}, "at": "t0"},
            {"assistant_id": str(b_id), "name": "B", "config": {"name": "B"}, "at": "t1"},
        ],
    )
    handler = _handler_with_call(call)
    target = assistant_config_factory(name="C", assistant_id=c_id)

    await handler._record_config_segment(target)

    await db_session.refresh(call)
    # Existing timeline is preserved and the new teammate is appended — the entry is not re-seeded.
    assert [h["name"] for h in call.assistant_config_history] == ["A", "B", "C"]
    assert call.assistant_config_history[2]["assistant_id"] == str(c_id)


async def test_no_history_written_without_swap(db_session, create_call):
    # A call that never transfers keeps history null — `assistant_config` is its single source of truth.
    call = await create_call()
    assert call.assistant_config_history is None
