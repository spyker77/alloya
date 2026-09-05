from datetime import timedelta
from unittest.mock import AsyncMock, patch

from sqlalchemy import select, update

from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.enums.telephony import CallStatusEnum
from src.models.call import Call
from src.services.campaign import CampaignService
from src.services.do_not_call import record_do_not_call
from src.services.phone_number import PhoneNumberService
from src.taskiq.tasks.campaign import (
    check_campaign_completion_task,
    process_campaign_calls_task,
    process_campaign_pending_calls_task,
    process_recurring_campaigns_task,
    process_scheduled_calls_task,
)
from src.taskiq.tasks.maintenance import reap_stuck_processing_calls_task
from src.utils.time_utils import utcnow


async def test_process_campaign_calls_task_not_running(db_session, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.DRAFT)
    await db_session.commit()

    result = await process_campaign_calls_task(str(campaign.id))

    assert result["status"] == "skipped"
    assert "draft" in result["message"].lower()


async def test_process_campaign_calls_task_no_call_list(db_session, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING, call_list=None)
    await db_session.commit()

    result = await process_campaign_calls_task(str(campaign.id))

    assert result["status"] == "error"
    assert "Нет списка контактов" in result["message"]


async def test_process_campaign_calls_task_success(db_session, test_user, create_campaign, create_phone_number):
    await create_phone_number(phone_number="+74155552222")

    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        call_list=[{"phone": "+75551111111"}, {"phone": "+75552222222"}],
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.is_within_calling_hours", return_value=True),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        result = await process_campaign_calls_task(str(campaign.id))

    assert result["status"] == "success"
    assert result["calls_created"] == 2


async def test_a_campaign_never_dials_a_number_that_revoked_consent(
    db_session,
    test_user,
    create_campaign,
    create_phone_number,
):
    await create_phone_number(phone_number="+74155554444")
    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        call_list=[{"phone": "+75551111111"}, {"phone": "+75552222222"}],
    )
    await record_do_not_call(db_session, test_user.workspace_id, "+75551111111", None, "asked on a call")
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.is_within_calling_hours", return_value=True),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()
        result = await process_campaign_calls_task(str(campaign.id))

    assert result["calls_created"] == 1
    numbers = (await db_session.execute(select(Call.called_number).where(Call.campaign_id == campaign.id))).scalars()
    assert list(numbers) == ["+75552222222"]


async def test_a_recurring_campaign_never_redials_a_number_that_revoked_consent(
    db_session,
    test_user,
    create_campaign,
    create_phone_number,
):
    await create_phone_number(phone_number="+74155555555")
    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        call_list=[{"phone": "+75553333333"}, {"phone": "+75554444444"}],
        schedule_type=ScheduleTypeEnum.RECURRING,
        cron_expression="* * * * *",
    )
    await record_do_not_call(db_session, test_user.workspace_id, "+75553333333", None, "asked on a call")
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.cron_matches_now", return_value=True),
        patch("src.taskiq.tasks.campaign.is_within_calling_hours", return_value=True),
        patch.object(CampaignService, "attestation_covers", AsyncMock(return_value=True)),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()
        await process_recurring_campaigns_task()

    numbers = set(
        (await db_session.execute(select(Call.called_number).where(Call.campaign_id == campaign.id))).scalars()
    )
    assert "+75554444444" in numbers
    assert "+75553333333" not in numbers


async def test_process_campaign_calls_task_outside_calling_hours(
    db_session,
    test_user,
    create_campaign,
    create_phone_number,
):
    await create_phone_number(phone_number="+74155553333")

    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        call_list=[{"phone": "+75551111111"}],
        calling_hours={"start": "09:00", "end": "10:00", "days": [1, 2, 3, 4, 5]},
    )
    await db_session.commit()

    result = await process_campaign_calls_task(str(campaign.id))

    # The producer creates the call regardless of hours; the pacer holds it until calling hours open.
    assert result["status"] == "success"
    assert result["calls_created"] == 1


