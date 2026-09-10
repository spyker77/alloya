import asyncio

import httpx2
import pytest

from src.integrations.base import (
    IntegrationAuthError,
    IntegrationBusinessError,
    IntegrationConfigError,
    IntegrationNotFoundError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.bnovo.client import BnovoClient

# Vendor-documented paging maxima (bnovo.yaml): bookings limit <= 50, roomtypes limit <= 30.
DOC_BOOKINGS_MAX_LIMIT = 50
DOC_ROOM_TYPES_MAX_LIMIT = 30


def _auth_response(token: str = "test-jwt") -> httpx2.Response:
    return httpx2.Response(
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


async def test_concurrent_cold_clients_mint_one_token(token_cache_backend):
    started = asyncio.Event()
    release = asyncio.Event()
    auth_calls = []

    async def handler(request):
        auth_calls.append(request.url)
        started.set()
        await release.wait()
        return _auth_response("shared-token")

    clients = [BnovoClient(32145, "secret", transport=httpx2.MockTransport(handler)) for _ in range(12)]
    tasks = [asyncio.create_task(client._ensure_token()) for client in clients]
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert len(auth_calls) == 1
    finally:
        release.set()
        results = await asyncio.gather(*tasks)
    assert results == ["shared-token"] * len(clients)
    assert len(auth_calls) == 1


async def test_token_cache_separates_region_account_and_password(token_cache_backend):
    auth_calls = []

    def handler(request):
        auth_calls.append(request.url)
        return _auth_response(f"token-{len(auth_calls)}")

    transport = httpx2.MockTransport(handler)
    clients = [
        BnovoClient(32145, "secret", base_url="https://region-a.example", transport=transport),
        BnovoClient(32145, "secret", base_url="https://region-b.example", transport=transport),
        BnovoClient(54321, "secret", base_url="https://region-a.example", transport=transport),
        BnovoClient(32145, "other", base_url="https://region-a.example", transport=transport),
    ]
    assert [await client._ensure_token() for client in clients] == ["token-1", "token-2", "token-3", "token-4"]
    repeated = BnovoClient(32145, "secret", base_url="https://region-a.example/", transport=transport)
    assert await repeated._ensure_token() == "token-1"
    assert len(auth_calls) == 4


async def test_auth_request_sends_id_and_password_in_body():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            seen["body"] = request.read().decode()
            return _auth_response("tok-1")
        return httpx2.Response(200, json=_wrap({"bookings": [], "meta": {}}))

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    # The Bnovo auth body MUST use `id` (integer) and `password`, not username.
    assert '"id":32145' in seen["body"].replace(" ", "")
    assert '"password":"secret"' in seen["body"].replace(" ", "")
    assert client.access_token == "tok-1"


async def test_auth_token_is_cached_across_calls():
    auth_calls: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            auth_calls.append(1)
            return _auth_response("cached-tok")
        return httpx2.Response(200, json=_wrap({"bookings": [], "meta": {}}))

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    # /auth must have been hit exactly once across two calls.
    assert sum(auth_calls) == 1


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_auth_failure_raises_auth_error(status):
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"error": {"code": status, "message": "nope"}})

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    with pytest.raises(IntegrationAuthError):
        await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")


async def test_auth_missing_token_field_raises_auth_error():
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"data": {}})

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    with pytest.raises(IntegrationAuthError):
        await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")


async def test_request_sends_bearer_token():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response("bearer-me")
        seen["auth"] = request.headers.get("authorization")
        return httpx2.Response(200, json=_wrap({"bookings": [], "meta": {}}))

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    assert seen["auth"] == "Bearer bearer-me"


async def test_list_bookings_unwraps_data_envelope():
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        return httpx2.Response(
            200,
            json=_wrap({"bookings": [{"id": 1, "number": "abc"}], "meta": {"total": 1}}),
        )

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    envelope = await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    assert envelope["bookings"][0]["id"] == 1
    assert envelope["meta"]["total"] == 1


async def test_list_bookings_passes_data_type_when_provided():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        seen["params"] = dict(request.url.params)
        return httpx2.Response(200, json=_wrap({"bookings": [], "meta": {}}))

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10", data_type="checkmate")
    assert seen["params"]["data_type"] == "checkmate"
    assert seen["params"]["date_from"] == "2026-01-01"


