import ast
import asyncio
import inspect
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select

import src.services.dial as dial_module
from src.ai.prompt_assembler import CALL_CONTEXT_VARIABLE
from src.enums.telephony import CallDirectionEnum, CallStatusEnum, PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.db import async_session_maker
from src.models.assistant import Assistant
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.phone_number import PhoneNumber
from src.services.call import CallService
from src.services.call_session import CallSessionService
from src.services.dial import (
    AssistantNotFound,
    BillingNotAllowed,
    ClientReferenceConflict,
    DestinationBlocked,
    NoPhoneNumber,
    ScheduledInPast,
    place_outbound_call,
)
from src.services.phone_number import PhoneNumberService
from src.taskiq.tasks.call import process_call_task
from src.utils.time_utils import utcnow


async def test_place_outbound_call_success(db_session, test_user, test_assistant, create_phone_number):
    await create_phone_number()
    with patch("src.services.dial.process_call_task") as task:
        task.kiq = AsyncMock()
        call = await place_outbound_call(db_session, test_user.workspace_id, "+70001234567", test_assistant.id)
    assert call.direction == CallDirectionEnum.OUTGOING
    assert call.status == CallStatusEnum.QUEUED
    task.kiq.assert_awaited_once_with(str(call.id))


async def test_call_context_rides_the_call_trimmed(db_session, test_user, test_assistant, create_phone_number):
    await create_phone_number()
    with patch("src.services.dial.process_call_task") as task:
        task.kiq = AsyncMock()
        call = await place_outbound_call(
            db_session,
            test_user.workspace_id,
            "+70001234567",
            test_assistant.id,
            context="  Заказ №123 готов, доставка в пятницу — сообщить клиенту.  ",
        )
    assert call.call_variables == {CALL_CONTEXT_VARIABLE: "Заказ №123 готов, доставка в пятницу — сообщить клиенту."}


async def test_blank_call_context_is_dropped_not_stored(db_session, test_user, test_assistant, create_phone_number):
    await create_phone_number()
    with patch("src.services.dial.process_call_task") as task:
        task.kiq = AsyncMock()
        call = await place_outbound_call(
            db_session,
            test_user.workspace_id,
            "+70001234567",
            test_assistant.id,
            context="   ",
        )
    assert call.call_variables is None


async def test_place_outbound_call_blocks_foreign_destination(db_session, test_user, test_assistant):
    with pytest.raises(DestinationBlocked) as exc:
        await place_outbound_call(db_session, test_user.workspace_id, "+12025551234", test_assistant.id)
    assert exc.value.reason == "country"


async def test_place_outbound_call_blocks_premium_destination(db_session, test_user, test_assistant):
    with pytest.raises(DestinationBlocked) as exc:
        await place_outbound_call(db_session, test_user.workspace_id, "+78031234567", test_assistant.id)
    assert exc.value.reason == "premium"


async def test_place_outbound_call_unknown_assistant(db_session, test_user, create_phone_number):
    await create_phone_number()
    with pytest.raises(AssistantNotFound):
        await place_outbound_call(db_session, test_user.workspace_id, "+70001234567", uuid4())


async def test_place_outbound_call_billing_disallowed(db_session, test_user, test_assistant, create_phone_number):
    await create_phone_number()
    with (
        patch("src.services.dial.can_workspace_make_calls", AsyncMock(return_value=(False, "no balance"))),
        pytest.raises(BillingNotAllowed) as exc,
    ):
        await place_outbound_call(db_session, test_user.workspace_id, "+70001234567", test_assistant.id)
    assert exc.value.reason == "no balance"


async def test_place_outbound_call_no_phone(db_session, test_user, test_assistant):
    with pytest.raises(NoPhoneNumber):
        await place_outbound_call(db_session, test_user.workspace_id, "+70001234567", test_assistant.id)


async def test_place_outbound_call_scheduled(db_session, test_user, test_assistant, create_phone_number):
    await create_phone_number()
    future = utcnow() + timedelta(hours=2)
    with patch("src.services.dial.process_call_task") as task:
        task.kiq = AsyncMock()
        call = await place_outbound_call(
            db_session, test_user.workspace_id, "+70001234567", test_assistant.id, scheduled_at=future
        )
    assert call.status == CallStatusEnum.SCHEDULED
    assert call.scheduled_at is not None
    task.kiq.assert_not_awaited()


