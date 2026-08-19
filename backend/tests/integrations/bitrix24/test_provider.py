from uuid import uuid4

import httpx2
import orjson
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
from src.integrations.bitrix24.tools import LOG_CALL_NOTE

VALID_WEBHOOK = "https://acme.bitrix24.ru/rest/12/abcdef0123456789/"
WEBHOOK_USER_ID = 12
REQUIRED_ACTIVITY_FIELDS = ("OWNER_ID", "OWNER_TYPE_ID", "TYPE_ID", "COMMUNICATIONS", "RESPONSIBLE_ID")


def _ok(result) -> httpx2.Response:
    return httpx2.Response(200, json={"result": result, "time": {"start": 0, "finish": 0}})


def _fields(request: httpx2.Request) -> dict:
    return orjson.loads(request.read().decode())["fields"]


def _assert_activity_contract(fields: dict) -> None:
    for name in REQUIRED_ACTIVITY_FIELDS:
        assert name in fields, f"crm.activity.add is missing required field {name}"
        assert fields[name] is not None, f"crm.activity.add sent null for required field {name}"
    # "The only one communication is allowed for activity of specified type"
    assert isinstance(fields["COMMUNICATIONS"], list)
    assert len(fields["COMMUNICATIONS"]) == 1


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
    def handler(request: httpx2.Request) -> httpx2.Response:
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
    patch_integration_client(Bitrix24Client, lambda r: httpx2.Response(401, json={}))
    with pytest.raises(IntegrationAuthError):
        await bitrix24_provider.validate_credentials({"webhook_url": VALID_WEBHOOK})


