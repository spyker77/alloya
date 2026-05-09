import json

import httpx
import pytest

from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationNotFoundError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.iiko.client import IikoCloudClient
from src.integrations.token_cache import invalidate_cached_token


def _http_status(status: int, body: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json=body or {})


def _token_handler(extra: dict | None = None):

    extra = extra or {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return httpx.Response(200, json={"correlationId": "x", "token": "minted-token"})
        for path_suffix, response in extra.items():
            if request.url.path.endswith(path_suffix):
                return response
        return httpx.Response(404, json={})

    return handler


def test_constructor_rejects_blank_login():
    with pytest.raises(IntegrationConfigError):
        IikoCloudClient(api_login="")


def test_constructor_strips_whitespace_from_login():
    client = IikoCloudClient(api_login="  abc  ")
    # We don't expose the login, but the strip means it isn't blank-rejected.
    assert client.access_token is None


def test_default_base_url():
    client = IikoCloudClient(api_login="abc")
    assert client.base_url == "https://api-ru.iiko.services/api/1"


async def test_access_token_is_minted_lazily_and_cached():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/access_token"):
            return httpx.Response(200, json={"token": "tok-1"})
        if request.url.path.endswith("/organizations"):
            return httpx.Response(200, json={"organizations": [{"id": "org-1", "name": "Cafe"}]})
        return httpx.Response(404)

    client = IikoCloudClient(api_login="login", transport=httpx.MockTransport(handler))
    await client.list_organizations()
    await client.list_organizations()

    # /access_token should have been hit exactly once across two list calls.
    token_hits = [c for c in calls if c.endswith("/access_token")]
    assert len(token_hits) == 1
    assert client.access_token == "tok-1"


async def test_access_token_is_shared_across_client_instances(redis_client):
    # A fresh client instance reads the cached token from Redis instead of re-minting.
    await invalidate_cached_token("iiko", "login-shared")

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/access_token"):
            return httpx.Response(200, json={"token": "shared-tok"})
        return httpx.Response(200, json={"organizations": []})

    transport = httpx.MockTransport(handler)
    client_a = IikoCloudClient(api_login="login-shared", transport=transport)
    await client_a.list_organizations()

    client_b = IikoCloudClient(api_login="login-shared", transport=transport)
    await client_b.list_organizations()

    token_hits = [c for c in calls if c.endswith("/access_token")]
    assert len(token_hits) == 1, "Second client should reuse Redis-cached token"
    assert client_b.access_token == "shared-tok"


async def test_access_token_missing_token_field_raises_auth_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"correlationId": "x"})

    client = IikoCloudClient(api_login="login", transport=httpx.MockTransport(handler))
    with pytest.raises(IntegrationAuthError):
        await client.list_organizations()


async def test_request_sends_bearer_token_header():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return httpx.Response(200, json={"token": "abc-token"})
        seen["auth"] = request.headers.get("authorization")
        seen["content_type"] = request.headers.get("content-type")
        return httpx.Response(200, json={"organizations": []})

    client = IikoCloudClient(api_login="login", transport=httpx.MockTransport(handler))
    await client.list_organizations()
    assert seen["auth"] == "Bearer abc-token"
    assert seen["content_type"] == "application/json"


async def test_list_organizations_unwraps_payload():
    handler = _token_handler(
        {
            "/organizations": httpx.Response(
                200,
                json={
                    "organizations": [
                        {"id": "org-1", "name": "Cafe Pushkin"},
                        {"id": "org-2", "name": "Cafe Margarita"},
                    ]
                },
            )
        }
    )
    client = IikoCloudClient(api_login="login", transport=httpx.MockTransport(handler))
    organizations = await client.list_organizations()
    assert [o["id"] for o in organizations] == ["org-1", "org-2"]


async def test_find_customer_returns_none_when_response_lacks_id():
    handler = _token_handler({"/loyalty/iiko/customer/info": httpx.Response(200, json={})})
    client = IikoCloudClient(api_login="login", transport=httpx.MockTransport(handler))
    result = await client.find_customer_by_phone("org-1", "+79991234567")
    assert result is None


async def test_find_customer_returns_dict_when_id_present():
    handler = _token_handler({"/loyalty/iiko/customer/info": httpx.Response(200, json={"id": "c-42", "name": "Анна"})})
    client = IikoCloudClient(api_login="login", transport=httpx.MockTransport(handler))
    result = await client.find_customer_by_phone("org-1", "+79991234567")
    assert result is not None
    assert result["id"] == "c-42"
    assert result["name"] == "Анна"


async def test_create_or_update_customer_returns_id():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return httpx.Response(200, json={"token": "t"})
        if request.url.path.endswith("/loyalty/iiko/customer/create_or_update"):
            captured["body"] = request.read().decode()
            return httpx.Response(200, json={"id": "guest-99"})
        return httpx.Response(404)

    client = IikoCloudClient(api_login="login", transport=httpx.MockTransport(handler))
    customer_id = await client.create_or_update_customer("org-1", phone="+79991234567", name="Анна", surname="K")
    assert customer_id == "guest-99"
    # Fields are flat at the top level — iiko's schema does not use a customer:{} wrapper.
    body = json.loads(captured["body"])
    assert body["organizationId"] == "org-1"
    assert body["phone"] == "+79991234567"
    assert body["name"] == "Анна"
    assert body["surName"] == "K"
    assert "customer" not in body


async def test_auth_error_clears_cached_token():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return httpx.Response(200, json={"token": "tok-1"})
        return httpx.Response(401, json={})

    client = IikoCloudClient(api_login="login", transport=httpx.MockTransport(handler))
    with pytest.raises(IntegrationAuthError):
        await client.list_organizations()
    # 401 should invalidate the cached token so the next call re-mints.
    assert client.access_token is None


@pytest.mark.parametrize(
    "status,expected_exc",
    [
        (401, IntegrationAuthError),
        (403, IntegrationAuthError),
        (404, IntegrationNotFoundError),
        (429, IntegrationRateLimitError),
        (400, IntegrationConfigError),
        (500, IntegrationTransientError),
    ],
)
async def test_http_error_mapping(status, expected_exc):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return httpx.Response(200, json={"token": "tok"})
        return _http_status(status)

    client = IikoCloudClient(api_login="login", transport=httpx.MockTransport(handler))
    with pytest.raises(expected_exc):
        await client.list_organizations()


async def test_network_failure_raises_transient_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    client = IikoCloudClient(api_login="login", transport=httpx.MockTransport(handler))
    with pytest.raises(IntegrationTransientError):
        await client.list_organizations()


async def test_rate_limit_parses_retry_after_header():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_token"):
            return httpx.Response(200, json={"token": "tok"})
        return httpx.Response(429, json={}, headers={"Retry-After": "42"})

    client = IikoCloudClient(api_login="login", transport=httpx.MockTransport(handler))
    with pytest.raises(IntegrationRateLimitError) as exc_info:
        await client.list_organizations()
    assert exc_info.value.retry_after_seconds == 42
