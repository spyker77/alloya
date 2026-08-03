import httpx2
import orjson
import pytest

from src.integrations.base import (
    IntegrationAuthError,
    IntegrationBusinessError,
    IntegrationConfigError,
    IntegrationNotFoundError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.yclients.client import YCLIENTS_ACCEPT, YclientsClient


def _ok(payload: dict | list) -> httpx2.Response:
    return httpx2.Response(200, json={"success": True, "data": payload, "meta": {}})


def _fail(status: int, body: dict | None = None, headers: dict | None = None) -> httpx2.Response:
    return httpx2.Response(status, json=body or {}, headers=headers or {})


async def test_client_uses_user_only_auth_when_no_partner_token():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["auth"] = request.headers.get("Authorization")
        seen["accept"] = request.headers.get("Accept")
        return _ok({"id": 1, "title": "Ромашка", "timezone_name": "Europe/Moscow"})

    client = YclientsClient(user_token="user-tkn", transport=httpx2.MockTransport(handler))
    await client.get_company(42)
    assert seen["auth"] == "Bearer user-tkn"
    assert seen["accept"] == YCLIENTS_ACCEPT


async def test_client_uses_partner_user_auth_when_partner_token_set():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["auth"] = request.headers.get("Authorization")
        return _ok({"id": 1, "title": "Ромашка"})

    client = YclientsClient(
        user_token="user-tkn",
        partner_token="partner-xyz",
        transport=httpx2.MockTransport(handler),
    )
    await client.get_company(7)
    assert seen["auth"] == "Bearer partner-xyz, User user-tkn"


async def test_client_requires_user_token():
    with pytest.raises(IntegrationConfigError):
        YclientsClient(user_token="")


async def test_get_company_returns_data_dict():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return _ok({"id": 99, "title": "Beauty Place", "timezone_name": "Europe/Kaliningrad"})

    client = YclientsClient(user_token="t", transport=httpx2.MockTransport(handler))
    company = await client.get_company(99)
    assert company["id"] == 99
    assert company["title"] == "Beauty Place"
    assert company["timezone_name"] == "Europe/Kaliningrad"


async def test_list_services_normalizes_payload():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return _ok([{"id": 1, "title": "Маникюр", "price_min": 1500, "seance_length": 3600}])

    client = YclientsClient(user_token="t", company_id=42, transport=httpx2.MockTransport(handler))
    services = await client.list_services()
    assert len(services) == 1
    assert services[0]["title"] == "Маникюр"


async def test_list_services_requires_company_id():
    client = YclientsClient(user_token="t", transport=httpx2.MockTransport(lambda r: _ok([])))
    with pytest.raises(IntegrationConfigError):
        await client.list_services()


async def test_book_record_sends_the_documented_contract():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.update(orjson.loads(request.content))
        return _ok([{"id": 555, "hash": "abc"}])

    client = YclientsClient(user_token="t", company_id=10, transport=httpx2.MockTransport(handler))
    await client.book_record(
        "+79991234567",
        "Иван",
        None,
        [{"id": 1, "services": [1], "staff_id": 0, "datetime": "2026-04-15T11:00:00"}],
    )
    assert seen["phone"] == "79991234567"  # the API wants it without the +
    assert seen["fullname"] == "Иван"
    appointment = seen["appointments"][0]
    assert "staff_id" in appointment, "staff_id is required — 0 means any master, omitting it is not the same"
    assert "datetime" in appointment


async def test_book_record_returns_first_record():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return _ok([{"id": 555, "hash": "abc"}])

    client = YclientsClient(user_token="t", company_id=10, transport=httpx2.MockTransport(handler))
    record = await client.book_record(
        "+79991234567",
        "Иван",
        None,
        [{"id": 1, "services": [1], "datetime": "2026-04-15T11:00:00"}],
    )
    assert record["id"] == 555


@pytest.mark.parametrize(
    "status,body,headers,expected_exc,extra_check",
    [
        (401, {"meta": {"message": "bad token"}}, None, IntegrationAuthError, None),
        (403, None, None, IntegrationAuthError, None),
        (404, None, None, IntegrationNotFoundError, None),
        (429, None, {"Retry-After": "17"}, IntegrationRateLimitError, "retry"),
        (400, {"error": "missing field"}, None, IntegrationConfigError, None),
        (503, None, None, IntegrationTransientError, None),
    ],
)
async def test_http_error_mapping(status, body, headers, expected_exc, extra_check):
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return _fail(status, body=body, headers=headers)

    client = YclientsClient(user_token="t", transport=httpx2.MockTransport(handler))
    with pytest.raises(expected_exc) as exc_info:
        await client.get_company(1)
    if extra_check == "retry":
        assert exc_info.value.retry_after_seconds == 17


async def test_success_false_in_body_maps_to_config_error():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={"success": False, "data": None, "meta": {"message": "validation failed"}},
        )

    client = YclientsClient(user_token="t", transport=httpx2.MockTransport(handler))
    with pytest.raises(IntegrationConfigError):
        await client.get_company(1)


async def test_get_request_retried_once_on_network_error():
    calls = {"count": 0}

    def handler(_request: httpx2.Request) -> httpx2.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            raise httpx2.ConnectError("boom")
        return _ok({"id": 1, "title": "ok"})

    client = YclientsClient(user_token="t", transport=httpx2.MockTransport(handler))
    company = await client.get_company(1)
    assert company["title"] == "ok"
    assert calls["count"] == 2


@pytest.mark.parametrize(
    "status,code,expected",
    [
        (422, 433, "уже заняли"),  # the common one: someone took the slot between quoting and booking
        (422, 436, "нет свободных мастеров"),  # reachable now that we send staff_id=0 for "any master"
        (403, 434, "чёрном списке"),  # arrives as 403 — must NOT be read as our credentials failing
        (422, 431, "неверном формате"),
        (422, 435, "имя клиента"),
        (422, 437, "пересекаются"),
    ],
)
async def test_documented_booking_errors_are_caller_actionable(status, code, expected):
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"success": False, "meta": {"code": code, "message": "x"}})

    client = YclientsClient(user_token="t", company_id=10, transport=httpx2.MockTransport(handler))
    with pytest.raises(IntegrationBusinessError) as exc:
        await client.book_record("+79991234567", "Иван", None, [{"id": 1, "staff_id": 0, "datetime": "x"}])
    assert expected in str(exc.value)


async def test_a_real_403_is_still_an_auth_failure():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(403, json={"success": False, "meta": {"message": "forbidden"}})

    client = YclientsClient(user_token="t", company_id=10, transport=httpx2.MockTransport(handler))
    with pytest.raises(IntegrationAuthError):
        await client.book_record("+79991234567", "Иван", None, [{"id": 1, "staff_id": 0, "datetime": "x"}])
