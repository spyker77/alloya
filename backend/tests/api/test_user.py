from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import select

from src.enums.common import WorkspaceRoleEnum
from src.enums.telephony import CallStatusEnum
from src.models.call import Call
from src.models.pending_external_deletion import PendingExternalDeletion
from src.models.user import User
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


async def test_update_my_profile_ignores_is_active(test_client, auth_headers, test_user, db_session):
    response = await test_client.patch("/users/me", json={"name": "Changed", "is_active": False}, headers=auth_headers)
    assert response.status_code == 200
    await db_session.refresh(test_user.user)
    assert test_user.user.is_active is True  # the injected field was ignored


async def test_update_my_profile_duplicate_email(test_client, create_test_user, auth_headers):
    other_user = await create_test_user(email="existing@example.com")

    response = await test_client.patch("/users/me", json={"email": other_user.user.email}, headers=auth_headers)

    assert response.status_code == 409
    assert "уже используется" in response.json()["error"]["message"].lower()


async def test_update_my_profile_same_email(test_client, test_user, auth_headers):
    response = await test_client.patch("/users/me", json={"email": test_user.user.email}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["email"] == test_user.user.email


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


async def test_delete_my_account_solo_owner(test_client, auth_headers, monkeypatch):
    # Stub S3 delete so the test doesn't hit MinIO; we don't assert on it here.
    monkeypatch.setattr("src.services.compliance.delete_file", AsyncMock())
    response = await test_client.delete("/users/me", headers=auth_headers)

    assert response.status_code == 204


async def test_delete_my_account_purges_external_stores(
    test_client,
    auth_headers,
    create_call,
    create_assistant,
    db_session,
    test_user,
):
    # Pre-condition: an assistant with a vector_store_id and a call with a recording.
    assistant = await create_assistant()
    assistant.vector_store_id = "vs-stub"
    call = await create_call(with_recording=True)
    await db_session.commit()

    mock_delete_file = AsyncMock()
    mock_yandex_client = AsyncMock()
    mock_yandex_client.vector_stores.delete = AsyncMock(return_value=None)
    mock_yandex_client.files.delete = AsyncMock(return_value=None)

    with (
        patch("src.services.compliance.delete_file", mock_delete_file),
        patch("src.services.compliance.get_yandex_vector_store_client", return_value=mock_yandex_client),
    ):
        response = await test_client.delete("/users/me", headers=auth_headers)

    assert response.status_code == 204
    mock_delete_file.assert_any_await(call.recording_key)
    mock_yandex_client.vector_stores.delete.assert_any_await("vs-stub")


async def test_delete_my_account_defers_what_storage_refuses_and_still_completes(
    test_client,
    auth_headers,
    create_call,
    db_session,
    test_user,
    monkeypatch,
):
    call = await create_call(with_recording=True)
    call_id, recording_key = call.id, call.recording_key
    user_id = test_user.user.id
    monkeypatch.setattr(
        "src.services.compliance.delete_file",
        AsyncMock(side_effect=RuntimeError("provider secret")),
    )

    response = await test_client.delete("/users/me", headers=auth_headers)

    assert response.status_code == 204
    db_session.expire_all()
    assert await db_session.get(User, user_id) is None
    assert await db_session.get(Call, call_id) is None
    queued = (
        await db_session.execute(
            select(PendingExternalDeletion).where(PendingExternalDeletion.reference == recording_key)
        )
    ).scalar_one()
    assert queued.workspace_id == test_user.workspace_id
    assert "provider secret" in (queued.last_error or "")


async def test_delete_my_account_refuses_active_calls(test_client, auth_headers, create_call, db_session, test_user):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    call_id = call.id
    user_id = test_user.user.id

    response = await test_client.delete("/users/me", headers=auth_headers)

    assert response.status_code == 409
    assert await db_session.get(User, user_id) is not None
    assert await db_session.get(Call, call_id) is not None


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
    assert response.json()["error"]["message"] == (
        "Нельзя удалить аккаунт, пока вы единственный владелец рабочего пространства с другими участниками. "
        "Сначала назначьте другого владельца"
    )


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