async def test_process_campaign_pending_calls_promotes_all_ready(db_session, create_campaign, create_call):
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)
    for _ in range(3):
        await create_call(
            campaign_id=campaign.id,
            assistant_id=campaign.assistant_id,
            status=CallStatusEnum.QUEUED,
            schedule_type=ScheduleTypeEnum.IMMEDIATE,
        )
    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_call_task:
        mock_call_task.kiq = AsyncMock()
        result = await process_campaign_pending_calls_task()

    assert result["queued"] == 3
    assert mock_call_task.kiq.await_count == 3
    promoted = (
        (
            await db_session.execute(
                select(Call).where(Call.campaign_id == campaign.id, Call.status == CallStatusEnum.PROCESSING)
            )
        )
        .scalars()
        .all()
    )
    assert len(promoted) == 3


async def test_process_campaign_pending_calls_promotes_recurring_campaign(db_session, create_campaign, create_call):
    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.RECURRING,
        cron_expression="* * * * *",
    )
    call = await create_call(
        campaign_id=campaign.id,
        assistant_id=campaign.assistant_id,
        status=CallStatusEnum.QUEUED,
        schedule_type=ScheduleTypeEnum.RECURRING,
    )
    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_call_task:
        mock_call_task.kiq = AsyncMock()
        result = await process_campaign_pending_calls_task()

    assert result["queued"] == 1
    mock_call_task.kiq.assert_awaited_once_with(str(call.id))
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.PROCESSING


async def test_pacer_dials_campaignless_scheduled_call_after_activation(db_session, create_call):
    call = await create_call(
        status=CallStatusEnum.SCHEDULED,
        schedule_type=ScheduleTypeEnum.SCHEDULED,
        scheduled_at=utcnow() - timedelta(minutes=1),
    )
    await db_session.commit()

    await process_scheduled_calls_task()

    with patch("src.services.dial.process_call_task") as mock_call_task:
        mock_call_task.kiq = AsyncMock()
        result = await process_campaign_pending_calls_task()

    assert result["queued"] == 1
    mock_call_task.kiq.assert_awaited_once_with(str(call.id))
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.PROCESSING


async def test_pacer_dials_scheduled_retry_of_completed_campaign(db_session, create_campaign, create_call):
    campaign = await create_campaign(status=CampaignStatusEnum.COMPLETED)
    call = await create_call(
        campaign_id=campaign.id,
        assistant_id=campaign.assistant_id,
        status=CallStatusEnum.QUEUED,
        schedule_type=ScheduleTypeEnum.SCHEDULED,
    )
    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_call_task:
        mock_call_task.kiq = AsyncMock()
        result = await process_campaign_pending_calls_task()

    assert result["queued"] == 1
    mock_call_task.kiq.assert_awaited_once_with(str(call.id))
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.PROCESSING


async def test_pacer_holds_paused_campaign_scheduled_call(db_session, create_campaign, create_call):
    campaign = await create_campaign(status=CampaignStatusEnum.PAUSED)
    call = await create_call(
        campaign_id=campaign.id,
        assistant_id=campaign.assistant_id,
        status=CallStatusEnum.QUEUED,
        schedule_type=ScheduleTypeEnum.SCHEDULED,
    )
    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_call_task:
        mock_call_task.kiq = AsyncMock()
        result = await process_campaign_pending_calls_task()

    assert result["queued"] == 0
    mock_call_task.kiq.assert_not_called()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.QUEUED  # waits for resume


async def test_check_campaign_completion_task_ignores_non_running_campaigns(db_session, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.DRAFT)
    await db_session.commit()

    await check_campaign_completion_task()

    await db_session.refresh(campaign)
    assert campaign.status == CampaignStatusEnum.DRAFT


async def test_check_campaign_completion_task_completes_finished_campaign(db_session, create_campaign, create_call):
    # Create a running campaign.
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)

    # Create completed calls (no pending ones).
    for _ in range(3):
        await create_call(
            campaign_id=campaign.id,
            assistant_id=campaign.assistant_id,
            status=CallStatusEnum.COMPLETED,
        )

    await db_session.commit()

    result = await check_campaign_completion_task()

    assert result["checked"] >= 1
    assert result["completed"] >= 1

    # Verify campaign status was updated.
    await db_session.refresh(campaign)
    assert campaign.status == CampaignStatusEnum.COMPLETED


