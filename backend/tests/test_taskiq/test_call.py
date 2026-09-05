from unittest.mock import AsyncMock, patch

import pytest
from tests.conftest import active_session_for

from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.enums.telephony import CallStatusEnum, PhoneNumberSourceEnum
from src.handlers.call_helpers.telephony.livekit_control import LiveKitControlClient
from src.services.call_session import CallSessionService
from src.services.do_not_call import DO_NOT_CALL_DETAIL, record_do_not_call
from src.taskiq.tasks.call import BYOC_TRUNK_MISSING_ERROR, _requeue_rate_limited, process_call_task


async def test_process_call_task_success(
    db_session,
    test_user,
    create_call,
    create_phone_number,
    clean_global_rate_limit,
):
    phone = await create_phone_number()  # provider defaults to LIVEKIT — exercises the LiveKit origination path
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=phone.id)
    await db_session.commit()

    with patch(
        "src.taskiq.tasks.call._initiate_livekit_call",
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
        "src.taskiq.tasks.call._initiate_livekit_call",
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
        patch("src.taskiq.tasks.call._initiate_livekit_call", AsyncMock()) as mock_initiate,
    ):
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.CANCELLED
    mock_initiate.assert_not_called()  # never reached the carrier dial
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.CANCELLED
    # The reserved slot is released, not left dangling for the stale-session reaper.
    assert await active_session_for(db_session, call.id) is None


async def test_a_number_that_revoked_consent_is_never_dialled(
    db_session,
    test_user,
    create_call,
    create_phone_number,
    clean_global_rate_limit,
):
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=phone.id)
    await record_do_not_call(db_session, test_user.workspace_id, call.called_number, call.id, "asked on a call")
    await db_session.commit()
    await CallSessionService(db_session).acquire_slot(call.id, phone.id, test_user.workspace_id)

    with patch("src.taskiq.tasks.call._initiate_livekit_call", AsyncMock()) as mock_initiate:
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.CANCELLED
    mock_initiate.assert_not_called()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.CANCELLED
    assert call.error == DO_NOT_CALL_DETAIL
    assert await active_session_for(db_session, call.id) is None


async def test_a_cancelled_call_is_never_dialled(
    db_session,
    test_user,
    create_call,
    clean_global_rate_limit,
):
    call = await create_call(status=CallStatusEnum.CANCELLED)
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.call.can_workspace_make_calls", AsyncMock(return_value=(True, ""))),
        patch("src.taskiq.tasks.call._initiate_livekit_call", AsyncMock()) as mock_initiate,
    ):
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.CANCELLED
    mock_initiate.assert_not_called()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.CANCELLED


@pytest.mark.parametrize(
    "arriving_status",
    [CallStatusEnum.QUEUED, CallStatusEnum.PROCESSING],
    ids=["immediate_dial", "pacer_promoted"],
)
async def test_both_legitimate_arrivals_still_dial(
    arriving_status,
    db_session,
    test_user,
    create_call,
    create_phone_number,
    clean_global_rate_limit,
):
    phone = await create_phone_number()
    call = await create_call(status=arriving_status, phone_number_id=phone.id)
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.call.can_workspace_make_calls", AsyncMock(return_value=(True, ""))),
        patch("src.taskiq.tasks.call._initiate_livekit_call", AsyncMock()) as mock_initiate,
    ):
        await process_call_task(str(call.id))

    mock_initiate.assert_called_once()


async def test_process_call_task_gates_platform_calls_too(
    db_session,
    test_user,
    create_call,
    clean_global_rate_limit,
):
    platform_number = "+74950004002"
    call = await create_call(
        status=CallStatusEnum.QUEUED,
        outgoing_number=platform_number,
        phone_number_id=None,
    )
    await db_session.commit()

    with (
        patch("src.services.phone_number.CONFIG.PLATFORM_CALLER_ID", platform_number),
        patch(
            "src.taskiq.tasks.call.can_workspace_make_calls",
            AsyncMock(return_value=(False, "Trial limit reached")),
        ) as mock_gate,
    ):
        await process_call_task(str(call.id))

    mock_gate.assert_awaited_once()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.CANCELLED
    assert call.error == "Trial limit reached"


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


async def test_process_call_task_requeues_immediate_call_on_rate_limit_timeout(
    db_session,
    create_call,
    create_phone_number,
    create_campaign,
):
    phone = await create_phone_number()
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        phone_number_id=phone.id,
        campaign_id=campaign.id,
        schedule_type=ScheduleTypeEnum.IMMEDIATE,
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.call.can_workspace_make_calls", AsyncMock(return_value=(True, None))),
        patch("src.taskiq.tasks.call.RateLimiter.wait_for_token", AsyncMock(side_effect=TimeoutError("no token"))),
        patch("src.taskiq.tasks.call._initiate_livekit_call", AsyncMock()) as mock_dial,
    ):
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.QUEUED  # requeued for the next dial tick, not dropped
    mock_dial.assert_not_called()  # never originated
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.QUEUED


