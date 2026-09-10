import httpx2
import pytest

from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationNotFoundError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.bitrix24.client import Bitrix24Client, Bitrix24WebhookCredentials

VALID_WEBHOOK = "https://acme.bitrix24.ru/rest/12/abcdef0123456789/"


def _ok(result) -> httpx2.Response:
    return httpx2.Response(200, json={"result": result, "time": {"start": 0, "finish": 0}})


def _err_envelope(error: str, description: str = "") -> httpx2.Response:
    return httpx2.Response(200, json={"error": error, "error_description": description})


def _http_status(status: int, body: dict | None = None, headers: dict | None = None) -> httpx2.Response:
    return httpx2.Response(status, json=body or {}, headers=headers or {})


def test_parse_webhook_extracts_portal_user_and_code():
    creds = Bitrix24WebhookCredentials.parse(VALID_WEBHOOK)
    assert creds.portal == "acme.bitrix24.ru"
    assert creds.user_id == "12"
    assert creds.webhook_code == "abcdef0123456789"
    assert creds.base_url == "https://acme.bitrix24.ru/rest/12/abcdef0123456789"


def test_parse_webhook_tolerates_missing_trailing_slash():
    creds = Bitrix24WebhookCredentials.parse("https://acme.bitrix24.ru/rest/3/zzz999")
    assert creds.user_id == "3"
    assert creds.webhook_code == "zzz999"


@pytest.mark.parametrize(
    "webhook_url",
    [
        "",
        "ftp://acme.bitrix24.ru/rest/1/code/",
        "https://acme.bitrix24.ru/foo/bar",
    ],
)
def test_parse_webhook_rejects_invalid_urls(webhook_url):
    with pytest.raises(IntegrationConfigError):
        Bitrix24WebhookCredentials.parse(webhook_url)


def test_client_constructor_rejects_invalid_url():
    with pytest.raises(IntegrationConfigError):
        Bitrix24Client("not a url")


async def test_call_posts_to_method_json():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        return _ok({"ID": 1, "NAME": "Anna"})

    client = Bitrix24Client(VALID_WEBHOOK, transport=httpx2.MockTransport(handler))
    result = await client.call("user.current")
    assert seen["method"] == "POST"
    assert seen["path"].endswith("/rest/12/abcdef0123456789/user.current.json")
    assert result["ID"] == 1


async def test_get_current_user_returns_dict():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return _ok({"ID": 12, "NAME": "Иван", "LAST_NAME": "Петров", "TIME_ZONE": "Europe/Moscow"})

    client = Bitrix24Client(VALID_WEBHOOK, transport=httpx2.MockTransport(handler))
    user = await client.get_current_user()
    assert user["NAME"] == "Иван"
    assert user["TIME_ZONE"] == "Europe/Moscow"


@pytest.mark.parametrize(
    "error_code,expected_exc",
    [
        ("INVALID_CREDENTIALS", IntegrationAuthError),
        ("QUERY_LIMIT_EXCEEDED", IntegrationRateLimitError),
        ("NOT_FOUND", IntegrationNotFoundError),
        ("ERROR_BAD_REQUEST", IntegrationConfigError),
    ],
)
async def test_error_envelope_mapping(error_code, expected_exc):
    client = Bitrix24Client(
        VALID_WEBHOOK,
        transport=httpx2.MockTransport(lambda r: _err_envelope(error_code, "details")),
    )
    with pytest.raises(expected_exc):
        await client.get_current_user()


@pytest.mark.parametrize(
    "status,body,expected_exc",
    [
        (401, None, IntegrationAuthError),
        (404, None, IntegrationAuthError),
        (429, None, IntegrationRateLimitError),
        (400, {"error": "bad"}, IntegrationConfigError),
        (503, None, IntegrationTransientError),
    ],
)
async def test_http_status_mapping(status, body, expected_exc):
    client = Bitrix24Client(
        VALID_WEBHOOK,
        transport=httpx2.MockTransport(lambda r: _http_status(status, body=body)),
    )
    with pytest.raises(expected_exc):
        await client.get_current_user()


async def test_query_limit_exceeded_on_503_maps_to_rate_limit():
    client = Bitrix24Client(
        VALID_WEBHOOK,
        transport=httpx2.MockTransport(
            lambda r: httpx2.Response(
                503,
                json={
                    "error": "QUERY_LIMIT_EXCEEDED",
                    "error_description": "Method is blocked due to operation time limit.",
                },
            )
        ),
    )
    with pytest.raises(IntegrationRateLimitError):
        await client.get_current_user()


