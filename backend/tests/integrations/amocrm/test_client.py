import httpx2
import orjson
import pytest

from src.integrations.amocrm.client import AmocrmClient
from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationNotFoundError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)


def _ok(payload) -> httpx2.Response:
    return httpx2.Response(200, json=payload)


def _no_content() -> httpx2.Response:
    return httpx2.Response(204)


def _http_status(status: int, body: dict | None = None, headers: dict | None = None) -> httpx2.Response:
    return httpx2.Response(status, json=body or {}, headers=headers or {})


def test_constructor_normalizes_subdomain_to_default_tld():
    client = AmocrmClient(subdomain="acme", access_token="tkn")
    assert client.subdomain == "acme"
    assert client.base_url == "https://acme.amocrm.ru/api/v4"


def test_constructor_accepts_full_host():
    client = AmocrmClient(subdomain="acme.amocrm.com", access_token="tkn")
    assert client.subdomain == "acme"
    assert client.base_url == "https://acme.amocrm.com/api/v4"


@pytest.mark.parametrize(
    "subdomain,access_token",
    [
        ("", "t"),
        ("acme", ""),
    ],
)
def test_constructor_rejects_missing_fields(subdomain, access_token):
    with pytest.raises(IntegrationConfigError):
        AmocrmClient(subdomain=subdomain, access_token=access_token)


async def test_request_sets_bearer_authorization_header():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["auth"] = request.headers.get("Authorization")
        seen["accept"] = request.headers.get("Accept")
        return _ok({"id": 1, "name": "Ромашка"})

    client = AmocrmClient(
        subdomain="acme",
        access_token="long-token-123",
        transport=httpx2.MockTransport(handler),
    )
    await client.get_account()
    assert seen["auth"] == "Bearer long-token-123"
    assert seen["accept"] == "application/json"


async def test_get_account_returns_payload():
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/v4/account"
        return _ok({"id": 12345, "name": "Ромашка Продажи", "current_user_timezone": "Europe/Moscow"})

    client = AmocrmClient(subdomain="acme", access_token="t", transport=httpx2.MockTransport(handler))
    account = await client.get_account()
    assert account["id"] == 12345
    assert account["name"] == "Ромашка Продажи"


@pytest.mark.parametrize(
    "status,body,headers,expected_exc,extra_check",
    [
        (401, None, None, IntegrationAuthError, None),
        (404, None, None, IntegrationNotFoundError, None),
        (429, None, {"Retry-After": "9"}, IntegrationRateLimitError, "retry"),
        (422, {"detail": "bad input"}, None, IntegrationConfigError, None),
        (503, None, None, IntegrationTransientError, None),
    ],
)
async def test_http_error_mapping(status, body, headers, expected_exc, extra_check):
    client = AmocrmClient(
        subdomain="acme",
        access_token="t",
        transport=httpx2.MockTransport(lambda r: _http_status(status, body=body, headers=headers)),
    )
    with pytest.raises(expected_exc) as exc_info:
        await client.get_account()
    if extra_check == "retry":
        assert exc_info.value.retry_after_seconds == 9


async def test_get_request_retried_once_on_network_error():
    calls = {"count": 0}

    def handler(_request: httpx2.Request) -> httpx2.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            raise httpx2.ConnectError("boom")
        return _ok({"id": 1, "name": "ok"})

    client = AmocrmClient(subdomain="acme", access_token="t", transport=httpx2.MockTransport(handler))
    account = await client.get_account()
    assert account["name"] == "ok"
    assert calls["count"] == 2


def _complex_created(lead_id: int, contact_id: int | None, request_id: str) -> httpx2.Response:
    return _ok(
        [
            {
                "id": lead_id,
                "contact_id": contact_id,
                "company_id": None,
                "request_id": [request_id],
                "merged": False,
            }
        ]
    )


async def test_create_lead_posts_batch_array_to_complex_endpoint():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["content_type"] = request.headers.get("Content-Type")
        seen["body"] = orjson.loads(request.read())
        return _complex_created(15198335, 19663157, "qweasd")

    client = AmocrmClient(subdomain="acme", access_token="t", transport=httpx2.MockTransport(handler))
    lead = {"name": "Test", "_embedded": {"contacts": [{"id": 19663157}]}}
    lead_id, merged = await client.create_lead(lead)

    assert lead_id == 15198335
    assert merged is False
    assert seen["method"] == "POST"
    assert seen["path"] == "/api/v4/leads/complex"
    assert seen["content_type"] == "application/json"
    assert seen["body"] == [lead]


@pytest.mark.parametrize(
    "payload",
    [
        [],
        [{"contact_id": 19663157, "merged": False}],
        {"_embedded": {"leads": [{"id": 5555}]}},
    ],
)
async def test_create_lead_rejects_payload_without_a_lead_id(payload):
    client = AmocrmClient(
        subdomain="acme",
        access_token="t",
        transport=httpx2.MockTransport(lambda r: _ok(payload)),
    )
    with pytest.raises(IntegrationConfigError, match="/leads/complex"):
        await client.create_lead({"name": "x"})


async def test_find_contact_returns_first_match():
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/v4/contacts"
        assert request.url.params.get("query") == "+79991234567"
        return _ok({"_embedded": {"contacts": [{"id": 7, "name": "Анна"}]}})

    client = AmocrmClient(subdomain="acme", access_token="t", transport=httpx2.MockTransport(handler))
    contact = await client.find_contact_by_query("+79991234567")
    assert contact is not None
    assert contact["id"] == 7


@pytest.mark.parametrize(
    "responder",
    [
        lambda r: _no_content(),
        lambda r: _http_status(404),
        lambda r: _ok({"_embedded": {"contacts": []}}),
    ],
)
async def test_find_contact_returns_none_for_empty_results(responder):
    client = AmocrmClient(
        subdomain="acme",
        access_token="t",
        transport=httpx2.MockTransport(responder),
    )
    assert await client.find_contact_by_query("nobody") is None