async def test_place_outbound_call_rejects_past_schedule(db_session, test_user, test_assistant, create_phone_number):
    await create_phone_number()
    with pytest.raises(ScheduledInPast):
        await place_outbound_call(
            db_session,
            test_user.workspace_id,
            "+70001234567",
            test_assistant.id,
            scheduled_at=utcnow() - timedelta(minutes=1),
        )


async def test_outbound_caller_id_is_deterministic_when_a_workspace_has_several_numbers(
    db_session,
    test_user,
    create_phone_number,
    create_assistant,
):
    first = await create_phone_number(phone_number="+70001110001")
    await create_phone_number(phone_number="+70001110002")
    await create_phone_number(phone_number="+70001110003")
    assistant = await create_assistant()
    await db_session.commit()

    picks = set()
    for _ in range(3):
        call = await place_outbound_call(db_session, test_user.workspace_id, "+70005556677", assistant.id)
        picks.add(call.outgoing_number)

    assert picks == {first.phone_number}


async def test_the_caller_chooses_which_number_to_call_from(
    db_session,
    test_user,
    create_phone_number,
    create_assistant,
):
    await create_phone_number(phone_number="+70001110001")
    second = await create_phone_number(phone_number="+70001110002")
    assistant = await create_assistant()
    await db_session.commit()

    call = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+70005556677",
        assistant.id,
        phone_number_id=second.id,
    )

    assert call.outgoing_number == second.phone_number


async def test_a_repeated_client_reference_replays_instead_of_dialling_twice(
    db_session,
    test_user,
    create_phone_number,
    create_assistant,
):
    await create_phone_number(phone_number="+70001110001")
    assistant = await create_assistant()
    await db_session.commit()

    first = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+70005556677",
        assistant.id,
        client_reference="crm-42",
    )
    second = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+70005556677",
        assistant.id,
        client_reference="crm-42",
    )

    assert second.id == first.id


async def test_a_different_reference_still_places_a_new_call(
    db_session,
    test_user,
    create_phone_number,
    create_assistant,
):
    await create_phone_number(phone_number="+70001110001")
    assistant = await create_assistant()
    await db_session.commit()

    first = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+70005556677",
        assistant.id,
        client_reference="crm-1",
    )
    second = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+70005556677",
        assistant.id,
        client_reference="crm-2",
    )

    assert second.id != first.id


async def test_reference_replay_binds_briefing_source_and_schedule(
    db_session,
    test_user,
    test_assistant,
    create_phone_number,
):
    phone = await create_phone_number(phone_number="+70001110001")
    other = await create_phone_number(phone_number="+70001110002")
    scheduled_at = utcnow() + timedelta(hours=2)
    original = {
        "scheduled_at": scheduled_at,
        "phone_number_id": phone.id,
        "client_reference": "workflow:order-42:delivery",
        "context": "Заказ №42 готов",
    }
    call = await place_outbound_call(db_session, test_user.workspace_id, "+70005556677", test_assistant.id, **original)
    for changed in (
        {"context": "Заказ №42 отменён"},
        {"context": None},
        {"phone_number_id": other.id},
        {"scheduled_at": scheduled_at + timedelta(minutes=1)},
        {"scheduled_at": None},
    ):
        with pytest.raises(ClientReferenceConflict) as exc:
            await place_outbound_call(
                db_session,
                test_user.workspace_id,
                "+70005556677",
                test_assistant.id,
                **(original | changed),
            )
        assert exc.value.existing_call_id == call.id
    with patch("src.services.dial.utcnow", return_value=scheduled_at + timedelta(days=1)):
        replay = await place_outbound_call(
            db_session,
            test_user.workspace_id,
            "+70005556677",
            test_assistant.id,
            **(original | {"phone_number_id": None, "context": "  Заказ №42 готов  "}),
        )
    assert replay.id == call.id
    assert replay.phone_number_id == phone.id
    assert replay.scheduled_at == scheduled_at


