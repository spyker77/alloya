from uuid import uuid4

import pytest

from src.enums.common import WorkspaceRoleEnum
from src.services.api_key import APIKeyService


async def test_create_api_key(test_client, auth_headers):
    data = {"name": "Test API Key"}

    response = await test_client.post("/api-keys", json=data, headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    assert result["name"] == "Test API Key"
    assert "key" in result
    assert "key_prefix" in result
    assert "id" in result
    assert result["is_active"] is True


async def test_create_api_key_with_expiry(test_client, auth_headers):
    data = {"name": "Expiring Key", "expires_in_days": 30}

    response = await test_client.post("/api-keys", json=data, headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    assert result["name"] == "Expiring Key"
    assert result["expires_at"] is not None


async def test_create_api_key_unauthenticated(test_client):
    response = await test_client.post("/api-keys", json={"name": "Test"})

    assert response.status_code == 401


async def test_list_api_keys(test_client, auth_headers, db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    # Create a few API keys.
    await api_key_service.create_api_key(test_user.workspace_id, "Key 1", created_by_user_id=test_user.user.id)
    await api_key_service.create_api_key(test_user.workspace_id, "Key 2", created_by_user_id=test_user.user.id)

    response = await test_client.get("/api-keys", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert "items" in data
    assert "total" in data
    assert data["total"] >= 2
    # Keys in list should NOT have the full key.
    for item in data["items"]:
        assert "key" not in item
        assert "key_prefix" in item


async def test_list_api_keys_pagination(test_client, auth_headers, db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    for i in range(5):
        await api_key_service.create_api_key(test_user.workspace_id, f"Key {i}", created_by_user_id=test_user.user.id)

    response = await test_client.get("/api-keys?page=1&page_size=2", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert len(data["items"]) == 2
    assert data["total"] >= 5
    assert data["page"] == 1
    assert data["page_size"] == 2


async def test_list_api_keys_unauthenticated(test_client):
    response = await test_client.get("/api-keys")

    assert response.status_code == 401


async def test_get_api_key(test_client, auth_headers, db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, _ = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Single Key",
        created_by_user_id=test_user.user.id,
    )

    response = await test_client.get(f"/api-keys/{api_key.id}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(api_key.id)
    assert data["name"] == "Single Key"
    # Should NOT return the full key on get.
    assert "key" not in data or data.get("key") is None


async def test_get_api_key_not_found(test_client, auth_headers):
    response = await test_client.get(f"/api-keys/{uuid4()}", headers=auth_headers)

    assert response.status_code == 404


async def test_get_api_key_wrong_user(test_client, auth_headers, db_session, redis_client, create_test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    other_user = await create_test_user()
    api_key, _ = await api_key_service.create_api_key(
        other_user.workspace_id,
        "Other User Key",
        created_by_user_id=other_user.user.id,
    )

    response = await test_client.get(f"/api-keys/{api_key.id}", headers=auth_headers)

    assert response.status_code == 404


async def test_rotate_api_key(test_client, auth_headers, db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, old_plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Rotate Me",
        created_by_user_id=test_user.user.id,
    )

    response = await test_client.post(f"/api-keys/{api_key.id}/rotate", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert "key" in data
    assert data["key"] != old_plain_key
    assert data["id"] == str(api_key.id)
    assert data["rotated_at"] is not None


async def test_rotate_api_key_not_found(test_client, auth_headers):
    response = await test_client.post(f"/api-keys/{uuid4()}/rotate", headers=auth_headers)

    assert response.status_code == 404


async def test_rotate_api_key_wrong_user(test_client, auth_headers, db_session, redis_client, create_test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    other_user = await create_test_user()
    api_key, _ = await api_key_service.create_api_key(
        other_user.workspace_id,
        "Other User Key",
        created_by_user_id=other_user.user.id,
    )

    response = await test_client.post(f"/api-keys/{api_key.id}/rotate", headers=auth_headers)

    assert response.status_code == 404


async def test_deactivate_api_key(test_client, auth_headers, db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, _ = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Delete Me",
        created_by_user_id=test_user.user.id,
    )

    response = await test_client.delete(f"/api-keys/{api_key.id}", headers=auth_headers)

    assert response.status_code == 204

    # Verify the key is no longer in the list.
    list_response = await test_client.get("/api-keys", headers=auth_headers)
    key_ids = [k["id"] for k in list_response.json()["items"]]
    assert str(api_key.id) not in key_ids


async def test_deactivate_api_key_not_found(test_client, auth_headers):
    response = await test_client.delete(f"/api-keys/{uuid4()}", headers=auth_headers)

    assert response.status_code == 404


async def test_deactivate_api_key_wrong_user(test_client, auth_headers, db_session, redis_client, create_test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    other_user = await create_test_user()
    api_key, _ = await api_key_service.create_api_key(
        other_user.workspace_id,
        "Other User Key",
        created_by_user_id=other_user.user.id,
    )

    response = await test_client.delete(f"/api-keys/{api_key.id}", headers=auth_headers)

    assert response.status_code == 404


async def test_auth_with_api_key(test_client, db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    _, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Auth Key",
        created_by_user_id=test_user.user.id,
    )

    # Use API key to access a protected endpoint.
    db_session.expire_all()
    headers = {"X-API-Key": plain_key}
    response = await test_client.get("/users/me", headers=headers)

    assert response.status_code == 200
    data = response.json()
    assert data["email"] == test_user.user.email


async def test_auth_with_invalid_api_key(test_client):
    headers = {"X-API-Key": "invalid_key_that_does_not_exist"}
    response = await test_client.get("/users/me", headers=headers)

    assert response.status_code == 401


@pytest.mark.parametrize("name_length", [1, 100])
async def test_create_api_key_name_boundary(test_client, auth_headers, name_length):
    data = {"name": "A" * name_length}

    response = await test_client.post("/api-keys", json=data, headers=auth_headers)

    assert response.status_code == 201
    assert len(response.json()["name"]) == name_length


async def test_create_api_key_name_too_long(test_client, auth_headers):
    data = {"name": "A" * 101}

    response = await test_client.post("/api-keys", json=data, headers=auth_headers)

    assert response.status_code == 422


async def test_create_api_key_empty_name(test_client, auth_headers):
    data = {"name": ""}

    response = await test_client.post("/api-keys", json=data, headers=auth_headers)

    assert response.status_code == 422


async def test_the_profile_endpoint_is_identical_under_both_auth_schemes(
    test_client,
    db_session,
    redis_client,
    test_user,
    auth_headers,
):
    api_key_service = APIKeyService(db_session, redis_client)
    _, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Parity Key",
        created_by_user_id=test_user.user.id,
    )

    db_session.expire_all()
    via_jwt = await test_client.get("/users/me", headers=auth_headers)
    db_session.expire_all()
    via_api_key = await test_client.get("/users/me", headers={"X-API-Key": plain_key})

    assert via_jwt.status_code == 200, via_jwt.text
    assert via_api_key.status_code == 200, via_api_key.text
    assert via_jwt.json() == via_api_key.json()


async def test_a_key_is_created_read_only_by_default(test_client, auth_headers):
    r = await test_client.post("/api-keys", json={"name": "integration"}, headers=auth_headers)

    assert r.status_code == 201
    assert r.json()["role"] == WorkspaceRoleEnum.MEMBER


async def test_an_owner_can_grant_a_key_admin_rights(test_client, auth_headers):
    r = await test_client.post("/api-keys", json={"name": "deploy", "role": "admin"}, headers=auth_headers)

    assert r.status_code == 201
    assert r.json()["role"] == WorkspaceRoleEnum.ADMIN


async def test_nobody_can_mint_an_owner_key(test_client, auth_headers):
    r = await test_client.post("/api-keys", json={"name": "godmode", "role": "owner"}, headers=auth_headers)

    assert r.status_code == 400


async def test_an_admin_cannot_grant_a_key_more_than_they_hold(
    test_client,
    auth_headers_for,
    member_in_workspace,
    test_user,
):
    admin = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.ADMIN)

    r = await test_client.post("/api-keys", json={"name": "escalate", "role": "owner"}, headers=auth_headers_for(admin))

    assert r.status_code == 400


async def test_the_role_is_visible_on_the_listing(test_client, auth_headers):
    await test_client.post("/api-keys", json={"name": "listed", "role": "admin"}, headers=auth_headers)

    items = (await test_client.get("/api-keys", headers=auth_headers)).json()["items"]

    assert {i["role"] for i in items} == {WorkspaceRoleEnum.ADMIN}


async def test_a_role_no_endpoint_would_honour_cannot_be_granted(test_client, auth_headers):
    r = await test_client.post("/api-keys", json={"name": "useless", "role": "viewer"}, headers=auth_headers)

    assert r.status_code == 400