async def test_list_room_type_availability_unwraps_payload():
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        return httpx2.Response(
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

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    availability = await client.list_room_type_availability("2026-01-20", "2026-01-21")
    assert availability["71"]["full_quantity"] == 5


async def test_list_room_types_unwraps_payload():
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        return httpx2.Response(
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

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    envelope = await client.list_room_types()
    assert {t["name"] for t in envelope["room_types"]} == {"Standard", "Lux"}
    assert envelope["meta"]["total"] == 2


async def test_401_after_auth_clears_cached_token():
    state = {"auth_calls": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            state["auth_calls"] += 1
            return _auth_response("expiring")
        return httpx2.Response(401, json={})

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    with pytest.raises(IntegrationAuthError):
        await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    # The client should drop the stale token so the next call re-auths.
    assert client.access_token is None


async def test_401_on_data_request_reauths_and_replays():
    state = {"auth_calls": 0, "data_calls": 0}
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            state["auth_calls"] += 1
            return _auth_response(f"tok-{state['auth_calls']}")
        state["data_calls"] += 1
        if state["data_calls"] == 1:
            return httpx2.Response(401, json={"error": {"code": 401, "message": "Unauthorized"}})
        seen["replay_auth_header"] = request.headers.get("authorization")
        return httpx2.Response(200, json=_wrap({"bookings": [{"id": 397}], "meta": {"total": 1}}))

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    envelope = await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    assert [b["id"] for b in envelope["bookings"]] == [397]
    assert state["auth_calls"] == 2
    assert state["data_calls"] == 2
    assert seen["replay_auth_header"] == "Bearer tok-2"


async def test_second_401_in_a_row_is_auth_error():
    state = {"auth_calls": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            state["auth_calls"] += 1
            return _auth_response(f"tok-{state['auth_calls']}")
        return httpx2.Response(401, json={"error": {"code": 401, "message": "Unauthorized"}})

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    with pytest.raises(IntegrationAuthError):
        await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
    assert state["auth_calls"] == 2


@pytest.mark.parametrize("path", ["/api/v1/availability/roomtypes", "/api/v1/roomtypes"])
async def test_403_on_paid_endpoint_is_business_error_not_auth(path):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        return httpx2.Response(403, json={"error": {"code": 403, "message": "Access denied"}})

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    with pytest.raises(IntegrationBusinessError):
        if path == "/api/v1/roomtypes":
            await client.list_room_types()
        else:
            await client.list_room_type_availability("2026-01-20", "2026-01-21")


async def test_403_does_not_drop_the_cached_token():
    state = {"auth_calls": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            state["auth_calls"] += 1
            return _auth_response("still-good")
        return httpx2.Response(403, json={"error": {"code": 403, "message": "Access denied"}})

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    with pytest.raises(IntegrationBusinessError):
        await client.list_room_type_availability("2026-01-20", "2026-01-21")
    assert client.access_token == "still-good"
    assert state["auth_calls"] == 1


async def test_list_bookings_sends_only_documented_query_params():
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        seen["params"] = dict(request.url.params)
        seen["path"] = request.url.path
        seen["method"] = request.method
        return httpx2.Response(200, json=_wrap({"bookings": [], "meta": {"total": 0}}))

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10", data_type="checkmate")
    assert seen["method"] == "GET"
    assert seen["path"] == "/api/v1/bookings"
    # bnovo.yaml GET /api/v1/bookings accepts exactly these query params — nothing else.
    assert set(seen["params"]) == {"date_from", "date_to", "data_type", "limit", "offset"}
    assert seen["params"]["date_from"] == "2026-01-01"
    assert seen["params"]["date_to"] == "2026-01-10"
    assert seen["params"]["data_type"] == "checkmate"
    assert int(seen["params"]["limit"]) <= DOC_BOOKINGS_MAX_LIMIT
    assert int(seen["params"]["offset"]) == 0


async def test_list_all_room_types_pages_until_meta_total():
    page = {
        0: [{"id": 100 + i, "hotel_id": 24, "name": f"Тип {100 + i}"} for i in range(30)],
        30: [{"id": 200 + i, "hotel_id": 24, "name": f"Тип {200 + i}"} for i in range(14)],
    }
    seen: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        params = dict(request.url.params)
        seen.append(params)
        offset = int(params["offset"])
        return httpx2.Response(
            200,
            json=_wrap(
                {
                    "room_types": page[offset],
                    "meta": {"total": 44, "limit": int(params["limit"]), "offset": offset},
                }
            ),
        )

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    room_types = await client.list_all_room_types()
    assert len(room_types) == 44
    assert [int(p["offset"]) for p in seen] == [0, 30]
    assert {int(p["limit"]) for p in seen} == {DOC_ROOM_TYPES_MAX_LIMIT}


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
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        return httpx2.Response(status, json={})

    client = BnovoClient(account_id=32145, api_password="secret", transport=httpx2.MockTransport(handler))
    with pytest.raises(expected_exc):
        await client.list_bookings(date_from="2026-01-01", date_to="2026-01-10")
