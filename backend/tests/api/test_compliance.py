from unittest.mock import AsyncMock, patch

import pytest

from src.enums.common import WorkspaceRoleEnum
from src.enums.telephony import CallDirectionEnum
from src.security.jwt import create_access_token


@pytest.mark.parametrize(
    "method,path,kwargs",
    [
        ("post", "/compliance/erase", {"json": {"phone_number": "+1234567890"}}),
        ("get", "/compliance/export", {"params": {"phone_number": "+1234567890"}}),
    ],
)
async def test_unauthenticated(test_client, method, path, kwargs):
    response = await getattr(test_client, method)(path, **kwargs)

    assert response.status_code == 401


@pytest.mark.parametrize(
    "role,method,path,kwargs",
    [
        (WorkspaceRoleEnum.MEMBER, "post", "/compliance/erase", {"json": {"phone_number": "+1234567890"}}),
        (WorkspaceRoleEnum.MEMBER, "get", "/compliance/export", {"params": {"phone_number": "+1234567890"}}),
        (WorkspaceRoleEnum.VIEWER, "post", "/compliance/erase", {"json": {"phone_number": "+1234567890"}}),
    ],
)
async def test_forbidden_roles(test_client, create_auth_headers, role, method, path, kwargs):
    headers = await create_auth_headers(workspace_role=role)

    response = await getattr(test_client, method)(path, headers=headers, **kwargs)

    assert response.status_code == 403


@pytest.mark.parametrize(
    "method,path,kwargs",
    [
        ("post", "/compliance/erase", {"json": {"phone_number": "+9999999999"}}),
        ("get", "/compliance/export", {"params": {"phone_number": "+9999999999"}}),
    ],
)
async def test_admin_allowed(test_client, create_auth_headers, method, path, kwargs):
    admin_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.ADMIN)

    response = await getattr(test_client, method)(path, headers=admin_headers, **kwargs)

    assert response.status_code == 200


@pytest.mark.parametrize(
    "method,path,kwargs",
    [
        ("post", "/compliance/erase", {"json": {}}),
        ("post", "/compliance/erase", {"json": {"phone_number": "ab"}}),
        ("post", "/compliance/erase", {"json": {"phone_number": "+" + "1" * 20}}),
        ("get", "/compliance/export", {"params": {}}),
        ("get", "/compliance/export", {"params": {"phone_number": "ab"}}),
    ],
)
async def test_validation_errors(test_client, auth_headers, method, path, kwargs):
    response = await getattr(test_client, method)(path, headers=auth_headers, **kwargs)

    assert response.status_code == 422