async def test_executor_create_lead_returns_id(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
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
    assert output.external_ref == "5555"  # the id rides external_ref; the caller must not hear it
    assert "создана" in output.text
    assert output.wrote is True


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

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["fields"] = _fields(request)
        return _ok(1)

    patch_integration_client(Bitrix24Client, handler)
    await bitrix24_provider.execute_tool(
        _make_context(),
        "bitrix24_create_lead",
        {"title": "x", "name": "y", "phone": "+79991234567"},
    )
    # PHONE is crm_multifield: a list of {VALUE, VALUE_TYPE} entries, not a bare string.
    assert captured["fields"]["PHONE"] == [{"VALUE": "+79991234567", "VALUE_TYPE": "WORK"}]
    assert captured["fields"]["TITLE"] == "x"
    assert captured["fields"]["NAME"] == "y"
    assert captured["fields"]["SOURCE_ID"] == "CALL"


async def test_executor_find_contact_returns_full_name(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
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
    assert "Anna" in output.text
    assert "Karenina" in output.text
    assert "42" in output.text


async def test_executor_find_contact_handles_no_match(patch_integration_client):
    patch_integration_client(Bitrix24Client, lambda r: _ok({}))
    output = await bitrix24_provider.execute_tool(
        _make_context(),
        "bitrix24_find_contact",
        {"phone": "+79991234567"},
    )
    assert "не найден" in output.text.lower()


async def test_executor_find_contact_requires_phone(patch_integration_client):
    patch_integration_client(Bitrix24Client, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await bitrix24_provider.execute_tool(
            _make_context(),
            "bitrix24_find_contact",
            {},
        )


async def test_executor_log_call_note_binds_activity_to_existing_contact(patch_integration_client):
    captured: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/crm.duplicate.findbycomm.json"):
            return _ok({"CONTACT": [275, 2297]})
        if request.url.path.endswith("/crm.contact.get.json"):
            return _ok({"ID": "275", "NAME": "Anna", "LAST_NAME": "Karenina"})
        if request.url.path.endswith("/crm.activity.add.json"):
            captured["fields"] = _fields(request)
            return _ok(8888)
        raise AssertionError(f"unexpected method {request.url.path}")

    patch_integration_client(Bitrix24Client, handler)
    output = await bitrix24_provider.execute_tool(
        _make_context(),
        "bitrix24_log_call_note",
        {"subject": "Звонок", "description": "Запросил прайс", "phone": "+79991234567"},
    )

    fields = captured["fields"]
    _assert_activity_contract(fields)
    assert fields["RESPONSIBLE_ID"] == WEBHOOK_USER_ID
    assert fields["OWNER_TYPE_ID"] == 3
    assert fields["OWNER_ID"] == 275
    assert fields["TYPE_ID"] == 2
    assert fields["COMMUNICATIONS"][0]["VALUE"] == "+79991234567"
    assert fields["COMMUNICATIONS"][0]["ENTITY_ID"] == 275
    assert fields["COMMUNICATIONS"][0]["ENTITY_TYPE_ID"] == 3
    assert output.external_ref == "8888"
    assert output.wrote is True


async def test_executor_log_call_note_writes_nothing_for_an_unknown_caller(patch_integration_client):
    calls: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/crm.duplicate.findbycomm.json"):
            return _ok({})
        raise AssertionError(f"unexpected write to {request.url.path}")

    patch_integration_client(Bitrix24Client, handler)
    output = await bitrix24_provider.execute_tool(
        _make_context(),
        "bitrix24_log_call_note",
        {"subject": "Звонок", "description": "Запросил прайс", "phone": "+79991234567"},
    )

    assert not [path for path in calls if path.endswith(("/crm.lead.add.json", "/crm.activity.add.json"))]
    assert "bitrix24_create_lead" in output.text
    # The distinction that bare prose could not carry: nothing changed in the customer's CRM.
    assert output.wrote is False
    assert output.external_ref is None


async def test_executor_log_call_note_binds_to_an_existing_lead(patch_integration_client):
    captured: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/crm.duplicate.findbycomm.json"):
            captured["lookup"] = orjson.loads(request.read())
            return _ok({"LEAD": [3465]})
        if request.url.path.endswith("/crm.activity.add.json"):
            captured["activity"] = _fields(request)
            return _ok(8888)
        raise AssertionError(f"unexpected method {request.url.path}")

    patch_integration_client(Bitrix24Client, handler)
    await bitrix24_provider.execute_tool(
        _make_context(),
        "bitrix24_log_call_note",
        {"subject": "Звонок", "description": "Запросил прайс", "phone": "+79991234567"},
    )

    assert "entity_type" not in captured["lookup"]  # omitted → searches lead, contact and company
    fields = captured["activity"]
    _assert_activity_contract(fields)
    assert fields["RESPONSIBLE_ID"] == WEBHOOK_USER_ID
    assert fields["OWNER_TYPE_ID"] == 1
    assert fields["OWNER_ID"] == 3465
    assert fields["COMMUNICATIONS"][0]["ENTITY_ID"] == 3465
    assert fields["COMMUNICATIONS"][0]["ENTITY_TYPE_ID"] == 1


async def test_executor_log_call_note_validates_required_fields(patch_integration_client):
    patch_integration_client(Bitrix24Client, lambda r: _ok(1))
    with pytest.raises(IntegrationConfigError):
        await bitrix24_provider.execute_tool(
            _make_context(),
            "bitrix24_log_call_note",
            {"subject": "only subject"},
        )


async def test_executor_log_call_note_requires_phone(patch_integration_client):
    patch_integration_client(Bitrix24Client, lambda r: _ok(1))
    with pytest.raises(IntegrationConfigError):
        await bitrix24_provider.execute_tool(
            _make_context(),
            "bitrix24_log_call_note",
            {"subject": "Звонок", "description": "Запросил прайс"},
        )


async def test_log_call_note_tool_schema_requires_phone():
    assert set(LOG_CALL_NOTE.parameters["required"]) == {"subject", "description", "phone"}


async def test_executor_log_call_note_surfaces_documented_field_error(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/crm.duplicate.findbycomm.json"):
            return _ok({"CONTACT": [275]})
        if request.url.path.endswith("/crm.contact.get.json"):
            return _ok({"ID": "275", "NAME": "Anna"})
        return httpx2.Response(
            400,
            json={"error": "", "error_description": "The field RESPONSIBLE_ID is not defined or invalid"},
        )

    patch_integration_client(Bitrix24Client, handler)
    with pytest.raises(IntegrationConfigError) as exc:
        await bitrix24_provider.execute_tool(
            _make_context(),
            "bitrix24_log_call_note",
            {"subject": "x", "description": "y", "phone": "+79991234567"},
        )
    message = str(exc.value)
    assert "The field RESPONSIBLE_ID is not defined or invalid" in message
    assert "error_description" not in message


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


async def test_a_rejected_connect_names_the_plan_gate_too(patch_integration_client):
    patch_integration_client(Bitrix24Client, lambda r: httpx2.Response(401, json={}))

    with pytest.raises(IntegrationAuthError) as exc_info:
        await bitrix24_provider.validate_credentials({"webhook_url": VALID_WEBHOOK})

    message = str(exc_info.value)
    assert "вебхук" in message.lower()
    assert "Маркетплейс" in message
    assert "платных тарифах" in message
