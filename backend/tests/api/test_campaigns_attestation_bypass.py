from datetime import timedelta
from unittest.mock import patch

from sqlalchemy import select

from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.models import Call
from src.taskiq.tasks.campaign import (
    process_campaign_calls_task,
    process_recurring_campaigns_task,
    process_scheduled_calls_task,
)
from src.utils.time_utils import utcnow


async def test_a_scheduled_campaign_dials_only_the_base_it_was_attested_for(
    test_client,
    auth_headers,
    create_campaign,
    db_session,
    test_phone_number,
):
    campaign = await create_campaign(
        schedule_type=ScheduleTypeEnum.SCHEDULED,
        scheduled_at=utcnow() + timedelta(hours=1),
        call_list=[{"phone": "+79990000001", "name": "Attested"}],
    )

    await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers,
    )
    await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)
    await process_campaign_calls_task(str(campaign.id))

    campaign.call_list = [{"phone": f"+7999100{i:04d}", "name": f"Swapped{i}"} for i in range(5)]
    campaign.scheduled_at = utcnow() - timedelta(minutes=1)
    await db_session.commit()

    await process_scheduled_calls_task()

    dialed = set(
        (await db_session.execute(select(Call.called_number).where(Call.campaign_id == campaign.id))).scalars()
    )

    assert dialed == {"+79990000001"}


async def test_swapping_the_base_for_a_same_size_one_reopens_the_gate(
    test_client,
    auth_headers,
    create_campaign,
    db_session,
):
    campaign = await create_campaign(call_list=[{"phone": f"+7999200{i:04d}", "name": f"C{i}"} for i in range(5)])

    await test_client.post(
        f"/campaigns/{campaign.id}/attest",
        params={"call_purpose": "informing"},
        headers=auth_headers,
    )

    campaign.call_list = [{"phone": f"+7999300{i:04d}", "name": f"D{i}"} for i in range(5)]
    await db_session.commit()

    response = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)

    assert response.status_code == 409


async def test_a_recurring_tick_refuses_a_base_the_attestation_no_longer_covers(
    test_client,
    auth_headers,
    create_campaign,
    db_session,
    test_phone_number,
):
    campaign = await create_campaign(
        attested=True,
        status=CampaignStatusEnum.RUNNING,
        schedule_type=ScheduleTypeEnum.RECURRING,
        cron_expression="* * * * *",
        call_list=[{"phone": "+79995000001", "name": "A"}],
    )

    campaign.call_list = [{"phone": "+79995900001", "name": "Swapped"}]
    await db_session.commit()

    with patch("src.taskiq.tasks.campaign.cron_matches_now", return_value=True):
        result = await process_recurring_campaigns_task()

    assert result["campaigns_triggered"] == 0
    dialed = set(
        (await db_session.execute(select(Call.called_number).where(Call.campaign_id == campaign.id))).scalars()
    )
    assert dialed == set()
