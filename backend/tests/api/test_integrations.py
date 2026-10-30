import dataclasses
import logging
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.enums.common import WorkspaceRoleEnum
from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum
from src.integrations import registry
from src.integrations.base import (
    ConnectResult,
    IntegrationAuthError,
    IntegrationBusinessError,
    IntegrationConfigError,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationOutcomeUnknownError,
    IntegrationRateLimitError,
    IntegrationTransientError,
    MarketplaceInstall,
    ProviderSpec,
)
from src.models.integration import IntegrationConnection


def _register_fake(
    fake_integration_spec_factory,
    validator_result: ConnectResult | Exception | None = None,
) -> ProviderSpec:
    if validator_result is None:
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
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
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
    test_client,
    auth_headers,
    integration_crypto_keys,
    clean_integration_registry,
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
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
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


async def test_connection_setup_preserves_provider_errors(
    test_client,
    auth_headers,
    db_session,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
    caplog,
):
    _register_fake(fake_integration_spec_factory)
    payload = {
        "provider": "yclients",
        "display_name": "Existing connection",
        "credentials": {"user_token": "original-secret"},
    }
    created = await test_client.post("/integrations/connections", json=payload, headers=auth_headers)
    assert created.status_code == 201
    connection_id = created.json()["id"]
    snapshot = list((await db_session.execute(select(IntegrationConnection.__table__))).mappings())
    failures = (
        (IntegrationAuthError, 401, "unauthorized", "integration_auth_failed"),
        (IntegrationConfigError, 400, "bad_request", "integration_config_invalid"),
        (IntegrationTransientError, 503, "service_unavailable", "integration_transient"),
        (IntegrationOutcomeUnknownError, 503, "service_unavailable", "integration_transient"),
        (IntegrationError, 502, "bad_gateway", "integration_error"),
        (IntegrationBusinessError, 502, "bad_gateway", "integration_error"),
        (IntegrationRateLimitError, 502, "bad_gateway", "integration_error"),
        (IntegrationNotFoundError, 502, "bad_gateway", "integration_error"),
    )
    for operation in ("create", "update", "install"):
        for error_type, expected_status, expected_code, expected_message in failures:
            caplog.clear()
            error = error_type("private provider detail: token=do-not-expose")
            registry.PROVIDERS[IntegrationProviderEnum.YCLIENTS] = fake_integration_spec_factory(
                validator_result=error,
                marketplace_install_result=error,
                auth_type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL
                if operation == "install"
                else IntegrationAuthTypeEnum.STATIC_TOKEN,
            )
            if operation == "install":
                response = await test_client.get(
                    "/integrations/yclients/install/callback?salon_id=42&user_data=private-callback-data",
                    headers=auth_headers,
                )
            else:
                if operation == "create":
                    response = await test_client.post("/integrations/connections", json=payload, headers=auth_headers)
                else:
                    response = await test_client.patch(
                        f"/integrations/connections/{connection_id}",
                        json={"credentials": {"user_token": "replacement-secret"}},
                        headers=auth_headers,
                    )
            assert response.status_code == expected_status, (operation, error_type)
            assert response.json() == {"error": {"code": expected_code, "message": expected_message}}, (
                operation,
                error_type,
            )
            assert list((await db_session.execute(select(IntegrationConnection.__table__))).mappings()) == snapshot
            records = [record for record in caplog.records if record.name == "src.middleware"]
            assert len(records) == 1
            assert records[0].levelno == (logging.ERROR if expected_status >= 500 else logging.INFO)
            assert error_type.__name__ in records[0].getMessage()
            assert "do-not-expose" not in records[0].getMessage()
            assert "private-callback-data" not in records[0].getMessage()
            assert records[0].exc_info is None

    unexpected = RuntimeError("unexpected provider defect")
    registry.PROVIDERS[IntegrationProviderEnum.YCLIENTS] = fake_integration_spec_factory(validator_result=unexpected)
    with pytest.raises(RuntimeError) as raised:
        await test_client.post("/integrations/connections", json=payload, headers=auth_headers)
    assert raised.value is unexpected
    assert list((await db_session.execute(select(IntegrationConnection.__table__))).mappings()) == snapshot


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
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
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
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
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
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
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
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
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
    test_client,
    auth_headers,
    integration_crypto_keys,
    clean_integration_registry,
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


def _register_marketplace_fake(
    fake_integration_spec_factory,
    install: MarketplaceInstall | Exception | None = None,
) -> ProviderSpec:
    if install is None:
        install = MarketplaceInstall(
            external_account_id=f"acct-{uuid4()}",
            external_account_name="Test Salon",
            config={"company_id": 42},
            credentials={"user_token": "system-tkn"},
        )
    spec = fake_integration_spec_factory(
        provider=IntegrationProviderEnum.YCLIENTS,
        tool_prefix="yclients_",
        auth_type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL,
        marketplace_listing_url="https://www.yclients.com/marketplace/",
        marketplace_install_result=install,
    )
    registry.register(spec)
    return spec


