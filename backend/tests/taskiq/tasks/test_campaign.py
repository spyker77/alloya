import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

import pytest
from sqlalchemy import event, func, select, text, update

from src.enums.campaign import CallPurposeEnum, CampaignStatusEnum, ScheduleTypeEnum
from src.enums.telephony import CallStatusEnum, PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.db import db_context
from src.models.call import Call
from src.models.campaign import Campaign
from src.models.phone_number import PhoneNumber
from src.services.call_state import cancel_pending_call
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
        attested=True,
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
        attested=True,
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
        attested=True,
        status=CampaignStatusEnum.RUNNING,
        call_list=[{"phone": "+75551111111"}],
        calling_hours={"start": "09:00", "end": "10:00", "days": [1, 2, 3, 4, 5]},
    )
    await db_session.commit()

    result = await process_campaign_calls_task(str(campaign.id))

    assert result["status"] == "success"
    assert result["calls_created"] == 1


async def test_pacer_leaves_the_next_wave_queued_and_cancellable(committed_billing_assistant, committed_billing_world):
    async with db_context() as db:
        campaign = Campaign(
            workspace_id=committed_billing_world.workspace_id,
            assistant_id=committed_billing_assistant.id,
            name="Обзвон",
            status=CampaignStatusEnum.RUNNING,
        )
        db.add(campaign)
        await db.flush()
        calls = [
            Call(
                campaign_id=campaign.id,
                workspace_id=campaign.workspace_id,
                called_number="+70001234567",
                outgoing_number="+70007654321",
                status=CallStatusEnum.QUEUED,
            )
            for _ in range(7)
        ]
        db.add_all(calls)
        await db.flush()
        callback = Call(
            workspace_id=campaign.workspace_id,
            called_number="+70001234567",
            outgoing_number="+70007654321",
            parent_call_id=calls[0].id,
            schedule_type=ScheduleTypeEnum.SCHEDULED,
            scheduled_at=utcnow() - timedelta(minutes=1),
            status=CallStatusEnum.QUEUED,
        )
        db.add(callback)
        await db.commit()

    publications = []
    waves = []

    async def observe_wave(seconds):
        assert seconds == 1
        waves.append(len(publications))
        if len(waves) == 1:
            assert (await process_campaign_pending_calls_task())["queued"] == 0
            async with db_context() as db:
                assert await cancel_pending_call(db, calls[-1].id)
                promoted = set(
                    await db.scalars(
                        select(Call.id).where(
                            Call.campaign_id == campaign.id,
                            Call.status == CallStatusEnum.PROCESSING,
                        )
                    )
                )
                assert promoted == {call.id for call in calls[:2]}

    with (
        patch("src.services.dial.process_call_task.kiq", side_effect=publications.append),
        patch("src.taskiq.tasks.campaign.sleep", side_effect=observe_wave),
    ):
        result = await process_campaign_pending_calls_task()

    assert waves == [3, 6]
    assert result == {"queued": 7, "campaigns_checked": 1}
    assert publications == [str(callback.id), *(str(c.id) for c in calls[:6])]


async def test_pacer_does_not_promote_a_wave_after_a_stalled_scan(db_session, create_campaign, create_call):
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)
    call = await create_call(status=CallStatusEnum.QUEUED, campaign_id=campaign.id)
    await db_session.commit()
    clock = Mock()
    clock.time.return_value = 0
    original = db_session.execute

    async def slow_select(*args, **kwargs):
        result = await original(*args, **kwargs)
        clock.time.return_value = 11
        return result

    with (
        patch("src.taskiq.tasks.campaign.get_running_loop", return_value=clock),
        patch.object(db_session, "execute", side_effect=slow_select),
        patch("src.services.dial.process_call_task.kiq", new_callable=AsyncMock) as publish,
    ):
        result = await process_campaign_pending_calls_task()
    assert result["queued"] == 0
    publish.assert_not_awaited()
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.QUEUED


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
    assert call.status == CallStatusEnum.QUEUED


async def test_check_campaign_completion_task_ignores_non_running_campaigns(db_session, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.DRAFT)
    await db_session.commit()

    await check_campaign_completion_task()

    await db_session.refresh(campaign)
    assert campaign.status == CampaignStatusEnum.DRAFT


async def test_check_campaign_completion_task_completes_finished_campaign(db_session, create_campaign, create_call):
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)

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

    await db_session.refresh(campaign)
    assert campaign.status == CampaignStatusEnum.COMPLETED


