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
from src.integrations.bitrix24 import provider as bitrix24_provider
from src.integrations.bitrix24.client import Bitrix24Client

VALID_WEBHOOK = "https://acme.bitrix24.ru/rest/12/abcdef0123456789/"


def _ok(result) -> httpx.Response:
    return httpx.Response(200, json={"result": result, "time": {"start": 0, "finish": 0}})


def _make_context() -> IntegrationContext:
    return IntegrationContext(
        workspace_id=uuid4(),
        connection_id=uuid4(),
        provider=IntegrationProviderEnum.BITRIX24,
        display_name="Ромашка",
        config={"portal": "acme.bitrix24.ru", "user_id": "12"},
        credentials={"webhook_url": VALID_WEBHOOK},
    )


async def test_validator_returns_connect_result(patch_integration_client):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/user.current.json")
        return _ok({"ID": 12, "NAME": "Иван", "LAST_NAME": "Петров", "TIME_ZONE": "Europe/Moscow"})

    patch_integration_client(Bitrix24Client, handler)
    result = await bitrix24_provider.validate_credentials({"webhook_url": VALID_WEBHOOK})
    assert result.external_account_id == "acme.bitrix24.ru:12"
    assert "Иван Петров" in (result.external_account_name or "")
    assert result.config["portal"] == "acme.bitrix24.ru"
    assert result.config["user_id"] == "12"
    assert result.config["timezone"] == "Europe/Moscow"


async def test_validator_falls_back_to_portal_name_when_user_anonymous(patch_integration_client):
    patch_integration_client(Bitrix24Client, lambda r: _ok({"ID": 1}))
    result = await bitrix24_provider.validate_credentials({"webhook_url": VALID_WEBHOOK})
    assert "acme.bitrix24.ru" in (result.external_account_name or "")


@pytest.mark.parametrize(
    "webhook_url",
    ["", "https://example.com/not-a-rest-url"],
)
async def test_validator_rejects_invalid_url(patch_integration_client, webhook_url):
    patch_integration_client(Bitrix24Client, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await bitrix24_provider.validate_credentials({"webhook_url": webhook_url})


async def test_validator_propagates_auth_error(patch_integration_client):
    patch_integration_client(Bitrix24Client, lambda r: httpx.Response(401, json={}))
    with pytest.raises(IntegrationAuthError):
        await bitrix24_provider.validate_credentials({"webhook_url": VALID_WEBHOOK})


async def test_executor_create_lead_returns_id(patch_integration_client):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/crm.lead.add.json")
        return _ok(5555)

    patch_integration_client(Bitrix24Client, handler)
    output = await bitrix24_provider.execute_tool(
        _make_context(),
        "bitrix24_create_lead",
        {
            "title": "Запрос на услугу",
            "name": "Иван",
            "phone": "+79991234567",
            "comments": "Хочет уточнить цены",
        },
    )
    assert "5555" in output
    assert "Лид" in output


async def test_executor_create_lead_validates_required_fields(patch_integration_client):
    patch_integration_client(Bitrix24Client, lambda r: _ok(1))
    with pytest.raises(IntegrationConfigError):
        await bitrix24_provider.execute_tool(
            _make_context(),
            "bitrix24_create_lead",
            {"title": "X", "name": "Y"},
        )


async def test_executor_create_lead_passes_phones_in_bitrix_format(patch_integration_client):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = request.read().decode()
        return _ok(1)

    patch_integration_client(Bitrix24Client, handler)
    await bitrix24_provider.execute_tool(
        _make_context(),
        "bitrix24_create_lead",
        {"title": "x", "name": "y", "phone": "+79991234567"},
    )
    assert "+79991234567" in captured["body"]
    assert "VALUE_TYPE" in captured["body"]


async def test_executor_find_contact_returns_full_name(patch_integration_client):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/crm.duplicate.findbycomm.json"):
            return _ok({"CONTACT": [42]})
        if request.url.path.endswith("/crm.contact.get.json"):
            return _ok({"ID": "42", "NAME": "Anna", "LAST_NAME": "Karenina"})
        return _ok({})

    patch_integration_client(Bitrix24Client, handler)
    output = await bitrix24_provider.execute_tool(
        _make_context(),
        "bitrix24_find_contact",
        {"phone": "+79991234567"},
    )
    assert "Anna" in output
    assert "Karenina" in output
    assert "42" in output


async def test_executor_find_contact_handles_no_match(patch_integration_client):
    patch_integration_client(Bitrix24Client, lambda r: _ok({}))
    output = await bitrix24_provider.execute_tool(
        _make_context(),
        "bitrix24_find_contact",
        {"phone": "+79991234567"},
    )
    assert "не найден" in output.lower()


async def test_executor_find_contact_requires_phone(patch_integration_client):
    patch_integration_client(Bitrix24Client, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await bitrix24_provider.execute_tool(
            _make_context(),
            "bitrix24_find_contact",
            {},
        )


async def test_executor_log_call_note_creates_activity(patch_integration_client):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/crm.activity.add.json"):
            return _ok(8888)
        return _ok([])

    patch_integration_client(Bitrix24Client, handler)
    output = await bitrix24_provider.execute_tool(
        _make_context(),
        "bitrix24_log_call_note",
        {"subject": "Звонок", "description": "Запросил прайс", "phone": "+79991234567"},
    )
    assert "8888" in output


async def test_executor_log_call_note_attaches_to_existing_contact(patch_integration_client):
    seen_owner: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/crm.duplicate.findbycomm.json"):
            return _ok({"CONTACT": [7]})
        if request.url.path.endswith("/crm.contact.get.json"):
            return _ok({"ID": "7", "NAME": "Anna"})
        if request.url.path.endswith("/crm.activity.add.json"):
            seen_owner["body"] = request.read().decode()
            return _ok(99)
        return _ok({})

    patch_integration_client(Bitrix24Client, handler)
    await bitrix24_provider.execute_tool(
        _make_context(),
        "bitrix24_log_call_note",
        {"subject": "x", "description": "y", "phone": "+79991234567"},
    )
    assert "OWNER_TYPE_ID" in seen_owner["body"]
    assert "OWNER_ID" in seen_owner["body"]


async def test_executor_log_call_note_validates_required_fields(patch_integration_client):
    patch_integration_client(Bitrix24Client, lambda r: _ok(1))
    with pytest.raises(IntegrationConfigError):
        await bitrix24_provider.execute_tool(
            _make_context(),
            "bitrix24_log_call_note",
            {"subject": "only subject"},
        )


async def test_executor_unknown_tool_raises_config_error(patch_integration_client):
    patch_integration_client(Bitrix24Client, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await bitrix24_provider.execute_tool(
            _make_context(),
            "bitrix24_does_not_exist",
            {},
        )


async def test_spec_self_registers():
    registry.register(bitrix24_provider.SPEC)
    spec = registry.get(IntegrationProviderEnum.BITRIX24)
    assert spec.tool_prefix == "bitrix24_"
    assert {t.name for t in spec.tools} == {
        "bitrix24_create_lead",
        "bitrix24_find_contact",
        "bitrix24_log_call_note",
    }
