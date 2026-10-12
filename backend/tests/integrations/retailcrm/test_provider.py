from typing import Any
from uuid import uuid4

import httpx2
import orjson
import pytest

from src.enums.integration import IntegrationProviderEnum
from src.integrations import registry
from src.integrations.base import IntegrationAuthError, IntegrationConfigError, IntegrationContext
from src.integrations.retailcrm import provider as retailcrm_provider
from src.integrations.retailcrm.client import RetailcrmClient
from src.integrations.retailcrm.tools import CREATE_ORDER, LOG_CALL_NOTE
from tests.integrations.retailcrm._helpers import form_fields, ok, router

ALL_SCOPES = ["customer_read", "order_read", "order_write", "task_write", "reference_read", "user_read"]
TOOL_SCOPES = ["customer_read", "order_read", "order_write", "task_write"]
CALLER_PHONE = "+79991234567"


def credentials(scopes: list[str] | None):
    def respond(_request: httpx2.Request) -> httpx2.Response:
        payload: dict[str, Any] = {"siteAccess": "access_full"}
        if scopes is not None:
            payload["scopes"] = scopes
        return ok(payload)

    return respond


def sites_main(_request: httpx2.Request) -> httpx2.Response:
    return ok({"sites": {"main": {"code": "main", "name": "Main store"}}})


def managers(user_id: int):
    def respond(_request: httpx2.Request) -> httpx2.Response:
        return ok({"users": [{"id": user_id, "firstName": "Пётр", "isManager": True, "active": True}]})

    return respond


def statuses(_request: httpx2.Request) -> httpx2.Response:
    return ok({"statuses": {"assembling": {"name": "Комплектуется", "active": True}}})


def make_context(config: dict | None = None) -> IntegrationContext:
    return IntegrationContext(
        direction=None,
        workspace_id=uuid4(),
        connection_id=uuid4(),
        provider=IntegrationProviderEnum.RETAILCRM,
        display_name="Ромашка",
        config=config if config is not None else {"subdomain": "acme", "site_code": "main", "performer_id": 12},
        credentials={"subdomain": "acme", "api_key": "secret"},
    )


async def test_validator_calls_the_unversioned_credentials_route(patch_integration_client):
    seen: dict = {}

    def creds(request: httpx2.Request) -> httpx2.Response:
        seen["path"] = request.url.path
        return ok({"scopes": ALL_SCOPES, "siteAccess": "access_full"})

    patch_integration_client(
        RetailcrmClient,
        router(
            {
                "/credentials": creds,
                "/reference/sites": sites_main,
                "/users": managers(12),
                "/reference/statuses": statuses,
            }
        ),
    )
    await retailcrm_provider.validate_credentials({"subdomain": "acme", "api_key": "secret"})
    assert seen["path"] == "/api/credentials"


async def test_validator_returns_connect_result_with_site_and_performer(patch_integration_client):
    seen: dict = {}

    def users(request: httpx2.Request) -> httpx2.Response:
        seen["params"] = dict(request.url.params)
        return managers(12)(request)

    patch_integration_client(
        RetailcrmClient,
        router(
            {
                "/credentials": credentials(ALL_SCOPES),
                "/reference/sites": sites_main,
                "/users": users,
                "/reference/statuses": statuses,
            }
        ),
    )
    result = await retailcrm_provider.validate_credentials({"subdomain": "acme", "api_key": "secret"})
    assert result.external_account_id == "acme:main"
    assert result.external_account_name == "Main store"
    assert result.config["subdomain"] == "acme"
    assert result.config["site_code"] == "main"
    assert result.config["performer_id"] == 12
    assert seen["params"]["filter[isManager]"] == "1"
    assert seen["params"]["filter[active]"] == "1"
    assert seen["params"]["limit"] == "20"


@pytest.mark.parametrize("missing", ["customer_read", "order_read", "order_write", "task_write"])
async def test_validator_rejects_a_key_missing_a_scope_our_tools_need(patch_integration_client, missing):
    granted = [s for s in ALL_SCOPES if s != missing]
    patch_integration_client(
        RetailcrmClient,
        router(
            {
                "/credentials": credentials(granted),
                "/reference/sites": sites_main,
                "/users": managers(12),
                "/reference/statuses": statuses,
            }
        ),
    )
    with pytest.raises(IntegrationAuthError) as exc:
        await retailcrm_provider.validate_credentials({"subdomain": "acme", "api_key": "secret"})
    assert missing in str(exc.value)


async def test_validator_refuses_a_key_without_setup_scopes(patch_integration_client):
    patch_integration_client(RetailcrmClient, router({"/credentials": credentials(TOOL_SCOPES)}))
    with pytest.raises(IntegrationAuthError):
        await retailcrm_provider.validate_credentials({"subdomain": "acme", "api_key": "secret"})