async def test_check_campaign_completion_task_does_not_complete_with_pending(db_session, create_campaign, create_call):
    # Create a running campaign.
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)

    # Create a mix of completed and queued calls.
    await create_call(campaign_id=campaign.id, assistant_id=campaign.assistant_id, status=CallStatusEnum.COMPLETED)
    await create_call(campaign_id=campaign.id, assistant_id=campaign.assistant_id, status=CallStatusEnum.QUEUED)

    await db_session.commit()

    result = await check_campaign_completion_task()

    assert result["checked"] >= 1
    # Should NOT complete because there are still queued calls.
    assert result["completed"] == 0

    await db_session.refresh(campaign)
    assert campaign.status == CampaignStatusEnum.RUNNING


async def test_check_campaign_completion_task_skips_recurring_campaigns(db_session, create_campaign, create_call):
    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.RECURRING,
        cron_expression="* * * * *",
    )

    # All calls completed, but recurring should still stay RUNNING.
    for _ in range(3):
        await create_call(
            campaign_id=campaign.id,
            assistant_id=campaign.assistant_id,
            status=CallStatusEnum.COMPLETED,
        )

    await db_session.commit()

    _ = await check_campaign_completion_task()

    # Campaign should NOT be completed.
    await db_session.refresh(campaign)
    assert campaign.status == CampaignStatusEnum.RUNNING


async def test_process_scheduled_calls_task_no_calls(db_session):
    result = await process_scheduled_calls_task()

    assert result["calls_activated"] == 0


async def test_process_scheduled_calls_task_activates_ready_calls(db_session, create_call):
    scheduled_time = utcnow() - timedelta(minutes=2)
    call = await create_call(
        status=CallStatusEnum.SCHEDULED,
        schedule_type=ScheduleTypeEnum.SCHEDULED,
        scheduled_at=scheduled_time,
    )
    await db_session.commit()

    result = await process_scheduled_calls_task()

    assert result["calls_activated"] == 1
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.QUEUED


async def test_process_scheduled_calls_task_activates_old_calls(db_session, create_call):
    scheduled_time = utcnow() - timedelta(minutes=10)
    call = await create_call(
        status=CallStatusEnum.SCHEDULED,
        schedule_type=ScheduleTypeEnum.SCHEDULED,
        scheduled_at=scheduled_time,
    )
    await db_session.commit()

    result = await process_scheduled_calls_task()

    assert result["calls_activated"] == 1
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.QUEUED


async def test_process_scheduled_calls_task_ignores_future_calls(db_session, create_call):
    scheduled_time = utcnow() + timedelta(minutes=30)
    call = await create_call(
        status=CallStatusEnum.SCHEDULED,
        schedule_type=ScheduleTypeEnum.SCHEDULED,
        scheduled_at=scheduled_time,
    )
    await db_session.commit()

    result = await process_scheduled_calls_task()

    assert result["calls_activated"] == 0
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.SCHEDULED  # not due yet


async def test_process_campaign_pending_calls_task_no_campaigns(db_session):
    result = await process_campaign_pending_calls_task()

    assert result["queued"] == 0
    assert result["campaigns_checked"] == 0


async def test_process_campaign_pending_calls_task_queues_calls(db_session, create_campaign, create_call):
    # Create a running campaign.
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)

    # Create queued calls for this campaign.
    await create_call(campaign_id=campaign.id, assistant_id=campaign.assistant_id, status=CallStatusEnum.QUEUED)
    await create_call(campaign_id=campaign.id, assistant_id=campaign.assistant_id, status=CallStatusEnum.QUEUED)

    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_call_task:
        mock_call_task.kiq = AsyncMock()

        result = await process_campaign_pending_calls_task()

    assert result["queued"] >= 1
    assert result["campaigns_checked"] >= 1


