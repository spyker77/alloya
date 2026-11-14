import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest
from google.protobuf.message import DecodeError
from sqlalchemy import select

from src.config import CONFIG
from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.enums.telephony import (
    CallOutcomeEnum,
    CallSessionStatusEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
)
from src.handlers.call_helpers.telephony.livekit_control import LiveKitControlClient
from src.handlers.call_helpers.telephony.livekit_sip_trunks import outbound_room_name
from src.infrastructure.db import db_context
from src.infrastructure.rate_limiter import RateLimiter
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.campaign import Campaign
from src.services.call import CallService
from src.services.call_session import CallSessionService
from src.services.campaign import CampaignCallsPreventDeletion, CampaignService
from src.services.do_not_call import DO_NOT_CALL_DETAIL, record_do_not_call
from src.taskiq.tasks.call import _requeue_rate_limited, process_call_task
from src.utils.time_utils import utcnow
from tests.conftest import active_session_for


async def test_process_call_task_success(
    db_session,
    test_user,
    create_call,
    create_phone_number,
    clean_global_rate_limit,
):
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=phone.id, outgoing_number=phone.phone_number)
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

    call = await create_call(status=CallStatusEnum.QUEUED, outgoing_number="+14155551111", phone_number_id=phone.id)
    await db_session.commit()

    await redis_client.set(f"phone:{phone.id}:active_calls", "1")
    await redis_client.sadd(f"phone:{phone.id}:calls", str(call.id))

    with patch(
        "src.taskiq.tasks.call._initiate_livekit_call",
        AsyncMock(return_value="CA1234567890"),
    ):
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.PROCESSING
    assert result["call_sid"] == "CA1234567890"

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
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=phone.id, outgoing_number=phone.phone_number)
    await db_session.commit()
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
    mock_initiate.assert_not_called()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.CANCELLED
    assert await active_session_for(db_session, call.id) is None


@pytest.mark.parametrize("withdraw_first", [True, False])
async def test_a_number_that_revoked_consent_is_never_dialled(committed_billing_world, monkeypatch, withdraw_first):
    monkeypatch.setattr(CONFIG, "PLATFORM_CALLER_ID", "+74951230000")
    async with db_context() as db:
        call = Call(
            workspace_id=committed_billing_world.workspace_id,
            called_number="+74951234568",
            outgoing_number=CONFIG.PLATFORM_CALLER_ID,
            status=CallStatusEnum.QUEUED,
        )
        db.add(call)
        await db.flush()
        await CallSessionService(db).acquire_slot(call.id, None, call.workspace_id)

    async def withdraw():
        async with db_context() as db:
            await record_do_not_call(db, call.workspace_id, call.called_number, call.id, "caller_request")
            await db.commit()

    async def wait(**kwargs):
        if withdraw_first:
            await withdraw()

    async def originate(**kwargs):
        if not withdraw_first:
            await withdraw()
        return True

    with (
        patch.object(RateLimiter, "wait_for_token", side_effect=wait),
        patch.object(LiveKitControlClient, "dial_outbound", side_effect=originate) as dial,
    ):
        await process_call_task(str(call.id))
        await process_call_task(str(call.id))
    assert dial.await_count == (0 if withdraw_first else 1)
    async with db_context() as db:
        job = await db.get_one(Call, call.id)
        slot = (await db.scalars(select(CallSession).where(CallSession.call_id == call.id))).one()
    if withdraw_first:
        assert (job.status, job.error, job.dial_claimed_at) == (CallStatusEnum.CANCELLED, DO_NOT_CALL_DETAIL, None)
        assert slot.status == CallSessionStatusEnum.ENDED
    else:
        assert job.status == CallStatusEnum.PROCESSING and job.dial_claimed_at
        assert slot.status == CallSessionStatusEnum.CONNECTING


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
    call = await create_call(status=arriving_status, phone_number_id=phone.id, outgoing_number=phone.phone_number)
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.call.can_workspace_make_calls", AsyncMock(return_value=(True, ""))),
        patch(
            "src.taskiq.tasks.call._initiate_livekit_call",
            AsyncMock(return_value=outbound_room_name(call.id)),
        ) as mock_initiate,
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
    mock_gate.assert_not_called()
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
    assert call.dial_claimed_at is None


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

    assert result["status"] == CallStatusEnum.QUEUED
    mock_dial.assert_not_called()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.QUEUED
    assert call.dial_claimed_at is None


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
    assert call.dial_claimed_at is None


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
    assert call.dial_claimed_at is None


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
    assert mock_dial.await_args.kwargs["trunk_id"] == "OT_byoc_500"