async def test_export_no_matching_calls(test_client, auth_headers):
    response = await test_client.get("/compliance/export", params={"phone_number": "+9999999999"}, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["phone_number"] == "+9999999999"
    assert data["total_calls"] == 0
    assert data["calls"] == []


@pytest.mark.parametrize(
    "direction,called,outgoing,expected_direction",
    [
        (CallDirectionEnum.OUTGOING, "+7917012345", "+79301234567", "outgoing"),
        (CallDirectionEnum.INCOMING, "+79301234567", "+7917012345", "incoming"),
    ],
)
async def test_export_matches_phone_by_direction(
    test_client,
    auth_headers,
    create_call,
    db_session,
    direction,
    called,
    outgoing,
    expected_direction,
):
    await create_call(direction=direction, called_number=called, outgoing_number=outgoing)
    await db_session.commit()

    response = await test_client.get("/compliance/export", params={"phone_number": "+7917012345"}, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total_calls"] == 1
    assert data["calls"][0]["direction"] == expected_direction


async def test_export_excludes_non_matching_calls(test_client, auth_headers, create_call, db_session):
    await create_call(
        direction=CallDirectionEnum.OUTGOING,
        called_number="+7917012345",
        outgoing_number="+79301234567",
    )
    await create_call(
        direction=CallDirectionEnum.OUTGOING,
        called_number="+1555999999",
        outgoing_number="+79301234567",
    )
    await db_session.commit()

    response = await test_client.get("/compliance/export", params={"phone_number": "+7917012345"}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["total_calls"] == 1


async def test_export_cross_workspace_isolation(test_client, create_call, create_test_user, db_session):
    other_user = await create_test_user()

    await create_call(
        owner=other_user,
        direction=CallDirectionEnum.OUTGOING,
        called_number="+7917012345",
        outgoing_number="+79301234567",
    )
    await db_session.commit()

    # The owner of the call can see it.
    response = await test_client.get(
        "/compliance/export",
        params={"phone_number": "+7917012345"},
        headers={"Authorization": f"Bearer {create_access_token(other_user.id)}"},
    )
    assert response.status_code == 200
    assert response.json()["total_calls"] == 1

    # A user in a different workspace cannot.
    third_user = await create_test_user()
    response2 = await test_client.get(
        "/compliance/export",
        params={"phone_number": "+7917012345"},
        headers={"Authorization": f"Bearer {create_access_token(third_user.id)}"},
    )
    assert response2.status_code == 200
    assert response2.json()["total_calls"] == 0


async def test_erase_no_matching_calls(test_client, auth_headers):
    response = await test_client.post("/compliance/erase", json={"phone_number": "+9999999999"}, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["phone_number"] == "+9999999999"
    assert data["calls_deleted"] == 0
    assert data["recordings_deleted"] == 0
    assert data["campaigns_scrubbed"] == 0


@patch("src.services.compliance.delete_file", new_callable=AsyncMock)
async def test_erase_deletes_calls_and_recordings(mock_delete_file, test_client, auth_headers, create_call, db_session):
    call = await create_call(
        with_recording=True,
        direction=CallDirectionEnum.OUTGOING,
        called_number="+7917012345",
        outgoing_number="+79301234567",
    )
    await db_session.commit()

    response = await test_client.post("/compliance/erase", json={"phone_number": "+7917012345"}, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["calls_deleted"] == 1
    assert data["recordings_deleted"] == 1
    mock_delete_file.assert_awaited_once_with(call.recording_key)


@pytest.mark.parametrize(
    "has_matching_calls,expected_calls_deleted",
    [
        (True, 0),  # campaign has the phone but no calls match — still scrubs
        (False, 0),  # no calls at all — still scrubs campaigns
    ],
    ids=["with_unrelated_calls", "without_any_calls"],
)
@patch("src.services.compliance.delete_file", new_callable=AsyncMock)
async def test_erase_scrubs_campaigns(
    mock_delete_file,
    test_client,
    auth_headers,
    create_call,
    create_campaign,
    db_session,
    has_matching_calls,
    expected_calls_deleted,
):
    if has_matching_calls:
        # Create a call that does NOT match the target phone.
        await create_call(
            direction=CallDirectionEnum.OUTGOING,
            called_number="+1555999999",
            outgoing_number="+79301234567",
        )
    await create_campaign(
        call_list=[
            {"phone": "+7917012345", "name": "Target Contact"},
            {"phone": "+7917099999", "name": "Other Contact"},
        ],
    )
    await db_session.commit()

    response = await test_client.post("/compliance/erase", json={"phone_number": "+7917012345"}, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["calls_deleted"] == expected_calls_deleted
    assert data["campaigns_scrubbed"] == 1


@patch("src.services.compliance.delete_file", new_callable=AsyncMock)
async def test_erase_handles_recording_deletion_failure(
    mock_delete_file,
    test_client,
    auth_headers,
    create_call,
    db_session,
):
    mock_delete_file.side_effect = Exception("Storage unavailable")

    await create_call(
        direction=CallDirectionEnum.OUTGOING,
        called_number="+7917012345",
        outgoing_number="+79301234567",
    )
    await db_session.commit()

    response = await test_client.post("/compliance/erase", json={"phone_number": "+7917012345"}, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["calls_deleted"] == 1
    assert data["recordings_deleted"] == 0


@patch("src.services.compliance.delete_file", new_callable=AsyncMock)
async def test_erase_cross_workspace_isolation(
    mock_delete_file,
    test_client,
    auth_headers,
    create_call,
    create_test_user,
    db_session,
):
    other_user = await create_test_user()

    await create_call(
        owner=other_user,
        direction=CallDirectionEnum.OUTGOING,
        called_number="+7917012345",
        outgoing_number="+79301234567",
    )
    await db_session.commit()

    # Erase from the default test_user's workspace — should not touch the other workspace's call.
    response = await test_client.post("/compliance/erase", json={"phone_number": "+7917012345"}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["calls_deleted"] == 0
    mock_delete_file.assert_not_awaited()