async def test_process_campaign_pending_calls_task_respects_calling_hours(db_session, create_campaign, create_call):
    # Create a running campaign with calling hours.
    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        calling_hours={"start": "09:00", "end": "10:00", "days": [1, 2, 3, 4, 5]},
    )

    # Create a queued call.
    await create_call(campaign_id=campaign.id, assistant_id=campaign.assistant_id, status=CallStatusEnum.QUEUED)

    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.is_within_calling_hours", return_value=False),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        result = await process_campaign_pending_calls_task()

    # Should not queue calls because outside calling hours.
    assert result["queued"] == 0
    mock_call_task.kiq.assert_not_called()


async def test_process_campaign_calls_task_no_available_phone(db_session, test_user, create_campaign):
    phone_number_service = PhoneNumberService(db_session)
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING, call_list=[{"phone": "+75551111111"}])
    await db_session.commit()

    # Mock phone service to return no available phones.
    with patch.object(
        phone_number_service,
        "get_available_phone_for_workspace",
        new_callable=AsyncMock,
    ) as mock_get_phone:
        mock_get_phone.return_value = (None, None)

        result = await process_campaign_calls_task(str(campaign.id))

    assert result["status"] == "error"
    assert "Нет доступных номеров" in result["message"]

    # Campaign should be paused.
    await db_session.refresh(campaign)
    assert campaign.status == CampaignStatusEnum.PAUSED


async def test_process_campaign_calls_task_skip_missing_phone_field(
    db_session,
    test_user,
    create_campaign,
    create_phone_number,
):
    await create_phone_number(phone_number="+74155554444")

    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        call_list=[
            {"phone": "+75551111111"},
            {"name": "Иван Петров"},  # missing phone field
            {"phone": "+75552222222"},
        ],
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.is_within_calling_hours", return_value=True),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        result = await process_campaign_calls_task(str(campaign.id))

    assert result["status"] == "success"
    assert result["calls_created"] == 2  # only 2 calls created, 1 skipped


async def test_process_campaign_calls_task_dedupes_in_list_duplicates(
    db_session,
    test_user,
    create_campaign,
    create_phone_number,
):
    # Backstop for campaigns stored before schema-level dedup: a duplicate row dials nobody twice.
    await create_phone_number(phone_number="+74155554446")

    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        call_list=[
            {"phone": "+75551111111"},
            {"phone": "+75551111111"},  # duplicate — skipped
            {"phone": "+75552222222"},
        ],
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.is_within_calling_hours", return_value=True),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        result = await process_campaign_calls_task(str(campaign.id))

    assert result["status"] == "success"
    assert result["calls_created"] == 2


async def test_process_campaign_calls_task_skip_blocked_destination(
    db_session,
    test_user,
    create_campaign,
    create_phone_number,
):
    # Run-time backstop: campaigns created before the API-level filter may hold bad numbers.
    await create_phone_number(phone_number="+74155554445")

    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        call_list=[
            {"phone": "+75551111111"},
            {"phone": "+12025550123"},  # foreign — skipped
            {"phone": "+78091234567"},  # premium — skipped
        ],
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.is_within_calling_hours", return_value=True),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        result = await process_campaign_calls_task(str(campaign.id))

    assert result["status"] == "success"
    assert result["calls_created"] == 1


async def test_process_campaign_calls_task_skip_duplicate_calls(
    db_session,
    test_user,
    create_campaign,
    create_call,
    create_phone_number,
):
    await create_phone_number(phone_number="+74155555555")

    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        call_list=[{"phone": "+75551111111"}, {"phone": "+75552222222"}],
    )
    await db_session.commit()

    # Create a call for the first contact (duplicate).
    await create_call(
        campaign_id=campaign.id,
        called_number="+75551111111",
        retry_count=0,
    )
    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_call_task:
        mock_call_task.kiq = AsyncMock()

        result = await process_campaign_calls_task(str(campaign.id))

    assert result["status"] == "success"
    assert result["calls_created"] == 1  # only 1 new call, 1 skipped (duplicate)


