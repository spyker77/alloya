from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.enums.telephony import CallDirectionEnum, CallStatusEnum
from src.services.dial import (
    AssistantNotFound,
    BillingNotAllowed,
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
