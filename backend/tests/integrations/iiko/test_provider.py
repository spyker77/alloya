from uuid import uuid4

import httpx
import pytest

from src.enums.integration import IntegrationProviderEnum
from src.integrations import registry
from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
)
from src.integrations.iiko import provider as iiko_provider
from src.integrations.iiko.client import IikoCloudClient


def _patch_client(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    real_init = IikoCloudClient.__init__

    def _wrapped(self, *args, **kwargs):
        kwargs["transport"] = transport
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(IikoCloudClient, "__init__", _wrapped)


def _make_context(config: dict | None = None) -> IntegrationContext:
    # Use ``is None`` (not ``or``) so callers can pass ``{}`` to exercise
    # the missing-organization_id branch — an empty dict is falsy and
    # would otherwise be silently replaced with the default below.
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


async def test_validator_returns_connect_result(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/organizations"):
            return httpx.Response(
                200,
                json={"organizations": [{"id": "org-1", "name": "Cafe Pushkin"}]},
            )
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    result = await iiko_provider.validate_credentials({"api_login": "secret-login"})
    assert result.external_account_id == "org-1"
    assert result.external_account_name == "Cafe Pushkin"
    assert result.config["organization_id"] == "org-1"
    assert result.config["organization_name"] == "Cafe Pushkin"


async def test_validator_raises_when_no_organizations(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/organizations"):
            return httpx.Response(200, json={"organizations": []})
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    with pytest.raises(IntegrationAuthError):
        await iiko_provider.validate_credentials({"api_login": "secret-login"})


async def test_validator_rejects_blank_login(monkeypatch):
    _patch_client(monkeypatch, lambda r: _token_response())
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.validate_credentials({"api_login": ""})


async def test_executor_find_customer_returns_full_name(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/loyalty/iiko/customer/get_customer_info"):
            return httpx.Response(200, json={"id": "c-42", "name": "Анна", "surName": "Karenina"})
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    output = await iiko_provider.execute_tool(
        _make_context(),
        "iiko_find_customer",
        {"phone": "+79991234567"},
    )
    assert "Анна" in output
    assert "Karenina" in output
    assert "c-42" in output


async def test_executor_find_customer_handles_no_match(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        return httpx.Response(200, json={})

    _patch_client(monkeypatch, handler)
    output = await iiko_provider.execute_tool(
        _make_context(),
        "iiko_find_customer",
        {"phone": "+79991234567"},
    )
    assert "не найден" in output.lower()


async def test_executor_find_customer_requires_phone(monkeypatch):
    _patch_client(monkeypatch, lambda r: _token_response())
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {})


async def test_executor_create_guest_returns_id(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/loyalty/iiko/customer/create_or_update"):
            captured["body"] = request.read().decode()
            return httpx.Response(200, json={"id": "guest-7"})
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    output = await iiko_provider.execute_tool(
        _make_context(),
        "iiko_create_guest",
        # LLM-style messy formatting: spaces, parens, dashes — provider
        # must collapse to a clean form before forwarding to iiko.
        {"first_name": "Иван", "last_name": "Петров", "phone": "+7 (999) 123-45-67"},
    )
    assert "guest-7" in output
    assert "+79991234567" in captured["body"]


async def test_executor_find_customer_normalises_phone(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/loyalty/iiko/customer/get_customer_info"):
            captured["body"] = request.read().decode()
            return httpx.Response(200, json={"id": "c-1", "name": "Анна"})
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    await iiko_provider.execute_tool(
        _make_context(),
        "iiko_find_customer",
        {"phone": "+7 (999) 123-45-67"},
    )
    assert "+79991234567" in captured["body"]


@pytest.mark.parametrize(
    "arguments",
    [
        {"phone": "+79991234567"},  # missing first_name
        {"first_name": "Анна"},  # missing phone
    ],
)
async def test_executor_create_guest_validates_required_fields(monkeypatch, arguments):
    _patch_client(monkeypatch, lambda r: _token_response())
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(_make_context(), "iiko_create_guest", arguments)


async def test_executor_unknown_tool_raises_config_error(monkeypatch):
    _patch_client(monkeypatch, lambda r: _token_response())
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(_make_context(), "iiko_does_not_exist", {})


async def test_executor_missing_organization_id_raises(monkeypatch):
    _patch_client(monkeypatch, lambda r: _token_response())
    context = _make_context(config={})  # no organization_id
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(context, "iiko_find_customer", {"phone": "+7999"})


async def test_spec_self_registers():
    registry.register(iiko_provider.SPEC)
    spec = registry.get(IntegrationProviderEnum.IIKO)
    assert spec.tool_prefix == "iiko_"
    assert {t.name for t in spec.tools} == {
        "iiko_find_customer",
        "iiko_create_guest",
    }
