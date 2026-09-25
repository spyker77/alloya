from sqlalchemy import select

from src.handlers.call_helpers.persistence import persist_call_record, persist_turn_tape
from src.models.call import Call


async def test_persisting_the_call_record_never_erases_the_turn_tape(create_call, db_session):
    call = await create_call()
    tape = [{"kind": "commit", "at_ms": 1500, "caller_turn": 1, "reason": "model", "provisional": False}]
    await persist_turn_tape(call.id, tape)

    call.summary = "Запись на завтра"
    await persist_call_record(call)

    stored = (await db_session.execute(select(Call.turn_tape, Call.summary).where(Call.id == call.id))).one()
    assert stored.turn_tape == tape
    assert stored.summary == "Запись на завтра"