@pytest.mark.parametrize("delete_first", [True, False])
async def test_immediate_admission_and_first_slot_survive_number_deletion(
    committed_billing_assistant,
    monkeypatch,
    delete_first,
):
    assistant = committed_billing_assistant
    async with async_session_maker() as seed:
        phone = PhoneNumber(
            workspace_id=assistant.workspace_id,
            phone_number="+70001110005",
            source=PhoneNumberSourceEnum.BYOC_SIP,
            status=PhoneNumberStatusEnum.ACTIVE,
            sip_provider_resource_id="ST_fixture",
        )
        seed.add(phone)
        await seed.commit()
    queued = AsyncMock()
    monkeypatch.setattr("src.services.dial.process_call_task.kiq", queued)
    original = CallSessionService.acquire_slot
    entering_slot, resume = asyncio.Event(), asyncio.Event()

    async def at_slot(owner, **kwargs):
        entering_slot.set()
        await resume.wait()
        return await original(owner, **kwargs)

    monkeypatch.setattr(CallSessionService, "acquire_slot", at_slot)
    async with async_session_maker() as db, async_session_maker() as eraser, async_session_maker() as observer:
        reference = "first-slot:delete"

        async def admit():
            return await place_outbound_call(
                db,
                assistant.workspace_id,
                "+70005556677",
                assistant.id,
                phone_number_id=phone.id,
                client_reference=reference,
            )

        async def remove():
            service = PhoneNumberService(eraser)
            monkeypatch.setattr(service._sip_trunk_manager, "get_outbound_trunk", AsyncMock(return_value=None))
            return await service.delete_phone_number(phone.id, assistant.workspace_id)

        db_pid = await db.scalar(select(func.pg_backend_pid()))
        eraser_pid = await eraser.scalar(select(func.pg_backend_pid()))
        by_reference = select(Call).where(Call.client_reference == reference)
        async with asyncio.timeout(8), asyncio.TaskGroup() as tasks:
            if delete_first:
                await eraser.execute(select(PhoneNumber.id).where(PhoneNumber.id == phone.id).with_for_update())

                async def rejected():
                    with pytest.raises(NoPhoneNumber):
                        await admit()

                tasks.create_task(rejected())
                while eraser_pid not in await observer.scalar(select(func.pg_blocking_pids(db_pid))):
                    await asyncio.sleep(0.01)
                assert await remove()
            else:
                dial = tasks.create_task(admit())
                await entering_slot.wait()
                try:
                    assert await observer.scalar(by_reference) is None
                    deletion = tasks.create_task(remove())
                    while db_pid not in await observer.scalar(select(func.pg_blocking_pids(eraser_pid))):
                        await asyncio.sleep(0.01)
                finally:
                    resume.set()
        if delete_first:
            assert await observer.scalar(by_reference) is None
            queued.assert_not_awaited()
        else:
            assert deletion.result()
            queued.assert_awaited_once_with(str(dial.result().id))
            assert (await admit()).id == dial.result().id
            queued.assert_awaited_once()


@pytest.mark.parametrize("contexts", [("Заказ готов", "Заказ готов"), ("Готов", "Отменён"), ("Отменён", "Готов")])
async def test_two_simultaneous_dials_with_one_reference_place_one_call(
    committed_billing_assistant,
    monkeypatch,
    contexts,
):
    assistant = committed_billing_assistant
    workspace_id, assistant_id = assistant.workspace_id, assistant.id
    async with async_session_maker() as seed:
        seed.add(
            PhoneNumber(
                workspace_id=workspace_id,
                phone_number="+70001110001",
                source=PhoneNumberSourceEnum.PROVIDER_RENTED,
                status=PhoneNumberStatusEnum.ACTIVE,
                capabilities={"voice": True},
            )
        )
        await seed.commit()
    original = CallService.create_outbound_call
    task = AsyncMock()
    monkeypatch.setattr("src.services.dial.process_call_task.kiq", task)

    barrier = asyncio.Barrier(2)
    committed = asyncio.Event()
    reference = "workflow:race:42"

    async def simultaneous_create(service, **arguments):
        await barrier.wait()
        context = arguments["call_variables"][CALL_CONTEXT_VARIABLE]
        if contexts[0] != contexts[1] and context == contexts[1]:
            await committed.wait()
        service.db.add(
            Call(
                workspace_id=workspace_id,
                called_number="+70000000000",
                outgoing_number="+70001110001",
                status=CallStatusEnum.COMPLETED,
                summary=f"unrelated:{context}:{id(service)}",
            )
        )
        result = await original(service, **arguments)
        if contexts[0] != contexts[1] and context == contexts[0]:
            committed.set()
        return result

    monkeypatch.setattr(CallService, "create_outbound_call", simultaneous_create)

    async def dial(context):
        async with async_session_maker() as session:
            return await place_outbound_call(
                session,
                workspace_id,
                "+70005556677",
                assistant_id,
                client_reference=reference,
                context=context,
            )

    async with asyncio.timeout(10):
        results = await asyncio.gather(*(dial(context) for context in contexts), return_exceptions=True)
    async with async_session_maker() as observer:
        call = (await observer.scalars(select(Call).where(Call.client_reference == reference))).one()
        slots = (await observer.scalars(select(CallSession).where(CallSession.call_id == call.id))).all()
        unrelated = (await observer.scalars(select(Call).where(Call.summary.startswith("unrelated:")))).all()
        assert len(slots) == 1
        assert len(unrelated) == 2
        if contexts[0] == contexts[1]:
            assert [result.id for result in results] == [call.id, call.id]
        else:
            assert results[0].id == call.id
            assert isinstance(results[1], ClientReferenceConflict)
            assert results[1].existing_call_id == call.id
            assert call.call_variables[CALL_CONTEXT_VARIABLE] == contexts[0]
    task.assert_awaited_once_with(str(call.id))