async def test_operation_time_limit_on_429_maps_to_rate_limit():
    client = Bitrix24Client(
        VALID_WEBHOOK,
        transport=httpx2.MockTransport(
            lambda r: httpx2.Response(
                429,
                json={
                    "error": "OPERATION_TIME_LIMIT",
                    "error_description": "Method is blocked due to operation time limit.",
                },
            )
        ),
    )
    with pytest.raises(IntegrationRateLimitError) as exc:
        await client.get_current_user()
    assert "OPERATION_TIME_LIMIT" in str(exc.value) or "operation time limit" in str(exc.value)


async def test_method_error_on_400_surfaces_error_description():
    client = Bitrix24Client(
        VALID_WEBHOOK,
        transport=httpx2.MockTransport(
            lambda r: httpx2.Response(
                400,
                json={"error": "", "error_description": "The field RESPONSIBLE_ID is not defined or invalid"},
            )
        ),
    )
    with pytest.raises(IntegrationConfigError) as exc:
        await client.add_call_activity({"SUBJECT": "x"})
    message = str(exc.value)
    assert "The field RESPONSIBLE_ID is not defined or invalid" in message
    assert "error_description" not in message


async def test_forbidden_envelope_still_flips_to_auth():
    client = Bitrix24Client(
        VALID_WEBHOOK,
        transport=httpx2.MockTransport(
            lambda r: httpx2.Response(403, json={"error": "", "error_description": "Access denied."})
        ),
    )
    with pytest.raises(IntegrationAuthError):
        await client.get_current_user()


async def test_idempotent_call_retried_once_on_network_error():
    calls = {"count": 0}

    def handler(_request: httpx2.Request) -> httpx2.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            raise httpx2.ConnectError("boom")
        return _ok({"ID": 1})

    client = Bitrix24Client(VALID_WEBHOOK, transport=httpx2.MockTransport(handler))
    user = await client.get_current_user()
    assert user["ID"] == 1
    assert calls["count"] == 2


async def test_add_lead_returns_int_id():
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path.endswith("/crm.lead.add.json")
        return _ok(7777)

    client = Bitrix24Client(VALID_WEBHOOK, transport=httpx2.MockTransport(handler))
    lead_id = await client.add_lead({"TITLE": "Test"})
    assert lead_id == 7777


async def test_add_lead_accepts_string_id():
    client = Bitrix24Client(
        VALID_WEBHOOK,
        transport=httpx2.MockTransport(lambda r: _ok("4242")),
    )
    assert await client.add_lead({"TITLE": "x"}) == 4242


async def test_find_contact_returns_first_match():
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/crm.duplicate.findbycomm.json"):
            return _ok({"CONTACT": [9, 12]})
        if request.url.path.endswith("/crm.contact.get.json"):
            return _ok({"ID": "9", "NAME": "Anna", "LAST_NAME": "K"})
        return _ok({})

    client = Bitrix24Client(VALID_WEBHOOK, transport=httpx2.MockTransport(handler))
    contact = await client.find_contact_by_phone("+79991234567")
    assert contact is not None
    assert contact["ID"] == "9"


async def test_find_contact_returns_none_when_empty():
    client = Bitrix24Client(
        VALID_WEBHOOK,
        transport=httpx2.MockTransport(lambda r: _ok({})),
    )
    assert await client.find_contact_by_phone("+0") is None


async def test_add_call_activity_returns_int_id():
    client = Bitrix24Client(
        VALID_WEBHOOK,
        transport=httpx2.MockTransport(lambda r: _ok(101)),
    )
    activity_id = await client.add_call_activity({"SUBJECT": "x", "DESCRIPTION": "y"})
    assert activity_id == 101


@pytest.mark.parametrize("receipt", [False, True, 0, -1, 4.2, "0", "-1", {}, [], None])
@pytest.mark.parametrize("method", ["add_lead", "add_call_activity"])
async def test_ambiguous_write_receipt_stays_unknown_without_retry(receipt, method):
    requests = []

    def handler(request):
        requests.append(request)
        return _ok(receipt)

    client = Bitrix24Client(VALID_WEBHOOK, transport=httpx2.MockTransport(handler))
    with pytest.raises(IntegrationTransientError):
        await getattr(client, method)({"TITLE": "Test", "SUBJECT": "Test"})
    assert len(requests) == 1