async def test_process_campaign_calls_task_outside_calling_hours_scheduled(
    db_session,
    test_user,
    create_campaign,
    create_phone_number,
):
    await create_phone_number(phone_number="+74155556666")

    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        call_list=[{"phone": "+75551111111"}],
        calling_hours={"start": "09:00", "end": "17:00", "days": [1, 2, 3, 4, 5]},
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.is_within_calling_hours", return_value=False),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        result = await process_campaign_calls_task(str(campaign.id))

    # Calls should be created but NOT queued.
    assert result["status"] == "success"
    assert result["calls_created"] == 1
    assert "queued" not in result or result.get("queued", 0) == 0
    mock_call_task.kiq.assert_not_called()


async def test_process_recurring_campaigns_task_no_campaigns(db_session):
    result = await process_recurring_campaigns_task()

    assert result["processed"] == 0
    assert result["reason"] == "no_recurring_campaigns"


async def test_process_recurring_campaigns_task_cron_not_matching(
    db_session,
    create_campaign,
    test_user,
    create_phone_number,
):
    await create_phone_number(phone_number="+74155559901")

    await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.RECURRING,
        cron_expression="0 3 * * *",  # 3 AM - unlikely to match during test
        call_list=[{"phone": "+75551111111"}],
    )
    await db_session.commit()

    with patch("src.taskiq.tasks.campaign.cron_matches_now", return_value=False):
        result = await process_recurring_campaigns_task()

    assert result["queued"] == 0
    assert result["campaigns_triggered"] == 0
    assert result["campaigns_checked"] == 1


