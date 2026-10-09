from sqlalchemy import select, update

from src.enums.telephony import CallSessionStatusEnum
from src.handlers.call_helpers.persistence import persist_call_record, persist_recording, persist_turn_tape
from src.infrastructure.db import db_context
from src.infrastructure.storage import recording_storage_key
from src.models.call import Call
from src.models.call_session import CallSession


async def test_persisting_the_call_record_never_erases_the_turn_tape(create_call, db_session):
    call = await create_call()
    identity = {
        "called_number": call.called_number,
        "assistant_id": None,
        "phone_number_id": None,
        "scheduled_at": None,
        "context": "Заказ №42 готов",
    }
    await db_session.execute(
        update(Call).where(Call.id == call.id).values(dial_request=identity, client_reference="workflow:persisted:42"),
        execution_options={"synchronize_session": False},
    )
    assert call.dial_request is None
    assert call.client_reference is None
    db_session.add(CallSession(call_id=call.id, workspace_id=call.workspace_id, status=CallSessionStatusEnum.ACTIVE))
    await db_session.commit()
    call.billed_cost = None
    call.cost_details = {"usage": "unknown"}
    await persist_call_record(call)
    tape = [{"kind": "commit", "at_ms": 1500, "caller_turn": 1, "reason": "model", "provisional": False}]
    await persist_turn_tape(call.id, tape)
    key = recording_storage_key(call.id)
    assert await persist_recording(call, key, [0.2, 0.8], 3.5)
    assert call.recording_key is None

    call.summary = "Запись на завтра"
    await persist_call_record(call)

    stored = (
        await db_session.execute(
            select(
                Call.turn_tape,
                Call.summary,
                Call.recording_key,
                Call.recording_peaks,
                Call.recording_duration,
                Call.billed_cost,
                Call.cost_details,
                Call.dial_request,
                Call.client_reference,
            ).where(Call.id == call.id)
        )
    ).one()
    assert stored.turn_tape == tape
    assert stored.summary == "Запись на завтра"
    assert (stored.recording_key, stored.recording_peaks, stored.recording_duration) == (key, [0.2, 0.8], 3.5)
    assert stored.billed_cost is None
    assert stored.cost_details == {"usage": "unknown"}
    assert stored.dial_request == identity
    assert stored.client_reference == "workflow:persisted:42"


async def test_recording_adoption_replays_its_key_and_refuses_another_owner(committed_handler):
    call = committed_handler.call
    async with db_context() as db:
        db.add(CallSession(call_id=call.id, workspace_id=call.workspace_id, status=CallSessionStatusEnum.ACTIVE))
        await db.commit()
    key = recording_storage_key(call.id)
    assert await persist_recording(call, key, [0.5], 2.0)
    assert await persist_recording(call, key, [0.5], 2.0)
    assert not await persist_recording(call, "recordings/another-call.mp3", [0.9], 8.0)

    async with db_context() as db:
        saved = (
            await db.execute(
                select(
                    Call.recording_key,
                    Call.recording_peaks,
                    Call.recording_duration,
                ).where(Call.id == call.id)
            )
        ).one()
    assert saved == (key, [0.5], 2.0)
