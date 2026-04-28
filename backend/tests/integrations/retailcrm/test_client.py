import httpx
import pytest

from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationNotFoundError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.retailcrm.client import RetailcrmClient


def _ok(payload: dict) -> httpx.Response:
    return httpx.Response(200, json={"success": True, **payload})


def _http_status(status: int, body: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json=body or {})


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
    assert client.base_url == "https://acme.retailcrm.ru/api/v5"


def test_constructor_accepts_full_host_and_extracts_subdomain():
    client = RetailcrmClient(subdomain="acme.retailcrm.pro", api_key="k")
    assert client.subdomain == "acme"
    assert client.base_url == "https://acme.retailcrm.pro/api/v5"


async def test_request_sends_api_key_as_query_param():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["params"] = dict(request.url.params)
        seen["path"] = request.url.path
        return _ok({"credentials": ["/api/v5/orders/create"]})

    client = RetailcrmClient(
        subdomain="acme",
        api_key="my-key",
        transport=httpx.MockTransport(handler),
    )
    await client.get_credentials()
    assert seen["path"].endswith("/api/v5/credentials")
    assert seen["params"]["apiKey"] == "my-key"


async def test_get_credentials_raises_on_success_false():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": False, "errorMsg": "bad key"})

    client = RetailcrmClient(subdomain="acme", api_key="k", transport=httpx.MockTransport(handler))
    with pytest.raises(IntegrationConfigError):
        await client.get_credentials()


async def test_list_sites_unwraps_sites_dict():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "success": True,
                "sites": {
                    "main": {"code": "main", "name": "Main store"},
                    "extra": {"code": "extra", "name": "Extra store"},
                },
            },
        )

    client = RetailcrmClient(subdomain="acme", api_key="k", transport=httpx.MockTransport(handler))
    sites = await client.list_sites()
    assert {s["code"] for s in sites} == {"main", "extra"}


async def test_find_customer_by_phone_returns_first():
    def handler(request: httpx.Request) -> httpx.Response:
        assert "filter[name]" in request.url.params
        return httpx.Response(
            200,
            json={"success": True, "customers": [{"id": 42, "firstName": "Anna"}]},
        )

    client = RetailcrmClient(subdomain="acme", api_key="k", transport=httpx.MockTransport(handler))
    customer = await client.find_customer_by_phone("+79991234567")
    assert customer is not None
    assert customer["id"] == 42


async def test_find_customer_by_phone_returns_none_for_empty():
    client = RetailcrmClient(
        subdomain="acme",
        api_key="k",
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"success": True, "customers": []})),
    )
    assert await client.find_customer_by_phone("+0") is None


async def test_create_order_returns_int_id():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["body"] = request.read().decode()
        return httpx.Response(200, json={"success": True, "id": 8888})

    client = RetailcrmClient(subdomain="acme", api_key="k", transport=httpx.MockTransport(handler))
    order_id = await client.create_order({"firstName": "Anna", "phone": "+7999"}, site="main")
    assert order_id == 8888
    assert captured["method"] == "POST"
    assert captured["path"].endswith("/api/v5/orders/create")
    # retailCRM expects the order JSON wrapped inside a form field named "order".
    assert "order=" in captured["body"]
    assert "site=main" in captured["body"]


async def test_create_customer_task_returns_int_id():
    client = RetailcrmClient(
        subdomain="acme",
        api_key="k",
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"success": True, "id": 17})),
    )
    task_id = await client.create_customer_task({"text": "note"})
    assert task_id == 17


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
    client = RetailcrmClient(
        subdomain="acme",
        api_key="k",
        transport=httpx.MockTransport(lambda r: _http_status(status)),
    )
    with pytest.raises(expected_exc):
        await client.get_credentials()
