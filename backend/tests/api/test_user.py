from uuid import uuid4

from src.enums.common import WorkspaceRoleEnum
from src.security.jwt import create_access_token
from src.services.user import UserService


async def test_get_my_profile(test_client, test_user, auth_headers):
    response = await test_client.get("/users/me", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["email"] == test_user.email
    assert data["id"] == str(test_user.id)


async def test_update_my_profile(test_client, auth_headers):
    update_data = {"email": f"updated-{uuid4()}@example.com"}

    response = await test_client.patch("/users/me", json=update_data, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["email"] == update_data["email"]


async def test_update_my_profile_duplicate_email(test_client, create_test_user, auth_headers):
    other_user = await create_test_user(email="existing@example.com")

    response = await test_client.patch("/users/me", json={"email": other_user.email}, headers=auth_headers)

    assert response.status_code == 409
    assert "уже используется" in response.json()["error"]["message"].lower()


async def test_update_my_profile_same_email(test_client, test_user, auth_headers):
    response = await test_client.patch("/users/me", json={"email": test_user.email}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["email"] == test_user.email


async def test_update_my_profile_cannot_deactivate_self(test_client, auth_headers):
    response = await test_client.patch("/users/me", json={"is_active": False}, headers=auth_headers)

    assert response.status_code == 403
    assert "нельзя деактивировать" in response.json()["error"]["message"].lower()


async def test_update_my_profile_user_deleted(test_client, auth_headers, test_user, db_session):
    user_service = UserService(db_session)
    await user_service.delete_user(test_user.id)

    response = await test_client.patch("/users/me", json={"email": "new@example.com"}, headers=auth_headers)

    assert response.status_code == 401


async def test_change_password(test_client, test_user, auth_headers):
    change_data = {"current_password": test_user._test_password, "new_password": "newpassword456"}

    response = await test_client.post("/auth/password/change", json=change_data, headers=auth_headers)

    assert response.status_code == 204


async def test_change_password_wrong_current(test_client, auth_headers):
    change_data = {"current_password": "wrongpassword", "new_password": "newpassword456"}

    response = await test_client.post("/auth/password/change", json=change_data, headers=auth_headers)

    assert response.status_code == 400
    assert "неверный" in response.json()["error"]["message"].lower()


async def test_delete_my_account_solo_owner(test_client, auth_headers):
    response = await test_client.delete("/users/me", headers=auth_headers)

    assert response.status_code == 204


async def test_delete_my_account_co_owner(test_client, test_user, create_test_user, db_session):
    co_owner = await create_test_user()
    co_owner.workspace_id = test_user.workspace_id
    co_owner.workspace_role = WorkspaceRoleEnum.OWNER
    await db_session.commit()

    token = create_access_token(test_user.id)
    headers = {"Authorization": f"Bearer {token}"}

    response = await test_client.delete("/users/me", headers=headers)

    assert response.status_code == 204


async def test_delete_my_account_last_owner_with_members_blocked(test_client, test_user, create_test_user, db_session):
    member = await create_test_user()
    member.workspace_id = test_user.workspace_id
    member.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    token = create_access_token(test_user.id)
    headers = {"Authorization": f"Bearer {token}"}

    response = await test_client.delete("/users/me", headers=headers)

    assert response.status_code == 409
    assert "transfer ownership" in response.json()["error"]["message"].lower()


async def test_delete_my_account_non_owner(test_client, test_user, create_test_user, db_session):
    member = await create_test_user()
    member.workspace_id = test_user.workspace_id
    member.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    token = create_access_token(member.id)
    headers = {"Authorization": f"Bearer {token}"}

    response = await test_client.delete("/users/me", headers=headers)

    assert response.status_code == 204
