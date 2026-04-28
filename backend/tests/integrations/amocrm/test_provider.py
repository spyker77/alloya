from uuid import uuid4

import httpx
import pytest

from src.enums.integration import IntegrationProviderEnum
from src.integrations import registry
from src.integrations.amocrm import provider as amocrm_provider
from src.integrations.amocrm.client import AmocrmClient
from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
)


def _ok(payload) -> httpx.Response:
    return httpx.Response(200, json=payload)


def _patch_client(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    real_init = AmocrmClient.__init__

    def _wrapped(self, *args, **kwargs):
        kwargs["transport"] = transport
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(AmocrmClient, "__init__", _wrapped)


def _make_context() -> IntegrationContext:
    return IntegrationContext(
        workspace_id=uuid4(),
        connection_id=uuid4(),
        provider=IntegrationProviderEnum.AMOCRM,
        display_name="Ромашка",
        config={"subdomain": "acme"},
        credentials={"subdomain": "acme", "access_token": "long-token-123"},
    )


async def test_validator_returns_connect_result(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v4/account"
        return _ok(
            {
                "id": 99,
                "name": "Ромашка Продажи",
                "current_user_timezone": "Europe/Moscow",
                "currency": "RUB",
            }
        )

    _patch_client(monkeypatch, handler)
    result = await amocrm_provider.validate_credentials({"subdomain": "acme", "access_token": "tkn"})
    assert result.external_account_id == "99"
    assert result.external_account_name == "Ромашка Продажи"
    assert result.config["subdomain"] == "acme"
    assert result.config["timezone"] == "Europe/Moscow"
    assert result.config["currency"] == "RUB"


@pytest.mark.parametrize(
    "payload",
    [
        {"subdomain": "", "access_token": "t"},
        {"subdomain": "acme", "access_token": ""},
    ],
)
async def test_validator_rejects_missing_fields(monkeypatch, payload):
    _patch_client(monkeypatch, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await amocrm_provider.validate_credentials(payload)


async def test_validator_propagates_auth_error(monkeypatch):
    _patch_client(monkeypatch, lambda r: httpx.Response(401, json={}))
    with pytest.raises(IntegrationAuthError):
        await amocrm_provider.validate_credentials({"subdomain": "acme", "access_token": "tkn"})


async def test_executor_create_lead_returns_id(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v4/leads"
        captured["body"] = request.read().decode()
        return _ok({"_embedded": {"leads": [{"id": 4242}]}})

    _patch_client(monkeypatch, handler)
    output = await amocrm_provider.execute_tool(
        _make_context(),
        "amocrm_create_lead",
        {
            "title": "Запрос на тур",
            "name": "Иван",
            "phone": "+79991234567",
            "price": 50000,
        },
    )
    assert "4242" in output
    assert "amoCRM" in output
    assert "PHONE" in captured["body"]
    assert "+79991234567" in captured["body"]
    assert "50000" in captured["body"]


@pytest.mark.parametrize(
    "args",
    [
        {"title": "x", "name": "y"},
        {"title": "x", "name": "y", "phone": "+79991234567", "price": "not a number"},
    ],
)
async def test_executor_create_lead_validates_input(monkeypatch, args):
    _patch_client(monkeypatch, lambda r: _ok({"_embedded": {"leads": [{"id": 1}]}}))
    with pytest.raises(IntegrationConfigError):
        await amocrm_provider.execute_tool(
            _make_context(),
            "amocrm_create_lead",
            args,
        )


async def test_executor_create_lead_appends_comment_to_title(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = request.read().decode()
        return _ok({"_embedded": {"leads": [{"id": 1}]}})

    _patch_client(monkeypatch, handler)
    await amocrm_provider.execute_tool(
        _make_context(),
        "amocrm_create_lead",
        {
            "title": "Звонок",
            "name": "Иван",
            "phone": "+79991234567",
            "comment": "хочет цены",
        },
    )
    assert "хочет цены" in captured["body"]


async def test_executor_find_contact_returns_match(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v4/contacts"
        return _ok({"_embedded": {"contacts": [{"id": 99, "name": "Анна"}]}})

    _patch_client(monkeypatch, handler)
    output = await amocrm_provider.execute_tool(
        _make_context(),
        "amocrm_find_contact",
        {"query": "+79991234567"},
    )
    assert "Анна" in output
    assert "99" in output


async def test_executor_find_contact_handles_no_match(monkeypatch):
    _patch_client(monkeypatch, lambda r: httpx.Response(204))
    output = await amocrm_provider.execute_tool(
        _make_context(),
        "amocrm_find_contact",
        {"query": "+0"},
    )
    assert "не найден" in output.lower()


async def test_executor_find_contact_requires_query(monkeypatch):
    _patch_client(monkeypatch, lambda r: _ok({"_embedded": {"contacts": []}}))
    with pytest.raises(IntegrationConfigError):
        await amocrm_provider.execute_tool(
            _make_context(),
            "amocrm_find_contact",
            {},
        )


async def test_executor_unknown_tool_raises_config_error(monkeypatch):
    _patch_client(monkeypatch, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await amocrm_provider.execute_tool(
            _make_context(),
            "amocrm_does_not_exist",
            {},
        )


async def test_spec_self_registers():
    registry.register(amocrm_provider.SPEC)
    spec = registry.get(IntegrationProviderEnum.AMOCRM)
    assert spec.tool_prefix == "amocrm_"
    assert {t.name for t in spec.tools} == {
        "amocrm_create_lead",
        "amocrm_find_contact",
    }
