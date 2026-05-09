import json
from uuid import uuid4

import httpx
import pytest

from src.enums.integration import IntegrationProviderEnum
from src.integrations import registry
from src.integrations.base import IntegrationAuthError, IntegrationConfigError, IntegrationContext
from src.integrations.iiko import provider as iiko_provider
from src.integrations.iiko.client import IikoCloudClient


def _make_context(config: dict | None = None) -> IntegrationContext:
    if config is None:
        config = {"organization_id": "org-1"}
    return IntegrationContext(
        workspace_id=uuid4(),
        connection_id=uuid4(),
        provider=IntegrationProviderEnum.IIKO,
        display_name="Cafe",
        config=config,
        credentials={"api_login": "secret-login"},
    )


def _token_response() -> httpx.Response:
    return httpx.Response(200, json={"correlationId": "x", "token": "test-token"})


async def test_validator_returns_connect_result(patch_integration_client):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/organizations"):
            return httpx.Response(
                200,
                json={"organizations": [{"id": "org-1", "name": "Cafe Pushkin"}]},
            )
        return httpx.Response(404)

    patch_integration_client(IikoCloudClient, handler)
    result = await iiko_provider.validate_credentials({"api_login": "secret-login"})
    assert result.external_account_id == "org-1"
    assert result.external_account_name == "Cafe Pushkin"
    assert result.config["organization_id"] == "org-1"
    assert result.config["organization_name"] == "Cafe Pushkin"


async def test_validator_raises_when_no_organizations(patch_integration_client):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/organizations"):
            return httpx.Response(200, json={"organizations": []})
        return httpx.Response(404)

    patch_integration_client(IikoCloudClient, handler)
    with pytest.raises(IntegrationAuthError):
        await iiko_provider.validate_credentials({"api_login": "secret-login"})


async def test_validator_rejects_blank_login(patch_integration_client):
    patch_integration_client(IikoCloudClient, lambda r: _token_response())
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.validate_credentials({"api_login": ""})


async def test_executor_find_customer_returns_full_name(patch_integration_client):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/loyalty/iiko/customer/info"):
            # Quirk: response uses "surname" (lowercase n).
            return httpx.Response(200, json={"id": "c-42", "name": "Анна", "surname": "Karenina"})
        return httpx.Response(404)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {"phone": "+79991234567"})
    assert "Анна" in output
    assert "Karenina" in output
    assert "c-42" in output


async def test_executor_find_customer_handles_no_match(patch_integration_client):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        return httpx.Response(200, json={})

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {"phone": "+79991234567"})
    assert "не найден" in output.lower()


async def test_executor_find_customer_requires_phone(patch_integration_client):
    patch_integration_client(IikoCloudClient, lambda r: _token_response())
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {})


async def test_executor_create_guest_returns_id(patch_integration_client):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/loyalty/iiko/customer/create_or_update"):
            captured["body"] = request.read().decode()
            return httpx.Response(200, json={"id": "guest-7"})
        return httpx.Response(404)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(
        _make_context(),
        "iiko_create_guest",
        {"first_name": "Иван", "last_name": "Петров", "phone": "+7 (999) 123-45-67"},
    )
    assert "guest-7" in output
    assert "+79991234567" in captured["body"]


async def test_executor_find_customer_normalises_phone(patch_integration_client):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/loyalty/iiko/customer/info"):
            captured["body"] = request.read().decode()
            return httpx.Response(200, json={"id": "c-1", "name": "Анна"})
        return httpx.Response(404)

    patch_integration_client(IikoCloudClient, handler)
    await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {"phone": "+7 (999) 123-45-67"})
    assert "+79991234567" in captured["body"]


async def test_executor_find_customer_canonicalises_russian_leading_8(patch_integration_client):
    # Caller dials in as 8XXXXXXXXXX; iiko stores the same number as +7...
    captured_bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/loyalty/iiko/customer/info"):
            captured_bodies.append(request.read().decode())
            # First lookup hits — canonical form matches.
            return httpx.Response(200, json={"id": "c-1", "name": "Анна"})
        return httpx.Response(404)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {"phone": "89991234567"})
    assert "Анна" in output
    # First request should use the canonical +7… form.
    assert "+79991234567" in captured_bodies[0]


async def test_executor_find_customer_falls_back_through_variants(patch_integration_client):
    # iiko stores phone as raw "79991234567" (no '+'); fallback variant must hit.
    seen_variants: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/loyalty/iiko/customer/info"):
            body = request.read().decode()
            phone_in_body = json.loads(body).get("phone", "")
            seen_variants.append(phone_in_body)
            if phone_in_body == "79991234567":
                return httpx.Response(200, json={"id": "c-1", "name": "Анна"})
            return httpx.Response(200, json={})  # empty match
        return httpx.Response(404)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {"phone": "+79991234567"})
    assert "Анна" in output
    assert seen_variants[0] == "+79991234567"  # canonical first
    assert "79991234567" in seen_variants  # then fallback without '+'


@pytest.mark.parametrize(
    "arguments",
    [
        {"phone": "+79991234567"},  # missing first_name
        {"first_name": "Анна"},  # missing phone
    ],
)
async def test_executor_create_guest_validates_required_fields(patch_integration_client, arguments):
    patch_integration_client(IikoCloudClient, lambda r: _token_response())
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(_make_context(), "iiko_create_guest", arguments)


async def test_executor_unknown_tool_raises_config_error(patch_integration_client):
    patch_integration_client(IikoCloudClient, lambda r: _token_response())
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(_make_context(), "iiko_does_not_exist", {})


async def test_executor_missing_organization_id_raises(patch_integration_client):
    patch_integration_client(IikoCloudClient, lambda r: _token_response())
    context = _make_context(config={})  # no organization_id
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(context, "iiko_find_customer", {"phone": "+7999"})


async def test_spec_self_registers():
    registry.register(iiko_provider.SPEC)
    spec = registry.get(IntegrationProviderEnum.IIKO)
    assert spec.tool_prefix == "iiko_"
    assert {t.name for t in spec.tools} == {"iiko_find_customer", "iiko_create_guest"}