async def test_check_campaign_completion_task_does_not_complete_with_pending(db_session, create_campaign, create_call):
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)

    await create_call(campaign_id=campaign.id, assistant_id=campaign.assistant_id, status=CallStatusEnum.COMPLETED)
    await create_call(campaign_id=campaign.id, assistant_id=campaign.assistant_id, status=CallStatusEnum.QUEUED)

    await db_session.commit()

    result = await check_campaign_completion_task()

    assert result["checked"] >= 1
    assert result["completed"] == 0

    await db_session.refresh(campaign)
    assert campaign.status == CampaignStatusEnum.RUNNING


async def test_check_campaign_completion_task_skips_recurring_campaigns(db_session, create_campaign, create_call):
    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.RECURRING,
        cron_expression="* * * * *",
    )

    for _ in range(3):
        await create_call(
            campaign_id=campaign.id,
            assistant_id=campaign.assistant_id,
            status=CallStatusEnum.COMPLETED,
        )

    await db_session.commit()

    _ = await check_campaign_completion_task()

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
    assert call.status == CallStatusEnum.SCHEDULED


async def test_process_campaign_pending_calls_task_no_campaigns(db_session):
    result = await process_campaign_pending_calls_task()

    assert result["queued"] == 0
    assert result["campaigns_checked"] == 0


async def test_process_campaign_pending_calls_task_queues_calls(db_session, create_campaign, create_call):
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)

    await create_call(campaign_id=campaign.id, assistant_id=campaign.assistant_id, status=CallStatusEnum.QUEUED)
    await create_call(campaign_id=campaign.id, assistant_id=campaign.assistant_id, status=CallStatusEnum.QUEUED)

    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_call_task:
        mock_call_task.kiq = AsyncMock()

        result = await process_campaign_pending_calls_task()

    assert result["queued"] >= 1
    assert result["campaigns_checked"] >= 1


@pytest.mark.parametrize("schedule_type", [ScheduleTypeEnum.IMMEDIATE, ScheduleTypeEnum.SCHEDULED])
async def test_process_campaign_pending_calls_task_respects_calling_hours(
    db_session,
    create_campaign,
    create_call,
    schedule_type,
):
    campaign = await create_campaign(
        status=CampaignStatusEnum.RUNNING,
        calling_hours={"start": "09:00", "end": "10:00", "days": [1, 2, 3, 4, 5]},
    )

    await create_call(campaign_id=campaign.id, schedule_type=schedule_type, status=CallStatusEnum.QUEUED)

    await db_session.commit()

    with (
        patch("src.taskiq.tasks.campaign.is_within_calling_hours", return_value=False),
        patch("src.services.dial.process_call_task") as mock_call_task,
    ):
        mock_call_task.kiq = AsyncMock()

        result = await process_campaign_pending_calls_task()

    assert result["queued"] == 0
    mock_call_task.kiq.assert_not_called()