async def test_retained_retry_identity_survives_source_deletion_and_lifecycle_changes(
    db_session,
    test_user,
    test_assistant,
    create_phone_number,
):
    phone = await create_phone_number()
    assistant_id, phone_id = test_assistant.id, phone.id
    scheduled_at = utcnow() + timedelta(hours=2)
    request = {
        "scheduled_at": scheduled_at,
        "phone_number_id": phone_id,
        "client_reference": "workflow:retained:42",
        "context": "Заказ №42 готов",
    }
    with patch("src.services.dial.process_call_task") as task:
        task.kiq = AsyncMock()
        call = await place_outbound_call(db_session, test_user.workspace_id, "+70005556677", assistant_id, **request)
        identity = call.dial_request
        call.dial_request = None
        await db_session.commit()
        legacy = await place_outbound_call(db_session, test_user.workspace_id, "+70005556677", assistant_id, **request)
        assert legacy.id == call.id
        call.dial_request = identity
        call.status = CallStatusEnum.COMPLETED
        call.scheduled_at = scheduled_at + timedelta(days=1)
        await db_session.execute(delete(PhoneNumber).where(PhoneNumber.id == phone_id))
        await db_session.execute(delete(Assistant).where(Assistant.id == assistant_id))
        await db_session.commit()
        await db_session.refresh(call)
        assert call.phone_number_id is None
        assert call.assistant_id is None
        replay = await place_outbound_call(db_session, test_user.workspace_id, "+70005556677", assistant_id, **request)
        assert replay.id == call.id
        assert replay.status is CallStatusEnum.COMPLETED
        assert replay.dial_request == identity
        task.kiq.assert_not_awaited()


async def test_a_client_reference_belongs_to_its_workspace(
    db_session,
    test_user,
    create_test_user,
    create_assistant,
    create_phone_number,
):
    foreign = await create_test_user()
    with patch("src.services.dial.process_call_task") as task:
        task.kiq = AsyncMock()
        calls = []
        for owner in (test_user, foreign):
            assistant = await create_assistant(owner=owner)
            await create_phone_number(owner=owner)
            calls.append(
                await place_outbound_call(
                    db_session,
                    owner.workspace_id,
                    "+70005556677",
                    assistant.id,
                    client_reference="workflow:shared-spelling:42",
                )
            )
    assert calls[0].id != calls[1].id
    assert calls[0].workspace_id != calls[1].workspace_id
    assert task.kiq.await_count == 2


async def test_reusing_a_reference_for_a_different_number_is_a_conflict_not_a_silent_replay(
    db_session,
    test_user,
    create_phone_number,
    create_assistant,
):
    await create_phone_number(phone_number="+70001110001")
    assistant = await create_assistant()
    await db_session.commit()
    await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+70005556677",
        assistant.id,
        client_reference="crm-9",
    )

    with pytest.raises(ClientReferenceConflict):
        await place_outbound_call(
            db_session,
            test_user.workspace_id,
            "+70005550000",
            assistant.id,
            client_reference="crm-9",
        )