async def test_process_call_task_rented_number_uses_shared_trunk(
    db_session,
    test_user,
    create_call,
    create_phone_number,
    clean_global_rate_limit,
):
    phone = await create_phone_number(
        phone_number="+74951230501",
        sip_provider_resource_id="74951230501",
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
    assert mock_dial.await_args.kwargs["trunk_id"] is None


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
    assert "исходящий SIP-транк" in call.error


@pytest.mark.parametrize("answered,carrier_first", [(False, True), (False, False), (True, True), (True, False)])
async def test_lost_origination_ack_preserves_the_carrier_result(
    committed_billing_world,
    clean_global_rate_limit,
    monkeypatch,
    answered,
    carrier_first,
):
    monkeypatch.setattr(CONFIG, "PLATFORM_CALLER_ID", "+74951234567")
    async with db_context() as db:
        call = Call(
            workspace_id=committed_billing_world.workspace_id,
            outgoing_number=CONFIG.PLATFORM_CALLER_ID,
            called_number="+74951234568",
            status=CallStatusEnum.QUEUED,
        )
        db.add(call)
        await db.commit()
        call_id = call.id

    async def carrier_result():
        async with db_context() as db:
            if answered:
                assert await CallService(db).get_outbound_call_for_bridge(outbound_room_name(call_id))
                assert await CallSessionService(db).activate_session(call_id, {})
                return
            assert await CallService.finalize_unanswered_outbound(db, call_id, EndCallReasonEnum.DIAL_REJECTED)

    entered, release = asyncio.Event(), asyncio.Event()

    async def lose_reply(*args):
        entered.set()
        await release.wait()
        raise (DecodeError() if answered else TimeoutError())

    lk = MagicMock()
    originate = lk.sip.create_sip_participant = AsyncMock(side_effect=lose_reply)
    lk.aclose = AsyncMock()
    with (
        patch.object(LiveKitControlClient, "_api", return_value=lk),
        patch.object(LiveKitControlClient, "resolve_outbound_trunk_id", AsyncMock(return_value="ST_fixture")),
    ):
        worker = asyncio.create_task(process_call_task(str(call_id)))
        try:
            async with asyncio.timeout(5):
                await entered.wait()
            if carrier_first:
                await carrier_result()
        finally:
            release.set()
            await worker
        if not carrier_first:
            await carrier_result()
        await process_call_task(str(call_id))
    assert originate.await_count == 1
    async with db_context() as db:
        call = await db.get_one(Call, call_id)
        assert call.call_sid == outbound_room_name(call_id)
        session = (await db.scalars(select(CallSession).where(CallSession.call_id == call_id))).one()
        if answered:
            assert call.status == CallStatusEnum.PROCESSING and call.error is None
            assert session.status == CallSessionStatusEnum.ACTIVE and session.ended_at is None
            return
        assert (call.status, call.end_call_reason, call.outcome, call.error) == (
            CallStatusEnum.COMPLETED,
            EndCallReasonEnum.DIAL_REJECTED,
            CallOutcomeEnum.NO_CONNECTION,
            None,
        )
        assert call.started_at is None and call.billing_plan_id is None and call.duration == call.billed_cost == 0
        assert session.ended_at is not None


async def test_refusal_survives_campaign_pause_and_task_redelivery(create_call, create_campaign, db_session):
    campaign = await create_campaign(status=CampaignStatusEnum.PAUSED)
    call = await create_call(campaign_id=campaign.id, status=CallStatusEnum.PROCESSING, duration=0)
    assert await CallService.finalize_unanswered_outbound(db_session, call.id, EndCallReasonEnum.DIAL_REJECTED)
    with patch.object(LiveKitControlClient, "dial_outbound", AsyncMock()) as dial:
        await process_call_task(str(call.id))
    dial.assert_not_awaited()
    await db_session.refresh(call)
    assert (call.status, call.end_call_reason) == (CallStatusEnum.COMPLETED, EndCallReasonEnum.DIAL_REJECTED)


async def test_replayed_dial_task_cannot_originate_again(committed_billing_world, clean_global_rate_limit, monkeypatch):
    monkeypatch.setattr(CONFIG, "PLATFORM_CALLER_ID", "+74951234567")
    async with db_context() as db:
        call = Call(
            workspace_id=committed_billing_world.workspace_id,
            outgoing_number=CONFIG.PLATFORM_CALLER_ID,
            called_number="+74951234568",
            status=CallStatusEnum.PROCESSING,
        )
        db.add(call)
        await db.commit()
        call_id = call.id
    entered, release = asyncio.Event(), asyncio.Event()

    async def originate(*args):
        if not entered.is_set():
            entered.set()
            await release.wait()
        return outbound_room_name(call_id)

    with patch("src.taskiq.tasks.call._initiate_livekit_call", side_effect=originate) as dial:
        first = asyncio.create_task(process_call_task(str(call_id)))
        try:
            async with asyncio.timeout(5):
                await entered.wait()
                await process_call_task(str(call_id))
        finally:
            release.set()
            await first
        await process_call_task(str(call_id))
    assert dial.await_count == 1


async def test_retryable_preflight_read_does_not_consume_dial(
    create_call,
    create_phone_number,
    clean_global_rate_limit,
):
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=phone.id, outgoing_number=phone.phone_number)
    call_id = str(call.id)
    assert process_call_task.labels["retry_on_error"] is True
    async with db_context() as db:
        await CallSessionService(db).acquire_slot(call.id, phone.id, call.workspace_id)
    with (
        patch("src.taskiq.tasks.call.can_workspace_make_calls", AsyncMock(side_effect=[TimeoutError(), (True, "")])),
        patch.object(LiveKitControlClient, "dial_outbound", AsyncMock(return_value=True)) as dial,
    ):
        with pytest.raises(TimeoutError):
            await process_call_task(call_id)
        async with db_context() as db:
            job = await db.get_one(Call, UUID(call_id))
            assert job.status == CallStatusEnum.PROCESSING and job.dial_claimed_at is None
        await process_call_task(call_id)
    dial.assert_awaited_once()


