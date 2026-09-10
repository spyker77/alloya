from uuid import uuid4

import httpx2
import orjson
import pytest

from src.enums.integration import IntegrationProviderEnum
from src.integrations import registry
from src.integrations.amocrm import provider as amocrm_provider
from src.integrations.amocrm.client import AmocrmClient
from src.integrations.amocrm.tools import CREATE_LEAD
from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
)


def _ok(payload) -> httpx2.Response:
    return httpx2.Response(200, json=payload)


def _make_context() -> IntegrationContext:
    return IntegrationContext(
        direction=None,
        workspace_id=uuid4(),
        connection_id=uuid4(),
        provider=IntegrationProviderEnum.AMOCRM,
        display_name="Ромашка",
        config={"subdomain": "acme"},
        credentials={"subdomain": "acme", "access_token": "long-token-123"},
    )


async def test_validator_returns_connect_result(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/v4/account"
        return _ok(
            {
                "id": 99,
                "name": "Ромашка Продажи",
                "current_user_timezone": "Europe/Moscow",
                "currency": "RUB",
            }
        )

    patch_integration_client(AmocrmClient, handler)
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
async def test_validator_rejects_missing_fields(patch_integration_client, payload):
    patch_integration_client(AmocrmClient, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await amocrm_provider.validate_credentials(payload)


async def test_validator_propagates_auth_error(patch_integration_client):
    patch_integration_client(AmocrmClient, lambda r: httpx2.Response(401, json={}))
    with pytest.raises(IntegrationAuthError):
        await amocrm_provider.validate_credentials({"subdomain": "acme", "access_token": "tkn"})


def _complex_created(lead_id: int, contact_id: int | None) -> httpx2.Response:
    return _ok(
        [
            {
                "id": lead_id,
                "contact_id": contact_id,
                "company_id": None,
                "request_id": ["0"],
                "merged": False,
            }
        ]
    )


def _capturing_handler(captured: dict, lead_id: int, contact_id: int | None):
    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["path"] = request.url.path
        captured["body"] = orjson.loads(request.read())
        return _complex_created(lead_id, contact_id)

    return handler


async def test_executor_create_lead_sends_documented_complex_body(patch_integration_client):
    captured: dict = {}

    patch_integration_client(AmocrmClient, _capturing_handler(captured, 4242, 19663157))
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

    assert output.external_ref == "4242"  # the id rides external_ref; the caller must not hear it
    assert "amocrm" not in output.text.lower()  # the CALLER hears this — never name the back-office
    assert output.wrote is True
    assert captured["path"] == "/api/v4/leads/complex"
    body = captured["body"]
    assert isinstance(body, list)
    assert len(body) == 1
    lead = body[0]
    assert lead["name"] == "Запрос на тур"
    assert lead["price"] == 50000
    contacts = lead["_embedded"]["contacts"]
    assert len(contacts) == 1
    contact = contacts[0]
    assert contact["first_name"] == "Иван"
    assert "id" not in contact
    assert contact["custom_fields_values"] == [
        {
            "field_code": "PHONE",
            "values": [{"value": "+79991234567", "enum_code": "WORK"}],
        }
    ]


async def test_executor_create_lead_links_existing_contact_by_id(patch_integration_client):
    captured: dict = {}

    patch_integration_client(AmocrmClient, _capturing_handler(captured, 4243, 99))
    await amocrm_provider.execute_tool(
        _make_context(),
        "amocrm_create_lead",
        {
            "title": "Повторный заказ",
            "name": "Анна",
            "phone": "+79991234567",
            "contact_id": 99,
        },
    )

    lead = captured["body"][0]
    assert lead["_embedded"]["contacts"] == [{"id": 99}]  # documented link form is the id alone


async def test_executor_create_lead_rejects_non_integer_contact_id(patch_integration_client):
    patch_integration_client(AmocrmClient, lambda r: _complex_created(1, None))
    with pytest.raises(IntegrationConfigError, match="contact_id"):
        await amocrm_provider.execute_tool(
            _make_context(),
            "amocrm_create_lead",
            {"title": "x", "name": "y", "phone": "+79991234567", "contact_id": "не число"},
        )


@pytest.mark.parametrize(
    "args",
    [
        {"title": "x", "name": "y"},
        {"title": "x", "name": "y", "phone": "+79991234567", "price": "not a number"},
    ],
)
async def test_executor_create_lead_validates_input(patch_integration_client, args):
    patch_integration_client(AmocrmClient, lambda r: _complex_created(1, None))
    with pytest.raises(IntegrationConfigError):
        await amocrm_provider.execute_tool(
            _make_context(),
            "amocrm_create_lead",
            args,
        )


async def test_executor_create_lead_appends_comment_to_title(patch_integration_client):
    captured: dict = {}

    patch_integration_client(AmocrmClient, _capturing_handler(captured, 1, None))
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

    assert captured["body"][0]["name"] == "Звонок — хочет цены"


def test_create_lead_tool_exposes_optional_contact_id():
    properties = CREATE_LEAD.parameters["properties"]
    assert properties["contact_id"]["type"] == "integer"
    assert "contact_id" not in CREATE_LEAD.parameters["required"]


async def test_executor_find_contact_returns_match(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/v4/contacts"
        return _ok({"_embedded": {"contacts": [{"id": 99, "name": "Анна"}]}})

    patch_integration_client(AmocrmClient, handler)
    output = await amocrm_provider.execute_tool(
        _make_context(),
        "amocrm_find_contact",
        {"query": "+79991234567"},
    )
    assert "Анна" in output.text
    assert "99" in output.text  # a READ hands the id back so the model can chain the next tool


async def test_executor_find_contact_handles_no_match(patch_integration_client):
    patch_integration_client(AmocrmClient, lambda r: httpx2.Response(204))
    output = await amocrm_provider.execute_tool(
        _make_context(),
        "amocrm_find_contact",
        {"query": "+0"},
    )
    assert "не найден" in output.text.lower()


async def test_executor_find_contact_requires_query(patch_integration_client):
    patch_integration_client(AmocrmClient, lambda r: _ok({"_embedded": {"contacts": []}}))
    with pytest.raises(IntegrationConfigError):
        await amocrm_provider.execute_tool(
            _make_context(),
            "amocrm_find_contact",
            {},
        )


async def test_executor_unknown_tool_raises_config_error(patch_integration_client):
    patch_integration_client(AmocrmClient, lambda r: _ok({}))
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
