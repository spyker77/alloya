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
from src.integrations.retailcrm import provider as retailcrm_provider
from src.integrations.retailcrm.client import RetailcrmClient


def _ok(payload: dict) -> httpx.Response:
    return httpx.Response(200, json={"success": True, **payload})


def _patch_client(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    real_init = RetailcrmClient.__init__

    def _wrapped(self, *args, **kwargs):
        kwargs["transport"] = transport
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(RetailcrmClient, "__init__", _wrapped)


def _make_context(config: dict | None = None) -> IntegrationContext:
    return IntegrationContext(
        workspace_id=uuid4(),
        connection_id=uuid4(),
        provider=IntegrationProviderEnum.RETAILCRM,
        display_name="Ромашка",
        config=config or {"subdomain": "acme", "site_code": "main"},
        credentials={"subdomain": "acme", "api_key": "secret"},
    )


async def test_validator_returns_connect_result(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/credentials"):
            return _ok({"siteAccess": "access_full"})
        if request.url.path.endswith("/reference/sites"):
            return _ok({"sites": {"main": {"code": "main", "name": "Main store"}}})
        return _ok({})

    _patch_client(monkeypatch, handler)
    result = await retailcrm_provider.validate_credentials({"subdomain": "acme", "api_key": "secret"})
    assert result.external_account_id == "acme:main"
    assert "Main store" in (result.external_account_name or "")
    assert result.config["subdomain"] == "acme"
    assert result.config["site_code"] == "main"


async def test_validator_falls_back_to_subdomain_when_no_sites(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/credentials"):
            return _ok({})
        if request.url.path.endswith("/reference/sites"):
            return _ok({"sites": {}})
        return _ok({})

    _patch_client(monkeypatch, handler)
    result = await retailcrm_provider.validate_credentials({"subdomain": "acme", "api_key": "secret"})
    assert result.external_account_id == "acme:default"
    assert result.external_account_name == "acme"


@pytest.mark.parametrize(
    "credentials",
    [
        {"subdomain": "", "api_key": "k"},
        {"subdomain": "acme", "api_key": ""},
    ],
)
async def test_validator_rejects_missing_fields(monkeypatch, credentials):
    _patch_client(monkeypatch, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await retailcrm_provider.validate_credentials(credentials)


async def test_validator_propagates_auth_error(monkeypatch):
    _patch_client(monkeypatch, lambda r: httpx.Response(401, json={}))
    with pytest.raises(IntegrationAuthError):
        await retailcrm_provider.validate_credentials({"subdomain": "acme", "api_key": "secret"})


async def test_executor_create_order_returns_id(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/orders/create"):
            captured["body"] = request.read().decode()
            return _ok({"id": 5555})
        return _ok({})

    _patch_client(monkeypatch, handler)
    output = await retailcrm_provider.execute_tool(
        _make_context(),
        "retailcrm_create_order",
        {
            "first_name": "Иван",
            "last_name": "Петров",
            "phone": "+79991234567",
            "comment": "Хочет доставку",
        },
    )
    assert "5555" in output
    # Order payload must carry the caller's phone inside the embedded customer.
    # The body is x-www-form-urlencoded so "+" is encoded as "%2B".
    assert "%2B79991234567" in captured["body"]
    assert "site=main" in captured["body"]


@pytest.mark.parametrize(
    "arguments",
    [
        {"phone": "+7999"},  # missing first_name
        {"first_name": "Ivan"},  # missing phone
    ],
)
async def test_executor_create_order_validates_required_fields(monkeypatch, arguments):
    _patch_client(monkeypatch, lambda r: _ok({"id": 1}))
    with pytest.raises(IntegrationConfigError):
        await retailcrm_provider.execute_tool(_make_context(), "retailcrm_create_order", arguments)


async def test_executor_find_customer_returns_full_name(monkeypatch):
    def handler(_request: httpx.Request) -> httpx.Response:
        return _ok({"customers": [{"id": 42, "firstName": "Anna", "lastName": "Karenina"}]})

    _patch_client(monkeypatch, handler)
    output = await retailcrm_provider.execute_tool(
        _make_context(),
        "retailcrm_find_customer",
        {"phone": "+79991234567"},
    )
    assert "Anna" in output
    assert "Karenina" in output
    assert "42" in output


async def test_executor_find_customer_handles_no_match(monkeypatch):
    _patch_client(monkeypatch, lambda r: _ok({"customers": []}))
    output = await retailcrm_provider.execute_tool(
        _make_context(),
        "retailcrm_find_customer",
        {"phone": "+79991234567"},
    )
    assert "не найден" in output.lower()


async def test_executor_find_customer_requires_phone(monkeypatch):
    _patch_client(monkeypatch, lambda r: _ok({"customers": []}))
    with pytest.raises(IntegrationConfigError):
        await retailcrm_provider.execute_tool(_make_context(), "retailcrm_find_customer", {})


async def test_executor_log_call_note_creates_task(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tasks/create"):
            return _ok({"id": 8888})
        return _ok({"customers": []})

    _patch_client(monkeypatch, handler)
    output = await retailcrm_provider.execute_tool(
        _make_context(),
        "retailcrm_log_call_note",
        {"subject": "Звонок", "description": "Запросил прайс", "phone": "+79991234567"},
    )
    assert "8888" in output


async def test_executor_log_call_note_attaches_to_existing_customer(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/customers"):
            return _ok({"customers": [{"id": 7, "firstName": "Anna"}]})
        if request.url.path.endswith("/tasks/create"):
            captured["body"] = request.read().decode()
            return _ok({"id": 99})
        return _ok({})

    _patch_client(monkeypatch, handler)
    await retailcrm_provider.execute_tool(
        _make_context(),
        "retailcrm_log_call_note",
        {"subject": "x", "description": "y", "phone": "+79991234567"},
    )
    # Customer id 7 must end up inside the task payload's customer reference.
    # The body is x-www-form-urlencoded JSON, so `"id":7` becomes `%22id%22%3A7`.
    assert "%22customer%22" in captured["body"]
    assert "%22id%22%3A7" in captured["body"]


@pytest.mark.parametrize(
    "arguments",
    [
        {"subject": "only subject"},
        {"description": "only description"},
    ],
)
async def test_executor_log_call_note_validates_required_fields(monkeypatch, arguments):
    _patch_client(monkeypatch, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await retailcrm_provider.execute_tool(_make_context(), "retailcrm_log_call_note", arguments)


async def test_executor_unknown_tool_raises_config_error(monkeypatch):
    _patch_client(monkeypatch, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await retailcrm_provider.execute_tool(_make_context(), "retailcrm_does_not_exist", {})


async def test_spec_self_registers():
    registry.register(retailcrm_provider.SPEC)
    spec = registry.get(IntegrationProviderEnum.RETAILCRM)
    assert spec.tool_prefix == "retailcrm_"
    assert {t.name for t in spec.tools} == {
        "retailcrm_create_order",
        "retailcrm_find_customer",
        "retailcrm_log_call_note",
    }
