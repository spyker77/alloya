from uuid import uuid4

from src.enums.common import WorkspaceRoleEnum
from src.enums.integration import IntegrationProviderEnum
from src.integrations import registry
from src.integrations.base import (
    ConnectResult,
    IntegrationAuthError,
    ProviderSpec,
)


def _register_fake(
    fake_integration_spec_factory,
    validator_result: ConnectResult | Exception | None = None,
) -> ProviderSpec:
    if validator_result is None:
        # Unique account id avoids unique-constraint collisions across tests
        # that call _register_fake without pinning an explicit result.
        validator_result = ConnectResult(
            external_account_id=f"acct-{uuid4()}",
            external_account_name="Test Salon",
            config={},
        )
    spec = fake_integration_spec_factory(
        provider=IntegrationProviderEnum.YCLIENTS,
        tool_prefix="yclients_",
        validator_result=validator_result,
    )
    registry.register(spec)
    return spec


async def test_list_providers_requires_auth(test_client, integration_crypto_keys, clean_integration_registry):
    response = await test_client.get("/integrations/providers")
    assert response.status_code == 401


async def test_list_providers_returns_registered(
    test_client, auth_headers, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    _register_fake(fake_integration_spec_factory)
    response = await test_client.get("/integrations/providers", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert len(data["items"]) == 1
    item = data["items"][0]
    assert item["provider"] == "yclients"
    assert item["tool_prefix"] == "yclients_"
    assert len(item["tools"]) == 1
    assert item["tools"][0]["name"] == "yclients_book_appointment"
    assert item["auth_method"]["type"] == "static_token"


async def test_list_providers_empty_when_none_registered(
    test_client, auth_headers, integration_crypto_keys, clean_integration_registry
):
    response = await test_client.get("/integrations/providers", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == {"items": []}


async def test_list_connections_starts_empty(
    test_client, auth_headers, integration_crypto_keys, clean_integration_registry
):
    response = await test_client.get("/integrations/connections", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == {"items": []}


async def test_create_connection_happy_path(
    test_client, auth_headers, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    # Pin the account id so we can assert the validator result flows through
    # to the API response.
    validator_result = ConnectResult(
        external_account_id="acct-pinned-happy-path",
        external_account_name="Test Salon",
        config={},
    )
    _register_fake(fake_integration_spec_factory, validator_result=validator_result)
    payload = {
        "provider": "yclients",
        "display_name": "My salon",
        "credentials": {"user_token": "secret-token"},
    }
    response = await test_client.post("/integrations/connections", json=payload, headers=auth_headers)
    assert response.status_code == 201
    body = response.json()
    assert body["provider"] == "yclients"
    assert body["display_name"] == "My salon"
    assert body["external_account_id"] == "acct-pinned-happy-path"
    assert body["status"] == "active"
    assert "credentials" not in body


async def test_create_connection_invalid_credentials_returns_401(
    test_client, auth_headers, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    _register_fake(fake_integration_spec_factory, validator_result=IntegrationAuthError("rejected"))
    payload = {
        "provider": "yclients",
        "display_name": "Bad",
        "credentials": {"user_token": "wrong"},
    }
    response = await test_client.post("/integrations/connections", json=payload, headers=auth_headers)
    assert response.status_code == 401


async def test_create_connection_member_forbidden(
    test_client,
    create_auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    _register_fake(fake_integration_spec_factory)
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    payload = {
        "provider": "yclients",
        "display_name": "Test",
        "credentials": {"user_token": "secret"},
    }
    response = await test_client.post("/integrations/connections", json=payload, headers=member_headers)
    assert response.status_code == 403


async def test_create_connection_unauthenticated(test_client, integration_crypto_keys, clean_integration_registry):
    payload = {
        "provider": "yclients",
        "display_name": "Test",
        "credentials": {"user_token": "secret"},
    }
    response = await test_client.post("/integrations/connections", json=payload)
    assert response.status_code == 401


async def test_create_then_list_returns_one(
    test_client, auth_headers, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    _register_fake(fake_integration_spec_factory)
    create_resp = await test_client.post(
        "/integrations/connections",
        json={
            "provider": "yclients",
            "display_name": "Salon",
            "credentials": {"user_token": "secret"},
        },
        headers=auth_headers,
    )
    assert create_resp.status_code == 201

    list_resp = await test_client.get("/integrations/connections", headers=auth_headers)
    assert list_resp.status_code == 200
    items = list_resp.json()["items"]
    assert len(items) == 1
    assert items[0]["display_name"] == "Salon"


async def test_create_duplicate_returns_409(
    test_client, auth_headers, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    _register_fake(fake_integration_spec_factory)
    payload = {
        "provider": "yclients",
        "display_name": "First",
        "credentials": {"user_token": "secret"},
    }
    first = await test_client.post("/integrations/connections", json=payload, headers=auth_headers)
    assert first.status_code == 201
    second = await test_client.post(
        "/integrations/connections",
        json={**payload, "display_name": "Second"},
        headers=auth_headers,
    )
    assert second.status_code == 409


async def test_patch_connection_renames(
    test_client, auth_headers, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    _register_fake(fake_integration_spec_factory)
    create = await test_client.post(
        "/integrations/connections",
        json={
            "provider": "yclients",
            "display_name": "Old",
            "credentials": {"user_token": "secret"},
        },
        headers=auth_headers,
    )
    connection_id = create.json()["id"]

    patch = await test_client.patch(
        f"/integrations/connections/{connection_id}",
        json={"display_name": "New"},
        headers=auth_headers,
    )
    assert patch.status_code == 200
    assert patch.json()["display_name"] == "New"


async def test_delete_connection(
    test_client, auth_headers, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    _register_fake(fake_integration_spec_factory)
    create = await test_client.post(
        "/integrations/connections",
        json={
            "provider": "yclients",
            "display_name": "X",
            "credentials": {"user_token": "secret"},
        },
        headers=auth_headers,
    )
    connection_id = create.json()["id"]

    delete = await test_client.delete(
        f"/integrations/connections/{connection_id}",
        headers=auth_headers,
    )
    assert delete.status_code == 204

    list_resp = await test_client.get("/integrations/connections", headers=auth_headers)
    assert list_resp.json()["items"] == []


async def test_delete_connection_unknown_404(
    test_client, auth_headers, integration_crypto_keys, clean_integration_registry
):
    response = await test_client.delete(
        f"/integrations/connections/{uuid4()}",
        headers=auth_headers,
    )
    assert response.status_code == 404


async def test_other_workspace_cannot_see_connection(
    test_client,
    auth_headers,
    create_auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    _register_fake(fake_integration_spec_factory)
    create = await test_client.post(
        "/integrations/connections",
        json={
            "provider": "yclients",
            "display_name": "Workspace A",
            "credentials": {"user_token": "secret"},
        },
        headers=auth_headers,
    )
    assert create.status_code == 201

    other_headers = await create_auth_headers()
    list_resp = await test_client.get("/integrations/connections", headers=other_headers)
    assert list_resp.status_code == 200
    assert list_resp.json()["items"] == []