async def test_process_call_task_requeues_recurring_campaign_call_on_rate_limit_timeout(
    db_session,
    create_call,
    create_phone_number,
    create_campaign,
):
    phone = await create_phone_number()
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        phone_number_id=phone.id,
        campaign_id=campaign.id,
        schedule_type=ScheduleTypeEnum.RECURRING,
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.call.can_workspace_make_calls", AsyncMock(return_value=(True, None))),
        patch("src.taskiq.tasks.call.RateLimiter.wait_for_token", AsyncMock(side_effect=TimeoutError("no token"))),
        patch("src.taskiq.tasks.call._initiate_livekit_call", AsyncMock()) as mock_dial,
    ):
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.QUEUED
    mock_dial.assert_not_called()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.QUEUED


async def test_requeue_rate_limited_cancels_when_campaign_stopped_mid_wait(
    db_session,
    create_call,
    create_campaign,
):
    campaign = await create_campaign(status=CampaignStatusEnum.STOPPED)
    call = await create_call(
        campaign_id=campaign.id,
        status=CallStatusEnum.PROCESSING,
        schedule_type=ScheduleTypeEnum.IMMEDIATE,
    )
    await db_session.commit()

    result = await _requeue_rate_limited(call.id)

    assert result["status"] == CallStatusEnum.CANCELLED
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.CANCELLED


async def test_process_call_task_requeues_campaignless_scheduled_on_rate_limit_timeout(
    db_session,
    create_call,
    create_phone_number,
):
    phone = await create_phone_number()
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        phone_number_id=phone.id,
        schedule_type=ScheduleTypeEnum.SCHEDULED,
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.call.can_workspace_make_calls", AsyncMock(return_value=(True, None))),
        patch("src.taskiq.tasks.call.RateLimiter.wait_for_token", AsyncMock(side_effect=TimeoutError("no token"))),
        patch("src.taskiq.tasks.call._initiate_livekit_call", AsyncMock()) as mock_dial,
    ):
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.QUEUED
    mock_dial.assert_not_called()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.QUEUED


async def test_process_call_task_errors_non_campaign_call_on_rate_limit_timeout(
    db_session,
    create_call,
    create_phone_number,
):
    phone = await create_phone_number()
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        phone_number_id=phone.id,
        schedule_type=ScheduleTypeEnum.IMMEDIATE,
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.call.can_workspace_make_calls", AsyncMock(return_value=(True, None))),
        patch("src.taskiq.tasks.call.RateLimiter.wait_for_token", AsyncMock(side_effect=TimeoutError("no token"))),
        patch("src.taskiq.tasks.call._initiate_livekit_call", AsyncMock()) as mock_dial,
    ):
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.ERROR
    mock_dial.assert_not_called()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.ERROR


async def test_process_call_task_byoc_sip_dials_through_own_trunk(
    db_session,
    test_user,
    create_call,
    create_phone_number,
    clean_global_rate_limit,
):
    phone = await create_phone_number(
        phone_number="+74951230500",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        sip_provider_resource_id="OT_byoc_500",
    )
    call = await create_call(
        status=CallStatusEnum.QUEUED,
        phone_number_id=phone.id,
        outgoing_number="+74951230500",
        called_number="+74951234567",
    )
    await db_session.commit()

    with patch.object(LiveKitControlClient, "dial_outbound", AsyncMock(return_value=True)) as mock_dial:
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.PROCESSING
    assert mock_dial.await_args.kwargs["trunk_id"] == "OT_byoc_500"  # the number's own LiveKit trunk


async def test_process_call_task_rented_number_uses_shared_trunk(
    db_session,
    test_user,
    create_call,
    create_phone_number,
    clean_global_rate_limit,
):
    phone = await create_phone_number(
        phone_number="+74951230501",
        sip_provider_resource_id="74951230501",  # rented rows carry the Exolve id, NOT a LiveKit trunk
    )
    call = await create_call(
        status=CallStatusEnum.QUEUED,
        phone_number_id=phone.id,
        outgoing_number="+74951230501",
        called_number="+74951234567",
    )
    await db_session.commit()

    with patch.object(LiveKitControlClient, "dial_outbound", AsyncMock(return_value=True)) as mock_dial:
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.PROCESSING
    assert mock_dial.await_args.kwargs["trunk_id"] is None  # shared platform trunk resolved by name


async def test_process_call_task_byoc_sip_without_trunk_fails_loud(
    db_session,
    test_user,
    create_call,
    create_phone_number,
    clean_global_rate_limit,
):
    phone = await create_phone_number(
        phone_number="+74951230502",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        sip_provider_resource_id=None,
    )
    call = await create_call(
        status=CallStatusEnum.QUEUED,
        phone_number_id=phone.id,
        outgoing_number="+74951230502",
        called_number="+74951234567",
    )
    await db_session.commit()

    with patch.object(LiveKitControlClient, "dial_outbound", AsyncMock(return_value=True)) as mock_dial:
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.ERROR
    mock_dial.assert_not_awaited()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.ERROR
    assert call.error == BYOC_TRUNK_MISSING_ERROR