async def test_marketplace_install_callback_requires_auth(
    test_client,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    _register_marketplace_fake(fake_integration_spec_factory)
    response = await test_client.get("/integrations/yclients/install/callback?salon_id=42")
    assert response.status_code == 401


async def test_marketplace_install_callback_creates_connection(
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    install = MarketplaceInstall(
        external_account_id="42",
        external_account_name="Beauty Place",
        config={"company_id": 42, "application_id": 7777, "timezone": "Europe/Moscow"},
        credentials={"user_token": "system-tkn"},
    )
    _register_marketplace_fake(fake_integration_spec_factory, install=install)
    response = await test_client.get(
        "/integrations/yclients/install/callback?salon_id=42",
        headers=auth_headers,
    )
    assert response.status_code == 201
    data = response.json()
    assert data["provider"] == "yclients"
    assert data["external_account_id"] == "42"
    assert data["external_account_name"] == "Beauty Place"
    assert data["auth_type"] == "marketplace_install"
    assert data["status"] == "active"


async def test_marketplace_install_callback_forwards_full_query_string(
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    captured: dict = {}
    install_result = MarketplaceInstall(
        external_account_id="42", external_account_name="X", config={"company_id": 42}, credentials={}
    )

    async def _capturing_installer(query: dict):
        captured.update(query)
        return install_result

    base_spec = fake_integration_spec_factory(
        auth_type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL,
        marketplace_install_result=install_result,
    )
    spec = dataclasses.replace(base_spec, marketplace_installer=_capturing_installer)
    registry.register(spec)

    response = await test_client.get(
        "/integrations/yclients/install/callback?salon_id=42&user_data=YWJj&user_data_sign=deadbeef",
        headers=auth_headers,
    )
    assert response.status_code == 201
    assert captured == {"salon_id": "42", "user_data": "YWJj", "user_data_sign": "deadbeef"}


async def test_marketplace_install_callback_unknown_provider_400(
    test_client,
    auth_headers,
    integration_crypto_keys,
    clean_integration_registry,
):
    response = await test_client.get(
        "/integrations/yclients/install/callback?salon_id=42",
        headers=auth_headers,
    )
    assert response.status_code == 400


async def test_marketplace_install_callback_rejects_form_input_provider(
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    _register_fake(fake_integration_spec_factory)
    response = await test_client.get(
        "/integrations/yclients/install/callback?salon_id=42",
        headers=auth_headers,
    )
    assert response.status_code == 400


async def test_marketplace_install_callback_returns_provider_listing_url(
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    _register_marketplace_fake(fake_integration_spec_factory)
    response = await test_client.get("/integrations/providers", headers=auth_headers)
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["auth_method"]["type"] == "marketplace_install"
    assert item["auth_method"]["fields"] == []
    assert item["marketplace_listing_url"] == "https://www.yclients.com/marketplace/"


async def test_unready_provider_refuses_a_new_connection(
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(
        fake_integration_spec_factory(
            provider=IntegrationProviderEnum.YCLIENTS,
            tool_prefix="yclients_",
            ready=False,
        )
    )
    payload = {"provider": "yclients", "display_name": "My salon", "credentials": {"user_token": "secret-token"}}

    response = await test_client.post("/integrations/connections", json=payload, headers=auth_headers)

    assert response.status_code == 409
    assert response.json()["error"]["message"] == "provider_not_available:yclients"


async def test_unready_provider_refuses_a_marketplace_install(
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(
        fake_integration_spec_factory(
            provider=IntegrationProviderEnum.YCLIENTS,
            tool_prefix="yclients_",
            auth_type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL,
            marketplace_install_result=MarketplaceInstall(
                external_account_id="acct-mp",
                external_account_name="Salon",
                credentials={},
                config={},
            ),
            ready=False,
        )
    )

    response = await test_client.get("/integrations/yclients/install/callback?salon_id=1", headers=auth_headers)

    assert response.status_code == 409
    assert response.json()["error"]["message"] == "provider_not_available:yclients"


async def test_an_unready_provider_still_appears_in_the_catalogue(
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(
        fake_integration_spec_factory(
            provider=IntegrationProviderEnum.YCLIENTS,
            tool_prefix="yclients_",
            ready=False,
        )
    )

    response = await test_client.get("/integrations/providers", headers=auth_headers)

    assert response.status_code == 200
    entry = next(p for p in response.json()["items"] if p["provider"] == "yclients")
    assert entry["ready"] is False


async def test_an_existing_connection_survives_its_provider_becoming_unready(
    test_client,
    auth_headers,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    pinned = ConnectResult(external_account_id="acct-rollback", external_account_name="Salon", config={})
    _register_fake(fake_integration_spec_factory, validator_result=pinned)
    created = await test_client.post(
        "/integrations/connections",
        json={"provider": "yclients", "display_name": "My salon", "credentials": {"user_token": "old"}},
        headers=auth_headers,
    )
    assert created.status_code == 201
    connection_id = created.json()["id"]

    registry.PROVIDERS[IntegrationProviderEnum.YCLIENTS] = dataclasses.replace(
        registry.get(IntegrationProviderEnum.YCLIENTS),
        ready=False,
    )

    rotated = await test_client.patch(
        f"/integrations/connections/{connection_id}",
        json={"credentials": {"user_token": "rotated"}},
        headers=auth_headers,
    )

    assert rotated.status_code == 200


def test_provider_spec_has_no_default_for_ready():
    ready_field = next(f for f in dataclasses.fields(ProviderSpec) if f.name == "ready")

    assert ready_field.default is dataclasses.MISSING
    assert ready_field.default_factory is dataclasses.MISSING


def test_every_registered_provider_declares_whether_it_ships():
    undeclared = [s.provider.value for s in registry.all_providers() if not isinstance(s.ready, bool)]

    assert undeclared == []