async def test_reusing_a_reference_with_a_different_assistant_is_a_conflict(
    db_session,
    test_user,
    create_phone_number,
    create_assistant,
):
    await create_phone_number(phone_number="+70001110001")
    first = await create_assistant()
    second = await create_assistant(name="Другой ассистент")
    await db_session.commit()
    await place_outbound_call(db_session, test_user.workspace_id, "+70005556677", first.id, client_reference="crm-10")

    with pytest.raises(ClientReferenceConflict):
        await place_outbound_call(
            db_session,
            test_user.workspace_id,
            "+70005556677",
            second.id,
            client_reference="crm-10",
        )


async def test_the_same_request_with_a_differently_formatted_number_still_replays(
    db_session,
    test_user,
    create_phone_number,
    create_assistant,
):
    await create_phone_number(phone_number="+70001110001")
    assistant = await create_assistant()
    await db_session.commit()
    winner = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+70005556677",
        assistant.id,
        client_reference="crm-11",
    )

    replay = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+7 000 555-66-77",
        assistant.id,
        client_reference="crm-11",
    )

    assert replay.id == winner.id


async def test_a_call_that_cannot_be_enqueued_is_not_left_behind_as_queued(
    db_session,
    test_user,
    test_assistant,
    create_phone_number,
):
    await create_phone_number()
    with patch("src.services.dial.process_call_task") as task:
        task.kiq = AsyncMock(side_effect=RuntimeError("broker down"))
        with pytest.raises(RuntimeError):
            await place_outbound_call(
                db_session,
                test_user.workspace_id,
                "+70001234567",
                test_assistant.id,
                client_reference="mcp:retry-me",
            )

    remaining = (await db_session.execute(select(Call).where(Call.workspace_id == test_user.workspace_id))).scalars()
    assert list(remaining) == []


async def test_lost_publish_ack_preserves_worker_claim_and_client_reference(
    committed_billing_world,
    committed_billing_assistant,
):
    workspace_id = committed_billing_world.workspace_id
    assistant_id = committed_billing_assistant.id
    async with async_session_maker() as db:
        phone = PhoneNumber(
            workspace_id=workspace_id,
            phone_number="+70000000049",
            source=PhoneNumberSourceEnum.PROVIDER_RENTED,
            status=PhoneNumberStatusEnum.ACTIVE,
        )
        db.add(phone)
        await db.commit()

        async def accept_then_lose_ack(call_id):
            await process_call_task(call_id)
            raise TimeoutError()

        with (
            patch("src.services.dial.process_call_task.kiq", side_effect=accept_then_lose_ack),
            patch("src.taskiq.tasks.call.RateLimiter.wait_for_token", new_callable=AsyncMock),
            patch(
                "src.taskiq.tasks.call._initiate_livekit_call", new_callable=AsyncMock, return_value="room"
            ) as carrier,
        ):
            call = await place_outbound_call(db, workspace_id, "+70000000050", assistant_id, client_reference="crm-one")
            replay = await place_outbound_call(
                db,
                workspace_id,
                "+70000000050",
                assistant_id,
                client_reference="crm-one",
            )
            assert replay.id == call.id and call.dial_claimed_at is not None
            assert await db.scalar(select(CallSession.id).where(CallSession.call_id == call.id))
            carrier.assert_awaited_once()


async def test_a_retry_after_a_failed_enqueue_really_dials(db_session, test_user, test_assistant, create_phone_number):
    await create_phone_number()
    with patch("src.services.dial.process_call_task") as task:
        task.kiq = AsyncMock(side_effect=RuntimeError("broker down"))
        with pytest.raises(RuntimeError):
            await place_outbound_call(
                db_session,
                test_user.workspace_id,
                "+70001234567",
                test_assistant.id,
                client_reference="mcp:retry-me",
            )

        task.kiq = AsyncMock()
        call = await place_outbound_call(
            db_session,
            test_user.workspace_id,
            "+70001234567",
            test_assistant.id,
            client_reference="mcp:retry-me",
        )

    assert call.status == CallStatusEnum.QUEUED
    task.kiq.assert_awaited_once_with(str(call.id))


def test_every_call_enqueue_goes_through_the_dial_module():
    src_root = Path(inspect.getfile(dial_module)).resolve().parents[1]
    owner = src_root / "services" / "dial.py"
    definition = src_root / "taskiq" / "tasks" / "call.py"

    offenders = []
    for path in src_root.rglob("*.py"):
        if path in (owner, definition):
            continue
        offenders.extend(
            f"{path.relative_to(src_root)}:{node.lineno}"
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Name) and node.id == "process_call_task"
        )

    assert offenders == []