async def test_validator_refuses_unpopulated_scopes(patch_integration_client):
    patch_integration_client(
        RetailcrmClient,
        router(
            {
                "/credentials": credentials(None),
                "/reference/sites": sites_main,
                "/users": managers(12),
                "/reference/statuses": statuses,
            }
        ),
    )
    with pytest.raises(IntegrationAuthError):
        await retailcrm_provider.validate_credentials({"subdomain": "acme", "api_key": "secret"})


async def test_validator_refuses_inaccessible_setup_endpoints(patch_integration_client):
    def refuse(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(403, json={"success": False, "errorMsg": "Access denied"})

    patch_integration_client(
        RetailcrmClient,
        router(
            {
                "/credentials": credentials(ALL_SCOPES),
                "/reference/sites": refuse,
                "/users": refuse,
                "/reference/statuses": refuse,
            }
        ),
    )
    with pytest.raises(IntegrationAuthError):
        await retailcrm_provider.validate_credentials({"subdomain": "acme", "api_key": "secret"})


@pytest.mark.parametrize(
    "creds",
    [
        {"subdomain": "", "api_key": "k"},
        {"subdomain": "acme", "api_key": ""},
    ],
)
async def test_validator_rejects_missing_fields(patch_integration_client, creds):
    patch_integration_client(RetailcrmClient, router({"/credentials": credentials(ALL_SCOPES)}))
    with pytest.raises(IntegrationConfigError):
        await retailcrm_provider.validate_credentials(creds)


async def test_validator_propagates_auth_error(patch_integration_client):
    patch_integration_client(RetailcrmClient, router({"/credentials": lambda _r: httpx2.Response(401, json={})}))
    with pytest.raises(IntegrationAuthError):
        await retailcrm_provider.validate_credentials({"subdomain": "acme", "api_key": "secret"})


async def test_create_order_omits_the_undefined_customer_block(patch_integration_client):
    seen: dict = {}

    def orders(request: httpx2.Request) -> httpx2.Response:
        seen["fields"] = form_fields(request)
        return ok({"id": 5555})

    patch_integration_client(RetailcrmClient, router({"/orders/create": orders}))
    output = await retailcrm_provider.execute_tool(
        make_context(),
        "retailcrm_create_order",
        {
            "first_name": "Иван",
            "last_name": "Петров",
            "phone": CALLER_PHONE,
            "email": "ivan@example.com",
            "comment": "Хочет доставку",
        },
    )
    order = orjson.loads(seen["fields"]["order"])
    assert order == {
        "firstName": "Иван",
        "lastName": "Петров",
        "phone": CALLER_PHONE,
        "email": "ivan@example.com",
        "customerComment": "Хочет доставку",
    }
    assert seen["fields"]["site"] == "main"
    assert output.external_ref == "5555"


@pytest.mark.parametrize("customer_id", [7, "7"])
async def test_create_order_links_an_existing_customer_by_id(patch_integration_client, customer_id):
    seen: dict = {}

    def orders(request: httpx2.Request) -> httpx2.Response:
        seen["fields"] = form_fields(request)
        return ok({"id": 5555})

    patch_integration_client(RetailcrmClient, router({"/orders/create": orders}))
    await retailcrm_provider.execute_tool(
        make_context(),
        "retailcrm_create_order",
        {"first_name": "Иван", "phone": CALLER_PHONE, "customer_id": customer_id},
    )
    order = orjson.loads(seen["fields"]["order"])
    assert order["customer"] == {"id": 7}


async def test_create_order_rejects_a_non_numeric_customer_id(patch_integration_client):
    patch_integration_client(RetailcrmClient, router({"/orders/create": lambda _r: ok({"id": 1})}))
    with pytest.raises(IntegrationConfigError):
        await retailcrm_provider.execute_tool(
            make_context(),
            "retailcrm_create_order",
            {"first_name": "Иван", "phone": CALLER_PHONE, "customer_id": "клиент Анна"},
        )


def test_create_order_tool_exposes_customer_id():
    properties = CREATE_ORDER.parameters["properties"]
    assert properties["customer_id"]["type"] == "integer"
    assert "customer_id" not in CREATE_ORDER.parameters["required"]


@pytest.mark.parametrize(
    "arguments",
    [
        {"phone": CALLER_PHONE},
        {"first_name": "Иван"},
    ],
)
async def test_create_order_validates_required_fields(patch_integration_client, arguments):
    patch_integration_client(RetailcrmClient, router({"/orders/create": lambda _r: ok({"id": 1})}))
    with pytest.raises(IntegrationConfigError):
        await retailcrm_provider.execute_tool(make_context(), "retailcrm_create_order", arguments)


async def test_find_customer_reports_the_owner_of_the_number(patch_integration_client):
    def customers(_request: httpx2.Request) -> httpx2.Response:
        return ok(
            {
                "customers": [
                    {"id": 42, "firstName": "Anna", "lastName": "Karenina", "phones": [{"number": "89991234567"}]}
                ]
            }
        )

    patch_integration_client(RetailcrmClient, router({"/customers": customers}))
    output = await retailcrm_provider.execute_tool(
        make_context(),
        "retailcrm_find_customer",
        {"phone": CALLER_PHONE},
    )
    assert "Anna" in output.text
    assert "Karenina" in output.text
    assert "42" in output.text


async def test_find_customer_rejects_a_name_only_fuzzy_hit(patch_integration_client):
    def customers(_request: httpx2.Request) -> httpx2.Response:
        return ok({"customers": [{"id": 42, "firstName": "Anna", "phones": [{"number": "+79990000000"}]}]})

    patch_integration_client(RetailcrmClient, router({"/customers": customers}))
    output = await retailcrm_provider.execute_tool(
        make_context(),
        "retailcrm_find_customer",
        {"phone": CALLER_PHONE},
    )
    assert "не найден" in output.text.lower()


async def test_find_customer_requires_phone(patch_integration_client):
    patch_integration_client(RetailcrmClient, router({"/customers": lambda _r: ok({"customers": []})}))
    with pytest.raises(IntegrationConfigError):
        await retailcrm_provider.execute_tool(make_context(), "retailcrm_find_customer", {})


async def test_log_call_note_keeps_text_within_the_documented_limit(patch_integration_client):
    long_notes = ("Спрашивал про доставку и сроки. " * 40).strip()
    seen: dict = {}

    def tasks(request: httpx2.Request) -> httpx2.Response:
        seen["fields"] = form_fields(request)
        return ok({"id": 8888})

    patch_integration_client(
        RetailcrmClient,
        router({"/customers": lambda _r: ok({"customers": []}), "/tasks/create": tasks}),
    )
    output = await retailcrm_provider.execute_tool(
        make_context(),
        "retailcrm_log_call_note",
        {"subject": "Запрос по доставке", "description": long_notes, "phone": CALLER_PHONE},
    )
    task = orjson.loads(seen["fields"]["task"])
    assert len(task["text"]) <= 255
    assert task["text"] == "Запрос по доставке"
    assert task["commentary"] == long_notes
    assert output.external_ref == "8888"
    assert output.wrote is True


async def test_log_call_note_assigns_the_configured_performer(patch_integration_client):
    seen: dict = {}

    def tasks(request: httpx2.Request) -> httpx2.Response:
        seen["fields"] = form_fields(request)
        return ok({"id": 8888})

    patch_integration_client(
        RetailcrmClient,
        router({"/customers": lambda _r: ok({"customers": []}), "/tasks/create": tasks}),
    )
    await retailcrm_provider.execute_tool(
        make_context(),
        "retailcrm_log_call_note",
        {"subject": "Звонок", "description": "Запросил прайс", "phone": CALLER_PHONE},
    )
    task = orjson.loads(seen["fields"]["task"])
    assert task["performerId"] == 12
    assert task["phone"] == CALLER_PHONE


async def test_log_call_note_refuses_when_assignee_is_unresolved(patch_integration_client):
    seen: dict = {}

    def tasks(request: httpx2.Request) -> httpx2.Response:
        seen["fields"] = form_fields(request)
        return ok({"id": 8888})

    patch_integration_client(RetailcrmClient, router({"/tasks/create": tasks}))
    with pytest.raises(IntegrationConfigError):
        await retailcrm_provider.execute_tool(
            make_context({"subdomain": "acme", "site_code": "main"}),
            "retailcrm_log_call_note",
            {"subject": "Звонок", "description": "Запросил прайс"},
        )
    assert seen == {}


async def test_log_call_note_attaches_the_customer_that_owns_the_number(patch_integration_client):
    seen: dict = {}

    def customers(_request: httpx2.Request) -> httpx2.Response:
        return ok(
            {
                "customers": [
                    {"id": 3, "firstName": "Анна", "phones": [{"number": "+79990000000"}]},
                    {"id": 7, "firstName": "Иван", "phones": [{"number": "8 999 123-45-67"}]},
                ]
            }
        )

    def tasks(request: httpx2.Request) -> httpx2.Response:
        seen["fields"] = form_fields(request)
        return ok({"id": 99})

    patch_integration_client(RetailcrmClient, router({"/customers": customers, "/tasks/create": tasks}))
    await retailcrm_provider.execute_tool(
        make_context(),
        "retailcrm_log_call_note",
        {"subject": "x", "description": "y", "phone": CALLER_PHONE},
    )
    task = orjson.loads(seen["fields"]["task"])
    assert task["customer"] == {"id": 7}


@pytest.mark.parametrize("lookup_refused", [True, False], ids=["refused", "no-match"])
async def test_log_call_note_survives_a_refused_customer_lookup(patch_integration_client, lookup_refused):
    seen: dict = {}

    def tasks(request: httpx2.Request) -> httpx2.Response:
        seen["fields"] = form_fields(request)
        return ok({"id": 99})

    patch_integration_client(
        RetailcrmClient,
        router(
            {
                "/customers": lambda _r: (
                    httpx2.Response(400, json={"success": False, "errorMsg": "limit invalid"})
                    if lookup_refused
                    else ok({"customers": []})
                ),
                "/tasks/create": tasks,
            }
        ),
    )
    output = await retailcrm_provider.execute_tool(
        make_context(),
        "retailcrm_log_call_note",
        {"subject": "x", "description": "y", "phone": CALLER_PHONE},
    )
    task = orjson.loads(seen["fields"]["task"])
    assert "customer" not in task
    assert task["phone"] == CALLER_PHONE
    assert output.external_ref == "99"
    assert output.wrote is True
    assert "без связи с карточкой покупателя" in LOG_CALL_NOTE.parameters["properties"]["phone"]["description"]


@pytest.mark.parametrize(
    "arguments",
    [
        {"subject": "only subject"},
        {"description": "only description"},
    ],
)
async def test_log_call_note_validates_required_fields(patch_integration_client, arguments):
    patch_integration_client(RetailcrmClient, router({"/tasks/create": lambda _r: ok({"id": 1})}))
    with pytest.raises(IntegrationConfigError):
        await retailcrm_provider.execute_tool(make_context(), "retailcrm_log_call_note", arguments)


async def test_executor_unknown_tool_raises_config_error(patch_integration_client):
    patch_integration_client(RetailcrmClient, router({}))
    with pytest.raises(IntegrationConfigError):
        await retailcrm_provider.execute_tool(make_context(), "retailcrm_does_not_exist", {})


async def test_spec_self_registers():
    registry.register(retailcrm_provider.SPEC)
    spec = registry.get(IntegrationProviderEnum.RETAILCRM)
    assert spec.tool_prefix == "retailcrm_"
    assert {t.name for t in spec.tools} == {
        "retailcrm_create_order",
        "retailcrm_find_customer",
        "retailcrm_log_call_note",
        "retailcrm_order_status",
    }


ORDER_CONTEXT = {"subdomain": "acme", "site_code": "main", "status_names": {"assembling": "Комплектуется"}}


async def test_order_status_by_number_translates_the_status_code(patch_integration_client):
    seen: dict = {}

    def orders(request: httpx2.Request) -> httpx2.Response:
        seen["params"] = dict(request.url.params)
        return ok(
            {
                "orders": [
                    {
                        "number": "12345",
                        "status": "assembling",
                        "phone": "+79991234567",
                        "delivery": {"date": "2026-05-03"},
                    }
                ]
            }
        )

    patch_integration_client(RetailcrmClient, router({"/orders": orders}))
    output = await retailcrm_provider.execute_tool(
        make_context(ORDER_CONTEXT),
        "retailcrm_order_status",
        {
            "order_number": "12345",
            "phone": "+79991234567",
        },
    )

    assert seen["params"]["filter[numbers][]"] == "12345"
    assert seen["params"]["limit"] == "20"
    assert "Комплектуется" in output.text
    assert "assembling" not in output.text
    assert "2026-05-03" in output.text
    assert output.wrote is False


async def test_order_status_does_not_read_out_someone_elses_order(patch_integration_client):
    def orders(_request: httpx2.Request) -> httpx2.Response:
        return ok({"orders": [{"number": "12345", "status": "assembling", "phone": "+79990000000"}]})

    patch_integration_client(RetailcrmClient, router({"/orders": orders}))
    output = await retailcrm_provider.execute_tool(
        make_context(ORDER_CONTEXT),
        "retailcrm_order_status",
        {
            "order_number": "12345",
            "phone": "+79991234567",
        },
    )

    assert "не найден" in output.text


async def test_order_status_by_phone_goes_through_the_customer(patch_integration_client):
    seen: dict = {}

    def customers(request: httpx2.Request) -> httpx2.Response:
        return ok({"customers": [{"id": 42, "firstName": "Анна", "phones": [{"number": "+79991234567"}]}]})

    def orders(request: httpx2.Request) -> httpx2.Response:
        seen["params"] = dict(request.url.params)
        return ok({"orders": [{"number": "777", "status": "assembling", "createdAt": "2026-05-01 10:00:00"}]})

    patch_integration_client(RetailcrmClient, router({"/customers": customers, "/orders": orders}))
    output = await retailcrm_provider.execute_tool(
        make_context(ORDER_CONTEXT),
        "retailcrm_order_status",
        {"phone": "+79991234567"},
    )

    assert seen["params"]["filter[customerId]"] == "42"
    assert "777" in output.text
