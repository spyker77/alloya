import httpx
import pytest

from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationNotFoundError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.bnovo.client import BnovoClient


def _auth_response(token: str = "test-jwt") -> httpx.Response:
    return httpx.Response(
        200,
        json={"data": {"access_token": token, "token_type": "bearer", "expires_in": 86400}},
    )


def _wrap(payload: dict) -> dict:
    return {"data": payload}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"account_id": 0, "api_password": "p"},
        {"account_id": 32145, "api_password": ""},
    ],
)
def test_constructor_rejects_invalid_input(kwargs):
    with pytest.raises(IntegrationConfigError):
        BnovoClient(**kwargs)


def test_constructor_accepts_valid_input():
    client = BnovoClient(account_id=32145, api_password="secret")
    assert client.account_id == 32145
    assert client.base_url == "https://api.pms.bnovo.ru"
    assert client.access_token is None


async def test_auth_request_sends_id_and_password_in_body():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            seen["body"] = request.read().decode()
            return _auth_response("tok-1")
        return httpx.Response(200, json=_wrap({"bookings": [], "meta": {}}))

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx.MockTransport(handler))
    await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    # The Bnovo auth body MUST use `id` (integer) and `password`, not username.
    assert '"id":32145' in seen["body"].replace(" ", "")
    assert '"password":"secret"' in seen["body"].replace(" ", "")
    assert client.access_token == "tok-1"


async def test_auth_token_is_cached_across_calls():
    auth_calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            auth_calls.append(1)
            return _auth_response("cached-tok")
        return httpx.Response(200, json=_wrap({"bookings": [], "meta": {}}))

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx.MockTransport(handler))
    await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    # /auth must have been hit exactly once across two calls.
    assert sum(auth_calls) == 1


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_auth_failure_raises_auth_error(status):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"code": status, "message": "nope"}})

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx.MockTransport(handler))
    with pytest.raises(IntegrationAuthError):
        await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")


async def test_auth_missing_token_field_raises_auth_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {}})

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx.MockTransport(handler))
    with pytest.raises(IntegrationAuthError):
        await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")


async def test_request_sends_bearer_token():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response("bearer-me")
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=_wrap({"bookings": [], "meta": {}}))

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx.MockTransport(handler))
    await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    assert seen["auth"] == "Bearer bearer-me"


async def test_list_bookings_unwraps_data_envelope():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        return httpx.Response(
            200,
            json=_wrap({"bookings": [{"id": 1, "number": "abc"}], "meta": {"total": 1}}),
        )

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx.MockTransport(handler))
    envelope = await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    assert envelope["bookings"][0]["id"] == 1
    assert envelope["meta"]["total"] == 1


async def test_list_bookings_passes_data_type_when_provided():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json=_wrap({"bookings": [], "meta": {}}))

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx.MockTransport(handler))
    await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10", data_type="checkmate")
    assert seen["params"]["data_type"] == "checkmate"
    assert seen["params"]["date_from"] == "2026-01-01"


async def test_list_room_type_availability_unwraps_payload():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        return httpx.Response(
            200,
            json=_wrap(
                {
                    "71": {
                        "room_type_id": 71,
                        "full_quantity": 5,
                        "availability": {"2026-01-20": 4, "2026-01-21": 3},
                    }
                }
            ),
        )

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx.MockTransport(handler))
    availability = await client.list_room_type_availability("2026-01-20", "2026-01-21")
    assert availability["71"]["full_quantity"] == 5


async def test_list_room_types_unwraps_payload():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        return httpx.Response(
            200,
            json=_wrap(
                {
                    "room_types": [
                        {"id": 73, "hotel_id": 24, "name": "Standard"},
                        {"id": 76, "hotel_id": 24, "name": "Lux"},
                    ],
                    "meta": {"total": 2, "limit": 30, "offset": 0},
                }
            ),
        )

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx.MockTransport(handler))
    types = await client.list_room_types()
    assert {t["name"] for t in types} == {"Standard", "Lux"}


async def test_401_after_auth_clears_cached_token():
    state = {"auth_calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            state["auth_calls"] += 1
            return _auth_response("expiring")
        return httpx.Response(401, json={})

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx.MockTransport(handler))
    with pytest.raises(IntegrationAuthError):
        await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    # The client should drop the stale token so the next call re-auths.
    assert client.access_token is None


@pytest.mark.parametrize(
    "status,expected_exc",
    [
        (404, IntegrationNotFoundError),
        (429, IntegrationRateLimitError),
        (400, IntegrationConfigError),
        (500, IntegrationTransientError),
    ],
)
async def test_http_error_mapping_after_auth(status, expected_exc):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        return httpx.Response(status, json={})

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx.MockTransport(handler))
    with pytest.raises(expected_exc):
        await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