async def test_retired_connecting_slot_during_token_wait_cannot_ring(create_call, create_phone_number, db_session):
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id)
    sessions = CallSessionService(db_session)
    slot = await sessions.acquire_slot(call.id, phone.id, call.workspace_id)

    async def expire(**kwargs):
        slot.last_heartbeat_at = utcnow() - timedelta(hours=1)
        await db_session.commit()
        assert await sessions.cleanup_stale_sessions() >= 1

    with (
        patch("src.taskiq.tasks.call.RateLimiter.wait_for_token", side_effect=expire),
        patch.object(LiveKitControlClient, "dial_outbound", AsyncMock(return_value=True)) as dial,
    ):
        await process_call_task(str(call.id))
    dial.assert_not_awaited()
    await db_session.refresh(call)
    assert call.end_call_reason == EndCallReasonEnum.HEARTBEAT_TIMEOUT
    assert (await db_session.scalars(select(CallSession).where(CallSession.call_id == call.id))).one().id == slot.id


@pytest.mark.parametrize(
    ("operation", "held_status"),
    [
        ("stop_campaign", CallStatusEnum.CANCELLED),
        ("delete_campaign", CallStatusEnum.CANCELLED),
        ("rerun_campaign", CallStatusEnum.CANCELLED),
        ("pause_campaign", CallStatusEnum.QUEUED),
    ],
)
@pytest.mark.parametrize("before_claim", [True, False])
async def test_campaign_change_orders_against_final_dial_claim(
    committed_billing_assistant,
    clean_global_rate_limit,
    monkeypatch,
    operation,
    held_status,
    before_claim,
):
    monkeypatch.setattr(CONFIG, "PLATFORM_CALLER_ID", "+74951234567")
    async with db_context() as db:
        campaign = Campaign(
            workspace_id=committed_billing_assistant.workspace_id,
            assistant_id=committed_billing_assistant.id,
            name="Обзвон",
            status=CampaignStatusEnum.RUNNING,
        )
        db.add(campaign)
        await db.flush()
        call = Call(
            campaign_id=campaign.id,
            workspace_id=campaign.workspace_id,
            outgoing_number=CONFIG.PLATFORM_CALLER_ID,
            called_number="+74951234568",
            status=CallStatusEnum.PROCESSING,
        )
        db.add(call)
        await db.commit()
    actual_wait = RateLimiter.wait_for_token

    async def change_campaign():
        async with db_context() as db:
            service = CampaignService(db)
            if operation in ("delete_campaign", "rerun_campaign"):
                await service.stop_campaign(campaign.id, campaign.workspace_id)
            if operation == "delete_campaign" and not before_claim:
                with pytest.raises(CampaignCallsPreventDeletion):
                    await service.delete_campaign(campaign.id, campaign.workspace_id)
                return
            await getattr(service, operation)(campaign.id, campaign.workspace_id)

    async def wait(**kwargs):
        if before_claim:
            await change_campaign()
        await actual_wait(**kwargs)

    async def dial(**kwargs):
        if not before_claim:
            await change_campaign()
        return True

    with (
        patch.object(RateLimiter, "wait_for_token", side_effect=wait),
        patch.object(LiveKitControlClient, "dial_outbound", side_effect=dial) as outbound,
    ):
        await process_call_task(str(call.id))

    async with db_context() as db:
        call = await db.get_one(Call, call.id)
    assert outbound.await_count == (0 if before_claim else 1)
    assert (call.dial_claimed_at is None) == before_claim
    assert call.status == (held_status if before_claim else CallStatusEnum.PROCESSING)
    if operation == "delete_campaign":
        assert call.campaign_id == (None if before_claim else campaign.id)


