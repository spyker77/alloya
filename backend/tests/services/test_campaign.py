from datetime import time

from sqlalchemy import select

from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.enums.telephony import CallStatusEnum
from src.models.campaign import Campaign
from src.schemas.campaign import CallingHours, CampaignContact, CampaignCreate, CampaignUpdate
from src.services.campaign import CampaignService
from src.utils.time_utils import is_within_calling_hours


async def test_stop_campaign_cancels_undialed_calls(db_session, test_user, create_campaign, create_call):
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)
    queued = await create_call(campaign_id=campaign.id, status=CallStatusEnum.QUEUED)
    scheduled = await create_call(campaign_id=campaign.id, status=CallStatusEnum.SCHEDULED)
    completed = await create_call(campaign_id=campaign.id, status=CallStatusEnum.COMPLETED)

    await CampaignService(db_session).stop_campaign(campaign.id, test_user.workspace_id)

    for call in (queued, scheduled, completed):
        await db_session.refresh(call)
    assert queued.status == CallStatusEnum.CANCELLED
    assert scheduled.status == CallStatusEnum.CANCELLED
    assert completed.status == CallStatusEnum.COMPLETED  # terminal calls untouched


async def test_create_campaign_with_calling_hours_round_trips(db_session, test_user, create_assistant):
    assistant = await create_assistant()
    data = CampaignCreate(
        name="Hours",
        assistant_id=assistant.id,
        schedule_type=ScheduleTypeEnum.IMMEDIATE,
        call_list=[CampaignContact(phone="+79001234567")],
        calling_hours=CallingHours(start=time(0, 0), end=time(23, 59), days=[1, 2, 3, 4, 5, 6, 7]),
    )

    campaign = await CampaignService(db_session).create_campaign(data, test_user.workspace_id, test_user.user.id)

    reloaded = (await db_session.execute(select(Campaign).where(Campaign.id == campaign.id))).scalar_one()
    assert isinstance(reloaded.calling_hours["start"], str)  # JSON-safe string, not a time object
    assert is_within_calling_hours(reloaded.calling_hours, "UTC") is True  # 00:00–23:59 every day → always open


async def test_update_campaign_calling_hours_round_trips(db_session, test_user, create_campaign):
    campaign = await create_campaign()
    updated = await CampaignService(db_session).update_campaign(
        campaign.id,
        CampaignUpdate(calling_hours=CallingHours(start=time(8, 30), end=time(20, 0), days=[1, 2, 3])),
        test_user.workspace_id,
    )

    assert updated is not None
    reloaded = (await db_session.execute(select(Campaign).where(Campaign.id == campaign.id))).scalar_one()
    assert reloaded.calling_hours["start"] == "08:30:00"
    assert reloaded.calling_hours["days"] == [1, 2, 3]
