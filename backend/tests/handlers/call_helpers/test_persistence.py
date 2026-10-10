from uuid import uuid4

import pytest
from sqlalchemy import delete, select, update

from src.enums.assistant import FirstMessageModeEnum
from src.enums.telephony import CallSessionStatusEnum, CallStatusEnum, PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.handlers.call_helpers.persistence import persist_call_record, persist_recording, persist_turn_tape
from src.infrastructure.db import db_context
from src.infrastructure.storage import recording_storage_key
from src.models.assistant import Assistant
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.campaign import Campaign
from src.models.phone_number import PhoneNumber
from src.models.team import Team


@pytest.mark.parametrize("persist_before_delete", [False, True])
@pytest.mark.parametrize(
    ("model", "field"),
    [
        (Assistant, "assistant_id"),
        (Team, "team_id"),
        (Campaign, "campaign_id"),
        (PhoneNumber, "phone_number_id"),
        (Call, "parent_call_id"),
    ],
)
async def test_finalization_preserves_deleted_call_relationships(
    committed_handler,
    model,
    field,
    persist_before_delete,
):
    call_id = committed_handler.call.id
    workspace_id = committed_handler.call.workspace_id
    async with db_context() as db:
        assistant = Assistant(
            workspace_id=workspace_id,
            name="Persistence owner",
            system_prompt="Answer briefly",
            voice="sofia",
            first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST,
            recording_enabled=False,
        )
        team = Team(workspace_id=workspace_id, name="Persistence team")
        number = PhoneNumber(
            workspace_id=workspace_id,
            phone_number="+12025550101",
            source=PhoneNumberSourceEnum.PROVIDER_RENTED,
            status=PhoneNumberStatusEnum.ACTIVE,
        )
        parent = Call(workspace_id=workspace_id, called_number="+12025550102", outgoing_number="+12025550101")
        db.add_all([assistant, team, number, parent])
        await db.flush()
        campaign = Campaign(workspace_id=workspace_id, assistant_id=assistant.id, name="Persistence campaign")
        db.add(campaign)
        await db.flush()
        await db.execute(
            update(Call)
            .where(Call.id == call_id)
            .values(
                assistant_id=assistant.id,
                team_id=team.id,
                campaign_id=campaign.id,
                phone_number_id=number.id,
                parent_call_id=parent.id,
                status=CallStatusEnum.PROCESSING,
                billing_plan_id=uuid4(),
                billing_included_seconds=30000,
            )
        )
        await db.commit()
    async with db_context() as db:
        snapshot = await db.get(Call, call_id)
    removed_id = getattr(snapshot, field)
    assert removed_id is not None
    if persist_before_delete:
        snapshot.duration = 12
        await persist_call_record(snapshot)
    async with db_context() as db:
        await db.execute(delete(model).where(model.id == removed_id))
        await db.commit()
    assert getattr(snapshot, field) == removed_id
    snapshot.status = CallStatusEnum.COMPLETED
    snapshot.duration = 42
    snapshot.summary = "Разговор завершён"
    await persist_call_record(snapshot)
    async with db_context() as db:
        saved = await db.get(Call, call_id)
    assert getattr(saved, field) is None
    assert saved.workspace_id == workspace_id
    assert saved.status is CallStatusEnum.COMPLETED
    assert saved.duration == 42
    assert saved.summary == "Разговор завершён"
    assert saved.billing_plan_id == snapshot.billing_plan_id
    assert saved.billing_included_seconds == 30000


async def test_persisting_the_call_record_never_erases_the_turn_tape(create_call, db_session):
    call = await create_call()
    identity = {
        "called_number": call.called_number,
        "assistant_id": None,
        "phone_number_id": None,
        "scheduled_at": None,
        "context": "Заказ №42 готов",
    }
    billing_plan_id = uuid4()
    configuration = {"system_prompt": "Captured at admission"}
    await db_session.execute(
        update(Call)
        .where(Call.id == call.id)
        .values(
            dial_request=identity,
            client_reference="workflow:persisted:42",
            billing_plan_id=billing_plan_id,
            billing_included_seconds=30000,
            assistant_config=configuration,
        ),
        execution_options={"synchronize_session": False},
    )
    assert call.dial_request is None
    assert call.client_reference is None
    assert call.billing_plan_id != billing_plan_id
    assert call.assistant_config != configuration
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
                Call.billing_plan_id,
                Call.billing_included_seconds,
                Call.assistant_config,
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
    assert stored.billing_plan_id == billing_plan_id
    assert stored.billing_included_seconds == 30000
    assert stored.assistant_config == configuration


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