async def test_process_campaign_calls_task_no_available_phone(db_session, test_user, create_campaign):
    phone_number_service = PhoneNumberService(db_session)
    campaign = await create_campaign(
        attested=True,
        status=CampaignStatusEnum.RUNNING,
        call_list=[{"phone": "+75551111111"}],
    )
    await db_session.commit()

    with patch.object(
        phone_number_service,
        "get_available_phone_for_workspace",
        new_callable=AsyncMock,
    ) as mock_get_phone:
        mock_get_phone.return_value = (None, None)

        result = await process_campaign_calls_task(str(campaign.id))

    assert result["status"] == "error"
    assert "Нет доступных номеров" in result["message"]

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
        attested=True,
        status=CampaignStatusEnum.RUNNING,
        call_list=[
            {"phone": "+75551111111"},
            {"name": "Иван Петров"},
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


async def test_process_campaign_calls_task_dedupes_in_list_duplicates(
    db_session,
    test_user,
    create_campaign,
    create_phone_number,
):
    await create_phone_number(phone_number="+74155554446")

    campaign = await create_campaign(
        attested=True,
        status=CampaignStatusEnum.RUNNING,
        call_list=[
            {"phone": "+75551111111"},
            {"phone": "+75551111111"},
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
    await create_phone_number(phone_number="+74155554445")

    campaign = await create_campaign(
        attested=True,
        status=CampaignStatusEnum.RUNNING,
        call_list=[
            {"phone": "+75551111111"},
            {"phone": "+12025550123"},
            {"phone": "+78091234567"},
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
        attested=True,
        status=CampaignStatusEnum.RUNNING,
        call_list=[{"phone": "+75551111111"}, {"phone": "+75552222222"}],
    )
    await db_session.commit()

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
    assert result["calls_created"] == 1


async def test_process_campaign_calls_task_outside_calling_hours_scheduled(
    db_session,
    test_user,
    create_campaign,
    create_phone_number,
):
    await create_phone_number(phone_number="+74155556666")

    campaign = await create_campaign(
        attested=True,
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
        cron_expression="0 3 * * *",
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

    assert result["campaigns_triggered"] == 1
    assert result["queued"] == 0


async def test_process_campaign_calls_task_scheduled_type(db_session, test_user, create_campaign, create_phone_number):
    await create_phone_number(phone_number="+74155557777")

    scheduled_at = utcnow() + timedelta(hours=2)
    campaign = await create_campaign(
        attested=True,
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.SCHEDULED,
        scheduled_at=scheduled_at,
        call_list=[{"phone": "+75551111111"}, {"phone": "+75552222222"}],
    )
    await db_session.commit()

    with patch("src.services.dial.process_call_task") as mock_call_task:
        mock_call_task.kiq = AsyncMock()

        result = await process_campaign_calls_task(str(campaign.id))

    assert result["status"] == "success"
    assert result["calls_created"] == 2
    assert "queued" not in result
    mock_call_task.kiq.assert_not_called()

    calls_result = await db_session.execute(select(Call).where(Call.campaign_id == campaign.id))
    calls = list(calls_result.scalars().all())
    assert len(calls) == 2
    for call in calls:
        assert call.status == CallStatusEnum.SCHEDULED
        assert call.scheduled_at is not None
        assert abs((call.scheduled_at - scheduled_at).total_seconds()) < 2


async def test_delayed_population_rechecks_attested_contacts(db_session, create_campaign, create_phone_number):
    await create_phone_number()
    campaign = await create_campaign(
        attested=True,
        status=CampaignStatusEnum.SCHEDULED,
        call_list=[{"phone": "+74951000001"}],
    )
    campaign.call_list = [{"phone": "+74951000002"}]
    await db_session.commit()
    result = await process_campaign_calls_task(str(campaign.id))
    assert result["status"] == "skipped"
    assert not await db_session.scalar(select(Call.id).where(Call.campaign_id == campaign.id))


@pytest.mark.parametrize("recurring", [False, True])
async def test_population_redelivery_creates_each_contact_once(
    committed_billing_database,
    committed_billing_world,
    committed_billing_assistant,
    recurring,
):
    numbers = [f"+7495100{i:04}" for i in range(100)]
    async with db_context() as db:
        campaign = Campaign(
            workspace_id=committed_billing_world.workspace_id,
            assistant_id=committed_billing_assistant.id,
            name="Обзвон",
            call_list=[{"phone": number} for number in numbers],
            status=CampaignStatusEnum.RUNNING,
            schedule_type=ScheduleTypeEnum.RECURRING if recurring else ScheduleTypeEnum.IMMEDIATE,
            cron_expression="* * * * *",
        )
        db.add(campaign)
        db.add(
            PhoneNumber(
                phone_number="+74951230001",
                workspace_id=campaign.workspace_id,
                source=PhoneNumberSourceEnum.PROVIDER_RENTED,
                status=PhoneNumberStatusEnum.ACTIVE,
            )
        )
        await db.flush()
        await CampaignService(db).record_attestation(
            campaign,
            committed_billing_world.user_id,
            CallPurposeEnum.SERVICE,
            None,
        )

    reads = []

    def observe(conn, cursor, statement, parameters, context, executemany):
        if "FROM do_not_call_numbers" in statement:
            reads.append(statement)

    engine = committed_billing_database.sync_engine
    event.listen(engine, "before_cursor_execute", observe)
    try:
        async with db_context() as holder, db_context() as observer:
            await holder.execute(select(Campaign.id).where(Campaign.id == campaign.id).with_for_update())
            pid = await holder.scalar(select(func.pg_backend_pid()))
            async with asyncio.TaskGroup() as jobs:
                for _ in range(2):
                    jobs.create_task(
                        process_recurring_campaigns_task()
                        if recurring
                        else process_campaign_calls_task(str(campaign.id))
                    )
                try:
                    async with asyncio.timeout(5):
                        while (
                            await observer.scalar(
                                text(
                                    "WITH RECURSIVE waiters(pid) AS ("
                                    "SELECT CAST(:holder AS integer) UNION "
                                    "SELECT lock.pid FROM waiters, pg_locks AS lock "
                                    "WHERE waiters.pid = ANY(pg_blocking_pids(lock.pid))) "
                                    "SELECT count(*) - 1 FROM waiters"
                                ),
                                {"holder": pid},
                            )
                            < 2
                        ):
                            await asyncio.sleep(0.01)
                finally:
                    await holder.commit()
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    async with db_context() as db:
        persisted = list(await db.scalars(select(Call.called_number).where(Call.campaign_id == campaign.id)))
    assert sorted(persisted) == numbers
    assert len(reads) <= 2
