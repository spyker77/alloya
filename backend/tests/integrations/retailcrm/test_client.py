from collections.abc import Callable

import httpx2
import orjson
import pytest
from tests.integrations.retailcrm._helpers import form_fields, ok

from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationNotFoundError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.retailcrm.client import RetailcrmClient


def make_client(handler: Callable[[httpx2.Request], httpx2.Response]) -> RetailcrmClient:
    return RetailcrmClient(subdomain="acme", api_key="k", transport=httpx2.MockTransport(handler))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"subdomain": "", "api_key": "abc"},
        {"subdomain": "acme", "api_key": ""},
        {"subdomain": "acme.example.com", "api_key": "abc"},
    ],
)
def test_constructor_rejects_invalid_input(kwargs):
    with pytest.raises(IntegrationConfigError):
        RetailcrmClient(**kwargs)


def test_constructor_accepts_bare_subdomain_and_defaults_tld():
    client = RetailcrmClient(subdomain="acme", api_key="k")
    assert client.subdomain == "acme"
    assert client.base_url == "https://acme.retailcrm.ru"


def test_constructor_accepts_full_host_and_extracts_subdomain():
    client = RetailcrmClient(subdomain="acme.retailcrm.pro", api_key="k")
    assert client.subdomain == "acme"
    assert client.base_url == "https://acme.retailcrm.pro"


async def test_get_credentials_calls_the_unversioned_route():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        return ok({"scopes": ["customer_read"], "siteAccess": "access_full"})

    creds = await make_client(handler).get_credentials()
    assert seen["path"] == "/api/credentials"
    assert seen["params"]["apiKey"] == "k"
    assert creds["scopes"] == ["customer_read"]


async def test_get_credentials_raises_on_success_false():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"success": False, "errorMsg": "bad key"})

    with pytest.raises(IntegrationConfigError):
        await make_client(handler).get_credentials()


async def test_list_sites_unwraps_sites_dict():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["path"] = request.url.path
        return ok(
            {
                "sites": {
                    "main": {"code": "main", "name": "Main store"},
                    "extra": {"code": "extra", "name": "Extra store"},
                }
            }
        )

    sites = await make_client(handler).list_sites()
    assert seen["path"] == "/api/v5/reference/sites"
    assert {s["code"] for s in sites} == {"main", "extra"}


async def test_find_customer_sends_a_legal_pagination_limit():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        return ok({"customers": [], "pagination": {"limit": 20, "totalCount": 0}})

    await make_client(handler).find_customer_by_phone("+79991234567", "main")
    assert seen["path"] == "/api/v5/customers"
    assert seen["params"]["filter[name]"] == "+79991234567"
    # PaginationFilter.limit is required and enumerated as 20 | 50 | 100 — 1 is a 400.
    assert seen["params"]["limit"] == "20"


async def test_find_customer_ignores_a_fuzzy_hit_that_does_not_own_the_number():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        # filter[name] searches ФИО *or* phone, so a name collision comes back looking like a hit.
        return ok({"customers": [{"id": 1, "firstName": "Анна", "phones": [{"number": "+79995550000"}]}]})

    assert await make_client(handler).find_customer_by_phone("+79991234567", "main") is None


async def test_find_customer_picks_the_row_that_owns_the_number():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return ok(
            {
                "customers": [
                    {"id": 1, "firstName": "Анна", "phones": [{"number": "+79995550000"}]},
                    {"id": 2, "firstName": "Иван", "phones": [{"number": "8 (999) 123-45-67"}]},
                ]
            }
        )

    customer = await make_client(handler).find_customer_by_phone("+79991234567", "main")
    assert customer is not None
    assert customer["id"] == 2


async def test_find_customer_returns_none_for_empty_result():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return ok({"customers": []})

    assert await make_client(handler).find_customer_by_phone("+79991234567", "main") is None


async def test_list_manager_users_filters_to_active_managers():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        return ok({"users": [{"id": 12, "firstName": "Пётр", "isManager": True, "active": True}, "junk"]})

    users = await make_client(handler).list_manager_users()
    assert seen["path"] == "/api/v5/users"
    assert seen["params"]["filter[isManager]"] == "1"
    assert seen["params"]["filter[active]"] == "1"
    assert seen["params"]["limit"] == "20"
    assert [u["id"] for u in users] == [12]


async def test_create_order_posts_form_encoded_json_under_order():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["fields"] = form_fields(request)
        return ok({"id": 8888})

    order_id = await make_client(handler).create_order({"firstName": "Анна", "phone": "+79991234567"}, site="main")
    assert order_id == 8888
    assert seen["method"] == "POST"
    assert seen["path"] == "/api/v5/orders/create"
    assert seen["fields"]["site"] == "main"
    assert orjson.loads(seen["fields"]["order"]) == {"firstName": "Анна", "phone": "+79991234567"}


async def test_create_customer_task_posts_form_encoded_json_under_task():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["path"] = request.url.path
        seen["fields"] = form_fields(request)
        return ok({"id": 17})

    task_id = await make_client(handler).create_customer_task({"text": "note", "performerId": 12})
    assert task_id == 17
    assert seen["path"] == "/api/v5/tasks/create"
    assert orjson.loads(seen["fields"]["task"]) == {"text": "note", "performerId": 12}


@pytest.mark.parametrize(
    "status,expected_exc",
    [
        (401, IntegrationAuthError),
        (403, IntegrationAuthError),
        (404, IntegrationNotFoundError),
        (503, IntegrationRateLimitError),
        (400, IntegrationConfigError),
        (500, IntegrationTransientError),
    ],
)
async def test_http_error_mapping(status, expected_exc):
    with pytest.raises(expected_exc):
        await make_client(lambda _r: httpx2.Response(status, json={})).get_credentials()