@pytest.mark.parametrize("change", ["other_workspace", "suspended", "trunk_changed", "wrong_did"])
async def test_final_claim_checks_the_number_after_pacing(
    change,
    create_phone_number,
    create_call,
    db_session,
    create_test_user,
    clean_global_rate_limit,
):
    phone = await create_phone_number(source=PhoneNumberSourceEnum.BYOC_SIP, sip_provider_resource_id="ST_before")
    call = await create_call(
        status=CallStatusEnum.QUEUED,
        phone_number_id=phone.id,
        outgoing_number="+74951234678" if change == "wrong_did" else phone.phone_number,
    )
    slot = await CallSessionService(db_session).acquire_slot(call.id, phone.id, call.workspace_id)

    async def change_phone(**kwargs):
        if change == "other_workspace":
            phone.workspace_id = (await create_test_user()).workspace_id
        elif change == "suspended":
            phone.status = PhoneNumberStatusEnum.SUSPENDED
        elif change == "trunk_changed":
            phone.sip_provider_resource_id = "ST_after"
        await db_session.commit()

    with (
        patch.object(RateLimiter, "wait_for_token", side_effect=change_phone),
        patch.object(LiveKitControlClient, "dial_outbound", AsyncMock(return_value=True)) as dial,
    ):
        await process_call_task(str(call.id))
    await db_session.refresh(call)
    await db_session.refresh(slot)
    if change == "trunk_changed":
        assert dial.await_args.kwargs["trunk_id"] == "ST_after"
        assert call.dial_claimed_at and call.call_sid
    else:
        dial.assert_not_awaited()
        assert call.status == CallStatusEnum.ERROR and call.ended_at and call.dial_claimed_at is None
        assert slot.status == CallSessionStatusEnum.FAILED
