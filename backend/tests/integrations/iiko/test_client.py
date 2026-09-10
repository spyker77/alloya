import asyncio

import httpx2
import orjson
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

CUSTOMER_INFO_PATH = "/loyalty/iiko/customer/info"
CREATE_OR_UPDATE_PATH = "/loyalty/iiko/customer/create_or_update"


def _error_response(status: int) -> httpx2.Response:
    return httpx2.Response(
        status,
        json={"correlationId": "3fa85f64-5717-4562-b3fc-2c963f66afa6", "errorDescription": "rejected", "error": None},
    )


def _token_handler(extra: dict | None = None):

    extra = extra or {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return httpx2.Response(200, json={"correlationId": "x", "token": "minted-token"})
        for path_suffix, response in extra.items():
            if request.url.path.endswith(path_suffix):
                return response
        return _error_response(400)

    return handler


def test_constructor_rejects_blank_login():
    with pytest.raises(IntegrationConfigError):
        IikoCloudClient(app_id="app-id", client_secret="app-secret", api_key="")


def test_constructor_strips_whitespace_from_login():
    client = IikoCloudClient(app_id="app-id", client_secret="app-secret", api_key="  abc  ")
    # We don't expose the login, but the strip means it isn't blank-rejected.
    assert client.access_token is None


def test_default_base_url():
    client = IikoCloudClient(app_id="app-id", client_secret="app-secret", api_key="abc")
    assert client.base_url == "https://api-ru.iiko.services/api/1"


async def test_concurrent_cold_clients_mint_one_token(token_cache_backend):
    started = asyncio.Event()
    release = asyncio.Event()
    auth_calls = []

    async def handler(request):
        auth_calls.append(request.url)
        started.set()
        await release.wait()
        return httpx2.Response(200, json={"token": "shared-token"})

    clients = [IikoCloudClient("key", "app", "secret", transport=httpx2.MockTransport(handler)) for _ in range(12)]
    tasks = [asyncio.create_task(client._ensure_token()) for client in clients]
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert len(auth_calls) == 1
    finally:
        release.set()
        results = await asyncio.gather(*tasks)
    assert results == ["shared-token"] * len(clients)
    assert len(auth_calls) == 1


async def test_token_cache_separates_region_and_all_credentials(token_cache_backend):
    auth_calls = []

    def handler(request):
        auth_calls.append(request.url)
        return httpx2.Response(200, json={"token": f"token-{len(auth_calls)}"})

    transport = httpx2.MockTransport(handler)
    clients = [
        IikoCloudClient("key", "app", "secret", base_url="https://region-a.example/api/1", transport=transport),
        IikoCloudClient("key", "app", "secret", base_url="https://region-b.example/api/1", transport=transport),
        IikoCloudClient("other", "app", "secret", base_url="https://region-a.example/api/1", transport=transport),
        IikoCloudClient("key", "other", "secret", base_url="https://region-a.example/api/1", transport=transport),
        IikoCloudClient("key", "app", "other", base_url="https://region-a.example/api/1", transport=transport),
    ]
    assert [await client._ensure_token() for client in clients] == [f"token-{index}" for index in range(1, 6)]
    assert len(auth_calls) == 5


async def test_access_token_is_minted_lazily_and_cached():
    calls: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/access_token"):
            return httpx2.Response(200, json={"token": "tok-1"})
        if request.url.path.endswith("/organizations"):
            return httpx2.Response(200, json={"organizations": [{"id": "org-1", "name": "Cafe"}]})
        return _error_response(400)

    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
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

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/access_token"):
            return httpx2.Response(200, json={"token": "shared-tok"})
        return httpx2.Response(200, json={"organizations": []})

    transport = httpx2.MockTransport(handler)
    client_a = IikoCloudClient(app_id="app-id", client_secret="app-secret", api_key="login-shared", transport=transport)
    await client_a.list_organizations()

    client_b = IikoCloudClient(app_id="app-id", client_secret="app-secret", api_key="login-shared", transport=transport)
    await client_b.list_organizations()

    token_hits = [c for c in calls if c.endswith("/access_token")]
    assert len(token_hits) == 1
    assert client_b.access_token == "shared-tok"


async def test_access_token_missing_token_field_raises_auth_error():
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"correlationId": "x"})

    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
    with pytest.raises(IntegrationAuthError):
        await client.list_organizations()


async def test_request_sends_bearer_token_header():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return httpx2.Response(200, json={"token": "abc-token"})
        seen["auth"] = request.headers.get("authorization")
        seen["content_type"] = request.headers.get("content-type")
        return httpx2.Response(200, json={"organizations": []})

    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
    await client.list_organizations()
    assert seen["auth"] == "Bearer abc-token"
    assert seen["content_type"] == "application/json"


