from unittest.mock import AsyncMock, patch
from uuid import uuid4

from src.enums.common import WorkspaceRoleEnum
from src.services.user import UserService


async def test_get_my_profile(test_client, test_user, auth_headers):
    response = await test_client.get("/users/me", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["email"] == test_user.user.email
    assert data["id"] == str(test_user.user.id)


async def test_export_my_data_requires_auth(test_client):
    response = await test_client.get("/users/me/export")

    assert response.status_code == 401


async def test_export_my_data(test_client, test_user, auth_headers):
    response = await test_client.get("/users/me/export", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["profile"]["email"] == test_user.user.email
    assert data["profile"]["id"] == str(test_user.user.id)
    assert "password_hash" not in data["profile"]
    assert "token_version" not in data["profile"]
    assert len(data["memberships"]) >= 1
    assert isinstance(data["notification_channels"], list)
    assert data["processing_info"]["operator"]
    assert data["processing_info"]["policy_url"] == "/privacy"
    assert "exported_at" in data


async def test_update_my_profile(test_client, auth_headers):
    update_data = {"email": f"updated-{uuid4()}@example.com"}

    response = await test_client.patch("/users/me", json=update_data, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["email"] == update_data["email"]


async def test_update_my_profile_duplicate_email(test_client, create_test_user, auth_headers):
    other_user = await create_test_user(email="existing@example.com")

    response = await test_client.patch("/users/me", json={"email": other_user.user.email}, headers=auth_headers)

    assert response.status_code == 409
    assert "уже используется" in response.json()["error"]["message"].lower()


async def test_update_my_profile_same_email(test_client, test_user, auth_headers):
    response = await test_client.patch("/users/me", json={"email": test_user.user.email}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["email"] == test_user.user.email


async def test_update_my_profile_cannot_deactivate_self(test_client, auth_headers):
    response = await test_client.patch("/users/me", json={"is_active": False}, headers=auth_headers)

    assert response.status_code == 403
    assert "нельзя деактивировать" in response.json()["error"]["message"].lower()


async def test_update_my_profile_user_deleted(test_client, auth_headers, test_user, db_session):
    user_service = UserService(db_session)
    await user_service.delete_user(test_user.user.id)

    response = await test_client.patch("/users/me", json={"email": "new@example.com"}, headers=auth_headers)

    assert response.status_code == 401


async def test_change_password(test_client, test_user, auth_headers):
    change_data = {"current_password": test_user.password, "new_password": "newpassword456"}

    response = await test_client.post("/auth/password/change", json=change_data, headers=auth_headers)

    assert response.status_code == 204


async def test_change_password_wrong_current(test_client, auth_headers):
    change_data = {"current_password": "wrongpassword", "new_password": "newpassword456"}

    response = await test_client.post("/auth/password/change", json=change_data, headers=auth_headers)

    assert response.status_code == 400
    assert "неверный" in response.json()["error"]["message"].lower()


@patch("src.services.compliance.get_qdrant_client")
@patch("src.services.compliance.delete_file", new_callable=AsyncMock)
async def test_delete_my_account_solo_owner(mock_delete_file, mock_qdrant, test_client, auth_headers):
    mock_qdrant.return_value.delete_collection = AsyncMock(return_value=True)

    response = await test_client.delete("/users/me", headers=auth_headers)

    assert response.status_code == 204


@patch("src.services.compliance.get_qdrant_client")
@patch("src.services.compliance.delete_file", new_callable=AsyncMock)
async def test_delete_my_account_purges_external_stores(
    mock_delete_file,
    mock_qdrant,
    test_client,
    auth_headers,
    create_call,
    db_session,
):
    mock_qdrant.return_value.delete_collection = AsyncMock(return_value=True)
    call = await create_call(with_recording=True)
    await db_session.commit()

    response = await test_client.delete("/users/me", headers=auth_headers)

    assert response.status_code == 204
    mock_delete_file.assert_any_await(call.recording_key)
    mock_qdrant.return_value.delete_collection.assert_awaited_once()


async def test_delete_my_account_co_owner(test_client, test_user, member_in_workspace, auth_headers_for):
    await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.OWNER)

    headers = auth_headers_for(test_user)

    response = await test_client.delete("/users/me", headers=headers)

    assert response.status_code == 204


async def test_delete_my_account_last_owner_with_members_blocked(
    test_client,
    test_user,
    member_in_workspace,
    auth_headers_for,
):
    await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)

    headers = auth_headers_for(test_user)

    response = await test_client.delete("/users/me", headers=headers)

    assert response.status_code == 409
    assert "transfer ownership" in response.json()["error"]["message"].lower()


async def test_delete_my_account_non_owner(test_client, test_user, member_in_workspace, auth_headers_for):
    member = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)

    headers = auth_headers_for(member)

    response = await test_client.delete("/users/me", headers=headers)

    assert response.status_code == 204


async def test_get_my_consents_requires_auth(test_client):
    response = await test_client.get("/users/me/consents")

    assert response.status_code == 401


async def test_get_my_consents_defaults_to_not_granted(test_client, auth_headers):
    response = await test_client.get("/users/me/consents", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == {"marketing_email": False}


async def test_update_my_consents_grant_then_withdraw(test_client, auth_headers):
    grant = await test_client.patch("/users/me/consents", json={"marketing_email": True}, headers=auth_headers)
    assert grant.status_code == 200
    assert grant.json()["marketing_email"] is True
    assert (await test_client.get("/users/me/consents", headers=auth_headers)).json()["marketing_email"] is True
    withdraw = await test_client.patch("/users/me/consents", json={"marketing_email": False}, headers=auth_headers)
    assert withdraw.status_code == 200
    assert withdraw.json()["marketing_email"] is False
    assert (await test_client.get("/users/me/consents", headers=auth_headers)).json()["marketing_email"] is False
