from unittest.mock import AsyncMock, patch

from src.enums.campaign import CampaignStatusEnum
from src.enums.telephony import CallStatusEnum
from src.services.call_session import CallSessionService
from src.taskiq.tasks.call import process_call_task


async def test_process_call_task_success(
    db_session,
    test_user,
    create_call,
    create_phone_number,
    clean_global_rate_limit,
):
    phone = await create_phone_number()  # provider defaults to VOXIMPLANT — exercises the Voximplant origination path
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=phone.id)
    await db_session.commit()

    with patch(
        "src.taskiq.tasks.call._initiate_voximplant_call",
        AsyncMock(return_value="CA1234567890"),
    ):
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.PROCESSING
    assert result["call_sid"] == "CA1234567890"

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.PROCESSING
    assert call.call_sid == "CA1234567890"


async def test_process_call_task_with_pre_acquired_slot(
    db_session,
    test_user,
    create_call,
    create_phone_number,
    redis_client,
    clean_global_rate_limit,
):
    phone = await create_phone_number(phone_number="+14155551111")
    await db_session.commit()

    # Create a call using this phone number.
    call = await create_call(status=CallStatusEnum.QUEUED, outgoing_number="+14155551111", phone_number_id=phone.id)
    await db_session.commit()

    # Simulate pre-acquired slot (as would be done by the API endpoint).
    await redis_client.set(f"phone:{phone.id}:active_calls", "1")
    await redis_client.sadd(f"phone:{phone.id}:calls", str(call.id))

    with patch(
        "src.taskiq.tasks.call._initiate_voximplant_call",
        AsyncMock(return_value="CA1234567890"),
    ):
        result = await process_call_task(str(call.id))

    # Task should succeed using the pre-acquired slot.
    assert result["status"] == CallStatusEnum.PROCESSING
    assert result["call_sid"] == "CA1234567890"

    # Slot count should remain at 1 (slot not released since call is processing).
    active_calls = await redis_client.get(f"phone:{phone.id}:active_calls")
    assert int(active_calls) == 1


async def test_process_call_task_blocked_when_billing_inactive(
    db_session,
    test_user,
    create_call,
    create_phone_number,
    clean_global_rate_limit,
):
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=phone.id)
    await db_session.commit()
    # Mirror create_call: a CONNECTING session slot exists before the task runs.
    await CallSessionService(db_session).acquire_slot(call.id, phone.id, test_user.workspace_id)

    with (
        patch(
            "src.taskiq.tasks.call.can_workspace_make_calls",
            AsyncMock(return_value=(False, "no active subscription")),
        ),
        patch("src.taskiq.tasks.call._initiate_voximplant_call", AsyncMock()) as mock_initiate,
    ):
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.CANCELLED
    mock_initiate.assert_not_called()  # never reached the carrier dial
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.CANCELLED
    # The reserved slot is released, not left dangling for the stale-session reaper.
    assert await CallSessionService(db_session).get_active_session_for_call(call.id) is None


async def test_process_call_task_test_call_skips_billing_gate(
    db_session,
    test_user,
    create_call,
    clean_global_rate_limit,
):
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=None)
    await db_session.commit()

    with patch("src.taskiq.tasks.call.can_workspace_make_calls", AsyncMock()) as mock_gate:
        await process_call_task(str(call.id))

    mock_gate.assert_not_called()  # exempt — gate skipped entirely
    await db_session.refresh(call)
    assert call.status != CallStatusEnum.CANCELLED  # never billing-blocked


async def test_process_call_task_cancels_when_campaign_stopped(db_session, create_call, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.STOPPED)
    call = await create_call(campaign_id=campaign.id, status=CallStatusEnum.PROCESSING)
    await db_session.commit()

    with patch("src.taskiq.tasks.call.can_workspace_make_calls", AsyncMock()) as mock_gate:
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.CANCELLED
    mock_gate.assert_not_called()  # short-circuited before billing/origination
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.CANCELLED


async def test_process_call_task_requeues_when_campaign_paused(db_session, create_call, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.PAUSED)
    call = await create_call(campaign_id=campaign.id, status=CallStatusEnum.PROCESSING)
    await db_session.commit()

    with patch("src.taskiq.tasks.call.can_workspace_make_calls", AsyncMock()) as mock_gate:
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.QUEUED
    mock_gate.assert_not_called()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.QUEUED