async def test_process_recurring_campaigns_task_creates_calls_when_cron_matches(
    db_session,
    create_campaign,
    test_user,
    create_phone_number,
):
    await create_phone_number(phone_number="+74155559902")

    await create_campaign(
        attested=True,
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.RECURRING,
        cron_expression="* * * * *",
        call_list=[{"phone": "+75551111111"}, {"phone": "+75552222222"}],
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.cron_matches_now", return_value=True),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        result = await process_recurring_campaigns_task()

    # Should create and queue 2 calls (one per contact).
    assert result["queued"] == 2
    assert result["campaigns_triggered"] == 1


async def test_process_recurring_campaigns_task_dedupes_in_list_duplicates(
    db_session,
    create_campaign,
    test_user,
    create_phone_number,
):
    await create_phone_number(phone_number="+74155559907")

    await create_campaign(
        attested=True,
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.RECURRING,
        cron_expression="* * * * *",
        call_list=[{"phone": "+75551111111"}, {"phone": "+75551111111"}, {"phone": "+75552222222"}],
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.cron_matches_now", return_value=True),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        result = await process_recurring_campaigns_task()

    assert result["queued"] == 2


async def test_process_recurring_campaigns_task_creates_new_calls_each_trigger(
    db_session,
    create_campaign,
    test_user,
    create_phone_number,
):
    await create_phone_number(phone_number="+74155559903")

    campaign = await create_campaign(
        attested=True,
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.RECURRING,
        cron_expression="* * * * *",
        call_list=[{"phone": "+75551111111"}],
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.cron_matches_now", return_value=True),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        # First trigger.
        result1 = await process_recurring_campaigns_task()
        assert result1["queued"] == 1

        calls_result = await db_session.execute(
            select(Call).where(
                Call.campaign_id == campaign.id,
                Call.status == CallStatusEnum.QUEUED,
            )
        )
        for call in calls_result.scalars():
            call.status = CallStatusEnum.COMPLETED
            call.created_at = utcnow() - timedelta(minutes=2)
        await db_session.commit()

        # Second trigger should create a new call.
        result2 = await process_recurring_campaigns_task()
        assert result2["queued"] == 1


async def test_process_recurring_campaigns_task_respects_calling_hours(
    db_session, create_campaign, test_user, create_phone_number
):
    await create_phone_number(phone_number="+74155559904")

    await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.RECURRING,
        cron_expression="* * * * *",
        call_list=[{"phone": "+75551111111"}],
        calling_hours={"start": "09:00", "end": "10:00", "days": [1, 2, 3, 4, 5]},
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.cron_matches_now", return_value=True),
        patch("src.taskiq.tasks.campaign.is_within_calling_hours", return_value=False),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        result = await process_recurring_campaigns_task()

    # Cron matched but outside calling hours - should not create or queue calls.
    assert result["queued"] == 0
    mock_call_task.kiq.assert_not_called()


async def test_process_recurring_campaigns_task_no_phone_available(db_session, create_campaign, test_user):
    await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.RECURRING,
        cron_expression="* * * * *",
        call_list=[{"phone": "+75551111111"}],
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.cron_matches_now", return_value=True),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        result = await process_recurring_campaigns_task()

    # No phone available - should not queue any calls.
    assert result["queued"] == 0
    mock_call_task.kiq.assert_not_called()


async def test_process_campaign_pending_calls_task_queue_failure(db_session, create_campaign, create_call, caplog):
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)
    call = await create_call(campaign_id=campaign.id, assistant_id=campaign.assistant_id, status=CallStatusEnum.QUEUED)
    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_call_task:
        mock_call_task.kiq = AsyncMock(side_effect=Exception("Broker unavailable"))

        result = await process_campaign_pending_calls_task()

    assert result["queued"] == 0
    assert "left for the reaper" in caplog.text

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.PROCESSING

    await db_session.execute(update(Call).where(Call.id == call.id).values(updated_at=utcnow() - timedelta(minutes=31)))
    await db_session.commit()

    reaped = await reap_stuck_processing_calls_task()

    assert reaped["stuck_calls_reaped"] == 1
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.ERROR


async def test_process_recurring_campaigns_task_no_call_list(db_session, create_campaign, test_user):
    await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.RECURRING,
        cron_expression="* * * * *",
        call_list=None,
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.cron_matches_now", return_value=True),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        result = await process_recurring_campaigns_task()

    assert result["queued"] == 0
    assert result["campaigns_triggered"] == 0
    mock_call_task.kiq.assert_not_called()


async def test_process_recurring_campaigns_task_contact_missing_phone(
    db_session,
    create_campaign,
    test_user,
    create_phone_number,
):
    await create_phone_number(phone_number="+74155559905")

    await create_campaign(
        attested=True,
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.RECURRING,
        cron_expression="* * * * *",
        call_list=[{"name": "No Phone"}, {"name": "Also No Phone"}],
    )
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.cron_matches_now", return_value=True),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        result = await process_recurring_campaigns_task()

    # Campaign triggered, but no calls queued (contacts have no phone).
    assert result["campaigns_triggered"] == 1
    assert result["queued"] == 0


async def test_process_campaign_calls_task_scheduled_type(db_session, test_user, create_campaign, create_phone_number):
    await create_phone_number(phone_number="+74155557777")

    scheduled_at = utcnow() + timedelta(hours=2)
    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.SCHEDULED,
        scheduled_at=scheduled_at,
        call_list=[{"phone": "+75551111111"}, {"phone": "+75552222222"}],
    )
    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_call_task:
        mock_call_task.kiq = AsyncMock()

        result = await process_campaign_calls_task(str(campaign.id))

    # Scheduled campaigns should create calls but NOT queue them via process_call_task.
    assert result["status"] == "success"
    assert result["calls_created"] == 2
    # Should NOT have "queued" key (scheduled path doesn't call kiq).
    assert "queued" not in result
    mock_call_task.kiq.assert_not_called()

    # Verify calls were created with SCHEDULED status.
    calls_result = await db_session.execute(select(Call).where(Call.campaign_id == campaign.id))
    calls = list(calls_result.scalars().all())
    assert len(calls) == 2
    for call in calls:
        assert call.status == CallStatusEnum.SCHEDULED
        assert call.scheduled_at is not None
        assert abs((call.scheduled_at - scheduled_at).total_seconds()) < 2
