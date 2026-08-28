from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.enums.common import WorkspaceRoleEnum
from src.enums.telephony import CallStatusEnum
from src.schemas.campaign import MAX_CALL_LIST_CONTACTS
from src.utils.time_utils import utcnow


async def test_list_campaigns_empty(test_client, auth_headers):
    response = await test_client.get("/campaigns", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["items"] == []
    assert data["total"] == 0


async def test_list_campaigns(test_client, auth_headers, create_campaign):
    await create_campaign()
    await create_campaign()

    response = await test_client.get("/campaigns", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert len(data["items"]) == 2
    assert data["total"] == 2


async def test_list_campaigns_pagination(test_client, auth_headers, create_campaign):
    for _ in range(5):
        await create_campaign()

    response = await test_client.get("/campaigns?page=1&page_size=2", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert len(data["items"]) == 2
    assert data["total"] == 5
    assert data["page"] == 1
    assert data["page_size"] == 2


async def test_list_campaigns_filter_by_status(test_client, auth_headers, create_campaign):
    await create_campaign(status=CampaignStatusEnum.DRAFT)
    await create_campaign(status=CampaignStatusEnum.RUNNING)

    response = await test_client.get(
        f"/campaigns?status={CampaignStatusEnum.DRAFT.value}",
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data["items"]) == 1
    assert data["total"] == 1
    assert data["items"][0]["status"] == CampaignStatusEnum.DRAFT.value


async def test_list_campaigns_workspace_isolation(test_client, create_test_user, create_campaign, auth_headers_for):
    user1 = await create_test_user()
    user2 = await create_test_user()

    await create_campaign(owner=user1)
    await create_campaign(owner=user1)
    await create_campaign(owner=user2)

    headers1 = auth_headers_for(user1)
    headers2 = auth_headers_for(user2)

    response1 = await test_client.get("/campaigns", headers=headers1)
    response2 = await test_client.get("/campaigns", headers=headers2)

    assert response1.json()["total"] == 2
    assert response2.json()["total"] == 1


async def test_list_campaigns_unauthenticated(test_client):
    response = await test_client.get("/campaigns")

    assert response.status_code == 401


async def test_create_campaign(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.post(
        "/campaigns",
        json={
            "name": "New Campaign",
            "description": "Test description",
            "assistant_id": str(assistant.id),
            "schedule_type": ScheduleTypeEnum.IMMEDIATE.value,
            "call_list": [
                {"phone": "+791234567890", "name": "Иван Петров"},
                {"phone": "+791234567891", "name": "Анна Петрова"},
            ],
        },
        headers=auth_headers,
    )

    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "New Campaign"
    assert data["total_contacts"] == 2
    assert data["status"] == CampaignStatusEnum.DRAFT.value


async def test_create_campaign_dedupes_duplicate_phones(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.post(
        "/campaigns",
        json={
            "name": "Dedup Campaign",
            "assistant_id": str(assistant.id),
            "schedule_type": ScheduleTypeEnum.IMMEDIATE.value,
            "call_list": [
                {"phone": "+79991234567", "name": "Иван (первый)"},
                {"phone": "+79991234567", "name": "Иван (дубль)"},
                {"phone": "+79991234568", "name": "Анна"},
            ],
        },
        headers=auth_headers,
    )

    assert response.status_code == 201
    assert response.json()["total_contacts"] == 2  # first occurrence kept, duplicate dropped


async def test_create_campaign_rejects_oversized_call_list(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.post(
        "/campaigns",
        json={
            "name": "Oversized Campaign",
            "assistant_id": str(assistant.id),
            "schedule_type": ScheduleTypeEnum.IMMEDIATE.value,
            "call_list": [{"phone": f"+7999{i:07d}"} for i in range(MAX_CALL_LIST_CONTACTS + 1)],
        },
        headers=auth_headers,
    )

    assert response.status_code == 422


async def test_update_campaign_rejects_oversized_call_list(test_client, auth_headers, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.DRAFT)

    response = await test_client.patch(
        f"/campaigns/{campaign.id}",
        json={"call_list": [{"phone": f"+7999{i:07d}"} for i in range(MAX_CALL_LIST_CONTACTS + 1)]},
        headers=auth_headers,
    )

    assert response.status_code == 422


async def test_update_campaign_ignores_status(test_client, auth_headers, create_campaign, db_session):
    campaign = await create_campaign(status=CampaignStatusEnum.DRAFT)

    response = await test_client.patch(
        f"/campaigns/{campaign.id}",
        json={"name": "x", "status": "running"},
        headers=auth_headers,
    )

    assert response.status_code == 200
    await db_session.refresh(campaign)
    assert campaign.status == CampaignStatusEnum.DRAFT  # injected status was ignored


async def test_create_campaign_accepts_call_list_at_limit(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.post(
        "/campaigns",
        json={
            "name": "At-Limit Campaign",
            "assistant_id": str(assistant.id),
            "schedule_type": ScheduleTypeEnum.IMMEDIATE.value,
            "call_list": [{"phone": f"+7999{i:07d}"} for i in range(MAX_CALL_LIST_CONTACTS)],
        },
        headers=auth_headers,
    )

    assert response.status_code == 201
    assert response.json()["total_contacts"] == MAX_CALL_LIST_CONTACTS


async def test_create_campaign_blocks_foreign_destination(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.post(
        "/campaigns",
        json={
            "name": "Foreign Campaign",
            "assistant_id": str(assistant.id),
            "schedule_type": ScheduleTypeEnum.IMMEDIATE.value,
            "call_list": [
                {"phone": "+79991234567", "name": "Иван"},
                {"phone": "+12025550123", "name": "John"},
            ],
        },
        headers=auth_headers,
    )

    assert response.status_code == 400
    assert "+12025550123" in response.json()["error"]["message"]


async def test_create_campaign_invalid_assistant(test_client, auth_headers):
    response = await test_client.post(
        "/campaigns",
        json={
            "name": "New Campaign",
            "assistant_id": str(uuid4()),
            "schedule_type": ScheduleTypeEnum.IMMEDIATE.value,
        },
        headers=auth_headers,
    )

    assert response.status_code == 404
    assert "ассистент" in response.json()["error"]["message"].lower()


async def test_create_campaign_unauthenticated(test_client):
    response = await test_client.post(
        "/campaigns",
        json={"name": "Test", "assistant_id": str(uuid4())},
    )

    assert response.status_code == 401


async def test_get_campaign(test_client, auth_headers, test_campaign):
    response = await test_client.get(f"/campaigns/{test_campaign.id}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(test_campaign.id)
    assert data["name"] == test_campaign.name


async def test_get_campaign_wrong_workspace(test_client, auth_headers, create_test_user, create_campaign):
    other_user = await create_test_user()
    campaign = await create_campaign(owner=other_user)

    response = await test_client.get(f"/campaigns/{campaign.id}", headers=auth_headers)

    assert response.status_code == 404


async def test_update_campaign(test_client, auth_headers, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.DRAFT)

    response = await test_client.patch(
        f"/campaigns/{campaign.id}",
        json={"name": "Updated Name", "description": "Updated description"},
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Updated Name"
    assert data["description"] == "Updated description"


async def test_update_campaign_blocks_foreign_destination(test_client, auth_headers, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.DRAFT)

    response = await test_client.patch(
        f"/campaigns/{campaign.id}",
        json={"call_list": [{"phone": "+12025550123", "name": "John"}]},
        headers=auth_headers,
    )

    assert response.status_code == 400
    assert "+12025550123" in response.json()["error"]["message"]


async def test_update_campaign_partial(test_client, auth_headers, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.DRAFT, description="Original")

    response = await test_client.patch(
        f"/campaigns/{campaign.id}",
        json={"name": "New Name"},
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "New Name"
    assert data["description"] == "Original"


async def test_update_campaign_running_forbidden(test_client, auth_headers, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)

    response = await test_client.patch(
        f"/campaigns/{campaign.id}",
        json={"name": "Updated Name"},
        headers=auth_headers,
    )

    assert response.status_code == 400
    assert "нельзя изменить" in response.json()["error"]["message"].lower()


async def test_delete_campaign(test_client, create_test_user, create_campaign, auth_headers_for):
    admin_user = await create_test_user(workspace_role=WorkspaceRoleEnum.ADMIN)
    campaign = await create_campaign(owner=admin_user, status=CampaignStatusEnum.DRAFT)
    campaign_id = campaign.id

    headers = auth_headers_for(admin_user)
    response = await test_client.delete(f"/campaigns/{campaign_id}", headers=headers)

    assert response.status_code == 204

    verify_response = await test_client.get(f"/campaigns/{campaign_id}", headers=headers)
    assert verify_response.status_code == 404


async def test_delete_campaign_requires_admin(
    test_client,
    create_test_user,
    create_campaign,
    db_session,
    auth_headers_for,
):
    member_user = await create_test_user(workspace_role=WorkspaceRoleEnum.MEMBER)

    campaign = await create_campaign(owner=member_user)

    headers = auth_headers_for(member_user)
    response = await test_client.delete(f"/campaigns/{campaign.id}", headers=headers)

    assert response.status_code == 403


async def test_delete_campaign_running_forbidden(test_client, create_test_user, create_campaign, auth_headers_for):
    admin_user = await create_test_user(workspace_role=WorkspaceRoleEnum.ADMIN)
    campaign = await create_campaign(owner=admin_user, status=CampaignStatusEnum.RUNNING)

    headers = auth_headers_for(admin_user)
    response = await test_client.delete(f"/campaigns/{campaign.id}", headers=headers)

    assert response.status_code == 400
    assert "нельзя удалить" in response.json()["error"]["message"].lower()


async def test_start_campaign(test_client, auth_headers, create_campaign, attest_campaign):
    with patch("src.api.campaigns.process_campaign_calls_task") as mock_task:
        mock_task.kiq = AsyncMock()
        campaign = await create_campaign(status=CampaignStatusEnum.DRAFT)

        await attest_campaign(campaign.id)

        response = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == CampaignStatusEnum.RUNNING.value
        mock_task.kiq.assert_called_once_with(str(campaign.id))


async def test_start_campaign_no_contacts(test_client, auth_headers, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.DRAFT, call_list=[])

    response = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)

    assert response.status_code == 400
    assert "нет контактов" in response.json()["error"]["message"].lower()


async def test_start_campaign_already_running(test_client, auth_headers, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)

    response = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)

    assert response.status_code == 400


async def test_start_scheduled_campaign(test_client, auth_headers, create_campaign, attest_campaign):
    future = utcnow() + timedelta(hours=1)
    with patch("src.api.campaigns.process_campaign_calls_task") as mock_task:
        mock_task.kiq = AsyncMock()
        campaign = await create_campaign(
            status=CampaignStatusEnum.DRAFT,
            schedule_type=ScheduleTypeEnum.SCHEDULED,
            scheduled_at=future,
        )

        await attest_campaign(campaign.id)

        response = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == CampaignStatusEnum.SCHEDULED.value
        mock_task.kiq.assert_called_once_with(str(campaign.id))


async def test_start_scheduled_campaign_past_time(test_client, auth_headers, create_campaign, attest_campaign):
    past = utcnow() - timedelta(hours=1)
    with patch("src.api.campaigns.process_campaign_calls_task") as mock_task:
        mock_task.kiq = AsyncMock()
        campaign = await create_campaign(
            status=CampaignStatusEnum.DRAFT,
            schedule_type=ScheduleTypeEnum.SCHEDULED,
            scheduled_at=past,
        )

        await attest_campaign(campaign.id)

        response = await test_client.post(f"/campaigns/{campaign.id}/start", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == CampaignStatusEnum.RUNNING.value


@pytest.mark.parametrize("initial_status", [CampaignStatusEnum.RUNNING, CampaignStatusEnum.SCHEDULED])
async def test_pause_campaign(test_client, auth_headers, create_campaign, initial_status):
    campaign = await create_campaign(status=initial_status)

    response = await test_client.post(f"/campaigns/{campaign.id}/pause", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == CampaignStatusEnum.PAUSED.value


async def test_pause_campaign_not_running(test_client, auth_headers, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.DRAFT)

    response = await test_client.post(f"/campaigns/{campaign.id}/pause", headers=auth_headers)

    assert response.status_code == 400
    assert "можно приостанавливать только запущенные" in response.json()["error"]["message"].lower()


@pytest.mark.parametrize("initial_status", [CampaignStatusEnum.RUNNING, CampaignStatusEnum.SCHEDULED])
async def test_stop_campaign(test_client, auth_headers, create_campaign, initial_status):
    campaign = await create_campaign(status=initial_status)

    response = await test_client.post(f"/campaigns/{campaign.id}/stop", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == CampaignStatusEnum.STOPPED.value


async def test_stop_campaign_already_stopped(test_client, auth_headers, create_campaign):
    campaign = await create_campaign(status=CampaignStatusEnum.STOPPED)

    response = await test_client.post(f"/campaigns/{campaign.id}/stop", headers=auth_headers)

    assert response.status_code == 400


@pytest.mark.parametrize("initial_status", [CampaignStatusEnum.COMPLETED, CampaignStatusEnum.STOPPED])
async def test_rerun_campaign(test_client, auth_headers, create_campaign, attest_campaign, initial_status):
    campaign = await create_campaign(status=initial_status)

    await attest_campaign(campaign.id)

    response = await test_client.post(f"/campaigns/{campaign.id}/rerun", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == CampaignStatusEnum.DRAFT.value


@pytest.mark.parametrize("initial_status", [CampaignStatusEnum.DRAFT, CampaignStatusEnum.RUNNING])
async def test_rerun_campaign_forbidden(test_client, auth_headers, create_campaign, initial_status):
    campaign = await create_campaign(status=initial_status)

    response = await test_client.post(f"/campaigns/{campaign.id}/rerun", headers=auth_headers)

    assert response.status_code == 400


async def test_get_campaign_stats(test_client, auth_headers, test_campaign, create_call, db_session):
    await create_call(campaign_id=test_campaign.id, status=CallStatusEnum.COMPLETED, duration=60, billed_cost=1_000)
    await create_call(campaign_id=test_campaign.id, status=CallStatusEnum.COMPLETED, duration=40, billed_cost=2_000)
    await create_call(campaign_id=test_campaign.id, status=CallStatusEnum.ERROR, duration=0, billed_cost=0)
    await db_session.commit()

    response = await test_client.get(f"/campaigns/{test_campaign.id}/stats", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["completed_calls"] == 2
    assert data["failed_calls"] == 1
    assert data["average_duration"] == 33.33  # averaged over ALL calls, including the 0-duration failure
    assert data["total_cost"] == 3_000


async def test_clone_campaign(test_client, auth_headers, create_campaign):
    source = await create_campaign(
        name="Original Campaign",
        description="Test description",
        call_list=[{"phone": "+791234567890", "name": "Hans"}, {"phone": "+791234567891", "name": "Анна"}],
    )

    response = await test_client.post(f"/campaigns/{source.id}/clone", headers=auth_headers)

    assert response.status_code == 201
    data = response.json()
    assert data["id"] != str(source.id)
    assert data["name"] == "Original Campaign (clone)"
    assert data["description"] == "Test description"
    assert data["status"] == CampaignStatusEnum.DRAFT.value
    assert data["total_contacts"] == 2
    assert data["started_at"] is None
    assert data["completed_at"] is None


async def test_clone_campaign_name_collision(test_client, auth_headers, create_campaign):
    await create_campaign(name="Campaign")
    await create_campaign(name="Campaign (clone)")

    source = await create_campaign(name="Campaign")

    response = await test_client.post(f"/campaigns/{source.id}/clone", headers=auth_headers)

    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "Campaign (clone 2)"


async def test_clone_campaign_resets_status(test_client, auth_headers, create_campaign):
    source = await create_campaign(status=CampaignStatusEnum.COMPLETED)

    response = await test_client.post(f"/campaigns/{source.id}/clone", headers=auth_headers)

    assert response.status_code == 201
    data = response.json()
    assert data["status"] == CampaignStatusEnum.DRAFT.value


async def test_clone_campaign_workspace_isolation(test_client, create_campaign, create_test_user, auth_headers_for):
    user1 = await create_test_user()
    user2 = await create_test_user()
    source = await create_campaign(owner=user1)

    headers1 = auth_headers_for(user1)
    headers2 = auth_headers_for(user2)

    # Owner can clone their own.
    response = await test_client.post(f"/campaigns/{source.id}/clone", headers=headers1)
    assert response.status_code == 201

    # Other workspace can't clone.
    response = await test_client.post(f"/campaigns/{source.id}/clone", headers=headers2)
    assert response.status_code == 404


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/campaigns/{id}"),
        ("PATCH", "/campaigns/{id}"),
        ("DELETE", "/campaigns/{id}"),
        ("POST", "/campaigns/{id}/start"),
        ("POST", "/campaigns/{id}/pause"),
        ("POST", "/campaigns/{id}/stop"),
        ("POST", "/campaigns/{id}/rerun"),
        ("POST", "/campaigns/{id}/clone"),
        ("GET", "/campaigns/{id}/stats"),
    ],
)
async def test_campaign_not_found(test_client, auth_headers, create_test_user, auth_headers_for, method, path):
    if method == "DELETE":
        admin = await create_test_user(workspace_role=WorkspaceRoleEnum.ADMIN)
        headers = auth_headers_for(admin)
    else:
        headers = auth_headers

    url = path.format(id=uuid4())
    kwargs = {"headers": headers}
    if method == "PATCH":
        kwargs["json"] = {"name": "Updated"}

    response = await getattr(test_client, method.lower())(url, **kwargs)

    assert response.status_code == 404


async def test_list_campaign_calls(test_client, auth_headers, create_campaign, create_call):
    campaign = await create_campaign()
    await create_call(campaign_id=campaign.id)
    await create_call(campaign_id=campaign.id)

    response = await test_client.get(f"/campaigns/{campaign.id}/calls", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2
    assert len(data["items"]) == 2


async def test_list_campaign_calls_empty(test_client, auth_headers, create_campaign):
    campaign = await create_campaign()

    response = await test_client.get(f"/campaigns/{campaign.id}/calls", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 0
    assert len(data["items"]) == 0


async def test_list_campaign_calls_excludes_other_campaigns(test_client, auth_headers, create_campaign, create_call):
    campaign1 = await create_campaign(name="Campaign 1")
    campaign2 = await create_campaign(name="Campaign 2")
    await create_call(campaign_id=campaign1.id)
    await create_call(campaign_id=campaign2.id)

    response = await test_client.get(f"/campaigns/{campaign1.id}/calls", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 1


async def test_list_campaign_calls_workspace_isolation(
    test_client,
    create_campaign,
    create_call,
    create_test_user,
    auth_headers_for,
):
    user1 = await create_test_user()
    user2 = await create_test_user()
    campaign = await create_campaign(owner=user1)
    await create_call(owner=user1, campaign_id=campaign.id)

    headers2 = auth_headers_for(user2)

    response = await test_client.get(f"/campaigns/{campaign.id}/calls", headers=headers2)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 0