async def test_list_organizations_unwraps_payload():
    handler = _token_handler(
        {
            "/organizations": httpx2.Response(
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
    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
    organizations = await client.list_organizations()
    assert [o["id"] for o in organizations] == ["org-1", "org-2"]


async def test_find_customer_sends_the_documented_phone_discriminator():
    captured: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return httpx2.Response(200, json={"token": "t"})
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            captured["body"] = orjson.loads(request.read())
            return httpx2.Response(200, json={"id": "c-1"})
        return _error_response(400)

    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
    await client.find_customer_by_phone("org-1", "+79991234567")

    # GetCustomerInfoRequest: required "type" discriminator, additionalProperties: false.
    assert captured["body"] == {"organizationId": "org-1", "type": "phone", "phone": "+79991234567"}


async def test_find_customer_refuses_response_without_identity():
    handler = _token_handler({CUSTOMER_INFO_PATH: httpx2.Response(200, json={})})
    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
    with pytest.raises(IntegrationTransientError):
        await client.find_customer_by_phone("org-1", "+79991234567")


async def test_find_customer_returns_dict_when_id_present():
    handler = _token_handler(
        {
            CUSTOMER_INFO_PATH: httpx2.Response(
                200,
                json={"id": "3fa85f64-5717-4562-b3fc-2c963f66afa6", "name": "Анна", "surname": "Каренина"},
            )
        }
    )
    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
    result = await client.find_customer_by_phone("org-1", "+79991234567")
    assert result is not None
    assert result["id"] == "3fa85f64-5717-4562-b3fc-2c963f66afa6"
    assert result["name"] == "Анна"


async def test_create_or_update_new_guest_is_not_enrolled_in_marketing():
    captured: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return httpx2.Response(200, json={"token": "t"})
        if request.url.path.endswith(CREATE_OR_UPDATE_PATH):
            captured["body"] = orjson.loads(request.read())
            return httpx2.Response(200, json={"id": "guest-99"})
        return _error_response(400)

    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
    customer_id = await client.create_or_update_customer(
        "org-1",
        phone="+79991234567",
        name="Анна",
        surname="Каренина",
        is_new_guest=True,
        customer_id=None,
    )
    assert customer_id == "guest-99"

    body = captured["body"]
    # CreateOrUpdateCustomerRequest is flat: organizationId + customer fields at the top level.
    assert body["organizationId"] == "org-1"
    assert body["phone"] == "+79991234567"
    assert body["name"] == "Анна"
    assert body["surName"] == "Каренина"
    assert "customer" not in body
    # iiko defaults both shouldReceive* to true for NEW customers, so silence is an opt-in we never got.
    assert body["shouldReceiveLoyaltyInfo"] is False
    assert body["shouldReceivePromoActionsInfo"] is False
    assert body["consentStatus"] == 0


async def test_create_or_update_existing_guest_leaves_consent_untouched():
    captured: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return httpx2.Response(200, json={"token": "t"})
        if request.url.path.endswith(CREATE_OR_UPDATE_PATH):
            captured["body"] = orjson.loads(request.read())
            return httpx2.Response(200, json={"id": "guest-99"})
        return _error_response(400)

    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
    await client.create_or_update_customer(
        "org-1",
        phone="+79991234567",
        name=None,
        surname=None,
        is_new_guest=False,
        customer_id=None,
    )

    body = captured["body"]
    assert body == {"organizationId": "org-1", "phone": "+79991234567"}


async def test_auth_error_clears_cached_token():
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return httpx2.Response(200, json={"token": "tok-1"})
        return _error_response(401)

    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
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
        (408, IntegrationTransientError),
        (429, IntegrationRateLimitError),
        (400, IntegrationConfigError),
        (500, IntegrationTransientError),
    ],
)
async def test_http_error_mapping(status, expected_exc):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return httpx2.Response(200, json={"token": "tok"})
        return _error_response(status)

    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
    with pytest.raises(expected_exc):
        await client.list_organizations()


async def test_customer_info_408_is_not_retried_on_the_wire():
    attempts: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return httpx2.Response(200, json={"token": "t"})
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            attempts.append(request.url.path)
            return _error_response(408)
        return _error_response(400)

    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
    with pytest.raises(IntegrationTransientError):
        await client.find_customer_by_phone("org-1", "+79991234567")
    assert len(attempts) == 1


async def test_create_or_update_408_is_not_retried():
    attempts: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return httpx2.Response(200, json={"token": "t"})
        if request.url.path.endswith(CREATE_OR_UPDATE_PATH):
            attempts.append(request.url.path)
            return _error_response(408)
        return _error_response(400)

    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
    with pytest.raises(IntegrationTransientError):
        await client.create_or_update_customer(
            "org-1",
            phone="+79991234567",
            name="Анна",
            surname=None,
            is_new_guest=True,
            customer_id=None,
        )
    assert len(attempts) == 1


async def test_network_failure_raises_transient_error():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("boom")

    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
    with pytest.raises(IntegrationTransientError):
        await client.list_organizations()


async def test_rate_limit_parses_retry_after_header():
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return httpx2.Response(200, json={"token": "tok"})
        return httpx2.Response(429, json={}, headers={"Retry-After": "42"})

    client = IikoCloudClient(
        app_id="app-id",
        client_secret="app-secret",
        api_key="login",
        transport=httpx2.MockTransport(handler),
    )
    with pytest.raises(IntegrationRateLimitError) as exc_info:
        await client.list_organizations()
    assert exc_info.value.retry_after_seconds == 42
