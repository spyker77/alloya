import ast
import inspect
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select

import src.services.dial as dial_module
from src.ai.prompt_assembler import CALL_CONTEXT_VARIABLE
from src.enums.telephony import CallDirectionEnum, CallStatusEnum
from src.models.call import Call
from src.services.call import CallService
from src.services.dial import (
    AssistantNotFound,
    BillingNotAllowed,
    ClientReferenceConflict,
    DestinationBlocked,
    NoPhoneNumber,
    ScheduledInPast,
    place_outbound_call,
)
from src.utils.time_utils import utcnow


async def test_place_outbound_call_success(db_session, test_user, test_assistant, create_phone_number):
    await create_phone_number()
    with patch("src.services.dial.process_call_task") as task:
        task.kiq = AsyncMock()
        call = await place_outbound_call(db_session, test_user.workspace_id, "+79991234567", test_assistant.id)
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
            "+79991234567",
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
            "+79991234567",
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
        await place_outbound_call(db_session, test_user.workspace_id, "+79991234567", uuid4())


async def test_place_outbound_call_billing_disallowed(db_session, test_user, test_assistant, create_phone_number):
    await create_phone_number()
    with (
        patch("src.services.dial.can_workspace_make_calls", AsyncMock(return_value=(False, "no balance"))),
        pytest.raises(BillingNotAllowed) as exc,
    ):
        await place_outbound_call(db_session, test_user.workspace_id, "+79991234567", test_assistant.id)
    assert exc.value.reason == "no balance"


async def test_place_outbound_call_no_phone(db_session, test_user, test_assistant):
    with pytest.raises(NoPhoneNumber):
        await place_outbound_call(db_session, test_user.workspace_id, "+79991234567", test_assistant.id)


async def test_place_outbound_call_scheduled(db_session, test_user, test_assistant, create_phone_number):
    await create_phone_number()
    future = utcnow() + timedelta(hours=2)
    with patch("src.services.dial.process_call_task") as task:
        task.kiq = AsyncMock()
        call = await place_outbound_call(
            db_session, test_user.workspace_id, "+79991234567", test_assistant.id, scheduled_at=future
        )
    assert call.status == CallStatusEnum.SCHEDULED
    assert call.scheduled_at is not None
    task.kiq.assert_not_awaited()  # the scheduler fires it later — not enqueued now


async def test_place_outbound_call_rejects_past_schedule(db_session, test_user, test_assistant, create_phone_number):
    await create_phone_number()
    with pytest.raises(ScheduledInPast):
        await place_outbound_call(
            db_session,
            test_user.workspace_id,
            "+79991234567",
            test_assistant.id,
            scheduled_at=utcnow() - timedelta(minutes=1),
        )


async def test_outbound_caller_id_is_deterministic_when_a_workspace_has_several_numbers(
    db_session,
    test_user,
    create_phone_number,
    create_assistant,
):
    first = await create_phone_number(phone_number="+79001110001")
    await create_phone_number(phone_number="+79001110002")
    await create_phone_number(phone_number="+79001110003")
    assistant = await create_assistant()
    await db_session.commit()

    picks = set()
    for _ in range(3):
        call = await place_outbound_call(db_session, test_user.workspace_id, "+79995556677", assistant.id)
        picks.add(call.outgoing_number)

    assert picks == {first.phone_number}


async def test_the_caller_chooses_which_number_to_call_from(
    db_session,
    test_user,
    create_phone_number,
    create_assistant,
):
    await create_phone_number(phone_number="+79001110001")
    second = await create_phone_number(phone_number="+79001110002")
    assistant = await create_assistant()
    await db_session.commit()

    call = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+79995556677",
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
    await create_phone_number(phone_number="+79001110001")
    assistant = await create_assistant()
    await db_session.commit()

    first = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+79995556677",
        assistant.id,
        client_reference="crm-42",
    )
    second = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+79995556677",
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
    await create_phone_number(phone_number="+79001110001")
    assistant = await create_assistant()
    await db_session.commit()

    first = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+79995556677",
        assistant.id,
        client_reference="crm-1",
    )
    second = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+79995556677",
        assistant.id,
        client_reference="crm-2",
    )

    assert second.id != first.id


async def test_two_simultaneous_dials_with_one_reference_place_one_call(
    db_session,
    test_user,
    create_phone_number,
    create_assistant,
    monkeypatch,
):
    await create_phone_number(phone_number="+79001110001")
    assistant = await create_assistant()
    await db_session.commit()

    winner = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+79995556677",
        assistant.id,
        client_reference="crm-race",
    )

    real_find = CallService.find_by_client_reference
    reads = {"n": 0}

    async def racing_find(self, workspace_id, client_reference):
        reads["n"] += 1
        if reads["n"] == 1:
            return None
        return await real_find(self, workspace_id, client_reference)

    monkeypatch.setattr(CallService, "find_by_client_reference", racing_find)

    loser = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+79995556677",
        assistant.id,
        client_reference="crm-race",
    )

    assert loser.id == winner.id
    rows = await db_session.execute(select(Call).where(Call.client_reference == "crm-race"))
    assert len(rows.scalars().all()) == 1


async def test_reusing_a_reference_for_a_different_number_is_a_conflict_not_a_silent_replay(
    db_session,
    test_user,
    create_phone_number,
    create_assistant,
):
    await create_phone_number(phone_number="+79001110001")
    assistant = await create_assistant()
    await db_session.commit()
    await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+79995556677",
        assistant.id,
        client_reference="crm-9",
    )

    with pytest.raises(ClientReferenceConflict):
        await place_outbound_call(
            db_session,
            test_user.workspace_id,
            "+79995550000",
            assistant.id,
            client_reference="crm-9",
        )


async def test_reusing_a_reference_with_a_different_assistant_is_a_conflict(
    db_session,
    test_user,
    create_phone_number,
    create_assistant,
):
    await create_phone_number(phone_number="+79001110001")
    first = await create_assistant()
    second = await create_assistant(name="Другой ассистент")
    await db_session.commit()
    await place_outbound_call(db_session, test_user.workspace_id, "+79995556677", first.id, client_reference="crm-10")

    with pytest.raises(ClientReferenceConflict):
        await place_outbound_call(
            db_session,
            test_user.workspace_id,
            "+79995556677",
            second.id,
            client_reference="crm-10",
        )


async def test_the_same_request_with_a_differently_formatted_number_still_replays(
    db_session,
    test_user,
    create_phone_number,
    create_assistant,
):
    await create_phone_number(phone_number="+79001110001")
    assistant = await create_assistant()
    await db_session.commit()
    winner = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "+79995556677",
        assistant.id,
        client_reference="crm-11",
    )

    replay = await place_outbound_call(
        db_session,
        test_user.workspace_id,
        "89995556677",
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
                "+79991234567",
                test_assistant.id,
                client_reference="mcp:retry-me",
            )

    remaining = (await db_session.execute(select(Call).where(Call.workspace_id == test_user.workspace_id))).scalars()
    assert list(remaining) == []


async def test_a_retry_after_a_failed_enqueue_really_dials(db_session, test_user, test_assistant, create_phone_number):
    await create_phone_number()
    with patch("src.services.dial.process_call_task") as task:
        task.kiq = AsyncMock(side_effect=RuntimeError("broker down"))
        with pytest.raises(RuntimeError):
            await place_outbound_call(
                db_session,
                test_user.workspace_id,
                "+79991234567",
                test_assistant.id,
                client_reference="mcp:retry-me",
            )

        task.kiq = AsyncMock()
        call = await place_outbound_call(
            db_session,
            test_user.workspace_id,
            "+79991234567",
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
