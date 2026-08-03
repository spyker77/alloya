from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx2
import pytest

from src.enums.integration import IntegrationProviderEnum
from src.integrations import registry
from src.integrations.base import IntegrationBusinessError, IntegrationConfigError, IntegrationContext
from src.integrations.bnovo import provider as bnovo_provider
from src.integrations.bnovo.client import BnovoClient
from src.integrations.bnovo.tools import FIND_BOOKING_BY_PHONE

# Vendor-documented paging maxima (bnovo.yaml): bookings limit <= 50, roomtypes limit <= 30.
DOC_BOOKINGS_MAX_LIMIT = 50


def _auth_response(token: str = "test-jwt") -> httpx2.Response:
    return httpx2.Response(
        200,
        json={"data": {"access_token": token, "token_type": "bearer", "expires_in": 86400}},
    )


def _wrap(payload: dict) -> dict:
    return {"data": payload}


def _make_context(config: dict | None = None) -> IntegrationContext:
    return IntegrationContext(
        workspace_id=uuid4(),
        connection_id=uuid4(),
        provider=IntegrationProviderEnum.BNOVO,
        display_name="Test Hotel",
        config=config or {"account_id": 32145},
        credentials={"account_id": 32145, "api_password": "secret"},
    )


async def test_validator_returns_connect_result_with_hotel_id(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/roomtypes"):
            return httpx2.Response(
                200,
                json=_wrap(
                    {
                        "room_types": [{"id": 73, "hotel_id": 24, "name": "Standard"}],
                        "meta": {"total": 1, "limit": 1, "offset": 0},
                    }
                ),
            )
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    result = await bnovo_provider.validate_credentials({"account_id": 32145, "api_password": "secret"})
    assert result.external_account_id == "32145"
    assert "24" in result.external_account_name
    assert result.config["account_id"] == 32145


async def test_validator_falls_back_when_room_types_empty(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/roomtypes"):
            return httpx2.Response(200, json=_wrap({"room_types": [], "meta": {}}))
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    result = await bnovo_provider.validate_credentials({"account_id": 32145, "api_password": "secret"})
    assert result.external_account_id == "32145"
    assert "32145" in result.external_account_name


@pytest.mark.parametrize(
    "credentials",
    [
        {"account_id": "", "api_password": "p"},
        {"account_id": "not-an-int", "api_password": "p"},
        {"account_id": 32145, "api_password": ""},
    ],
)
async def test_validator_rejects_bad_credentials(patch_integration_client, credentials):
    patch_integration_client(BnovoClient, lambda r: _auth_response())
    with pytest.raises(IntegrationConfigError):
        await bnovo_provider.validate_credentials(credentials)


async def test_check_availability_returns_free_room_types(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/availability/roomtypes"):
            return httpx2.Response(
                200,
                json=_wrap(
                    {
                        "71": {
                            "room_type_id": 71,
                            "full_quantity": 5,
                            "availability": {"2026-05-01": 4, "2026-05-02": 3},
                        },
                        "78": {
                            "room_type_id": 78,
                            "full_quantity": 0,
                            "availability": {"2026-05-01": 0, "2026-05-02": 0},
                        },
                    }
                ),
            )
        if request.url.path.endswith("/api/v1/roomtypes"):
            return httpx2.Response(
                200,
                json=_wrap(
                    {
                        "room_types": [
                            {"id": 71, "name": "Стандарт"},
                            {"id": 78, "name": "Делюкс"},
                        ],
                        "meta": {"total": 2, "limit": 30, "offset": 0},
                    }
                ),
            )
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_check_availability",
        {"date_from": "2026-05-01", "date_to": "2026-05-03"},
    )
    # Стандарт is the only room type with non-zero min availability (3 left).
    assert "Стандарт" in output.text
    assert "3" in output.text
    assert "Делюкс" not in output.text


async def test_check_availability_handles_no_free_rooms(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/availability/roomtypes"):
            return httpx2.Response(200, json=_wrap({}))
        if request.url.path.endswith("/api/v1/roomtypes"):
            return httpx2.Response(200, json=_wrap({"room_types": [], "meta": {}}))
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_check_availability",
        {"date_from": "2026-05-01", "date_to": "2026-05-03"},
    )
    assert "свободных" in output.text.lower()


@pytest.mark.parametrize(
    "arguments",
    [
        {"date_from": "2026-05-01"},
        {"date_to": "2026-05-03"},
        {"date_from": "not-a-date", "date_to": "2026-05-03"},
        {"date_from": "2026-05-03", "date_to": "2026-05-01"},  # to <= from
        {"date_from": "2026-01-01", "date_to": "2026-12-31"},  # > 45 days
    ],
)
async def test_check_availability_validates_dates(patch_integration_client, arguments):
    patch_integration_client(BnovoClient, lambda r: _auth_response())
    with pytest.raises(IntegrationConfigError):
        await bnovo_provider.execute_tool(_make_context(), "bnovo_check_availability", arguments)


async def test_find_booking_by_phone_matches_on_last_10_digits(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/bookings"):
            return httpx2.Response(
                200,
                json=_wrap(
                    {
                        "bookings": [
                            {
                                "id": 1,
                                "number": "BNV-001",
                                "room_name": "101",
                                "customer": {
                                    "name": "Other",
                                    "surname": "Guest",
                                    "phone": "+7(900)000-00-00",
                                },
                                "dates": {"arrival": "2026-05-01 14:00:00+03", "departure": "2026-05-03 12:00:00+03"},
                            },
                            {
                                "id": 2,
                                "number": "BNV-777",
                                "room_name": "Lux 12",
                                "customer": {
                                    "name": "Анна",
                                    "surname": "Каренина",
                                    "phone": "+7(901)123-34-56",
                                },
                                "dates": {"arrival": "2026-05-10 14:00:00+03", "departure": "2026-05-12 12:00:00+03"},
                            },
                        ],
                        "meta": {"total": 2},
                    }
                ),
            )
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_find_booking_by_phone",
        {"phone": "+79011233456"},
    )
    assert "BNV-777" in output.text
    assert "Анна" in output.text
    assert "2026-05-10" in output.text
    assert "Lux 12" in output.text


async def test_find_booking_by_phone_handles_no_match(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/bookings"):
            return httpx2.Response(200, json=_wrap({"bookings": [], "meta": {"total": 0}}))
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_find_booking_by_phone",
        {"phone": "+79991234567"},
    )
    assert "не нашлось" in output.text.lower()


async def test_find_booking_by_phone_uses_default_date_window(patch_integration_client):
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/bookings"):
            seen["params"] = dict(request.url.params)
            return httpx2.Response(200, json=_wrap({"bookings": [], "meta": {}}))
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_find_booking_by_phone",
        {"phone": "+79991234567"},
    )
    today = datetime.now(UTC).date()
    lookback = timedelta(days=bnovo_provider.DEFAULT_BOOKING_LOOKBACK_DAYS)
    lookahead = timedelta(days=bnovo_provider.DEFAULT_BOOKING_LOOKAHEAD_DAYS)
    assert seen["params"]["date_from"] == (today - lookback).isoformat()
    assert seen["params"]["date_to"] == (today + lookahead).isoformat()
    assert seen["params"]["data_type"] == "checkmate"


def test_tool_schema_states_the_real_default_window():
    props = FIND_BOOKING_BY_PHONE.parameters["properties"]
    assert str(bnovo_provider.DEFAULT_BOOKING_LOOKBACK_DAYS) in props["date_from"]["description"]
    assert str(bnovo_provider.DEFAULT_BOOKING_LOOKAHEAD_DAYS) in props["date_to"]["description"]


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"phone": ""},
        {"phone": "no-digits"},
    ],
)
async def test_find_booking_by_phone_validates_phone(patch_integration_client, arguments):
    patch_integration_client(BnovoClient, lambda r: _auth_response())
    with pytest.raises(IntegrationConfigError):
        await bnovo_provider.execute_tool(_make_context(), "bnovo_find_booking_by_phone", arguments)


def _booking(idx: int, phone: str) -> dict:
    return {
        "id": idx,
        "number": f"BNV-{idx:04d}",
        "room_name": f"{idx}",
        "customer": {"name": "Гость", "surname": f"№{idx}", "phone": phone},
        "dates": {"arrival": "2026-05-10 14:00:00+03", "departure": "2026-05-12 12:00:00+03"},
    }


async def test_find_booking_by_phone_pages_past_the_first_50(patch_integration_client):
    target = _booking(137, "+7(901)123-34-56")
    pages = {
        0: [_booking(i, f"+7(900)000-00-{i:02d}") for i in range(50)],
        50: [_booking(50 + i, f"+7(900)001-00-{i:02d}") for i in range(50)],
        100: [_booking(100 + i, f"+7(900)002-00-{i:02d}") for i in range(37)] + [target],
    }
    seen: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/bookings"):
            params = dict(request.url.params)
            seen.append(params)
            offset = int(params["offset"])
            return httpx2.Response(
                200,
                json=_wrap(
                    {
                        "bookings": pages[offset],
                        "meta": {"total": 138, "limit": int(params["limit"]), "offset": offset},
                    }
                ),
            )
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_find_booking_by_phone",
        {"phone": "+79011233456"},
    )
    assert "BNV-0137" in output.text
    assert [int(p["offset"]) for p in seen] == [0, 50, 100]
    assert {int(p["limit"]) for p in seen} == {DOC_BOOKINGS_MAX_LIMIT}


async def test_find_booking_by_phone_stops_paging_once_meta_total_is_covered(patch_integration_client):
    seen: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/bookings"):
            params = dict(request.url.params)
            seen.append(params)
            offset = int(params["offset"])
            rows = [_booking(offset + i, f"+7(900)000-00-{i:02d}") for i in range(50 if offset == 0 else 10)]
            return httpx2.Response(
                200,
                json=_wrap({"bookings": rows, "meta": {"total": 60, "limit": 50, "offset": offset}}),
            )
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_find_booking_by_phone",
        {"phone": "+79011233456"},
    )
    assert "не нашлось" in output.text.lower()
    assert [int(p["offset"]) for p in seen] == [0, 50]


async def test_find_booking_by_phone_admits_it_could_not_scan_everything(patch_integration_client):
    seen: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/bookings"):
            params = dict(request.url.params)
            seen.append(params)
            offset = int(params["offset"])
            rows = [_booking(offset + i, f"+7(900)000-00-{i:02d}") for i in range(DOC_BOOKINGS_MAX_LIMIT)]
            return httpx2.Response(
                200,
                json=_wrap({"bookings": rows, "meta": {"total": 99999, "limit": 50, "offset": offset}}),
            )
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_find_booking_by_phone",
        {"phone": "+79011233456"},
    )
    assert len(seen) == bnovo_provider.BOOKINGS_MAX_PAGES
    # Never claim «не нашлось» when we simply stopped looking.
    assert "не нашлось" not in output.text.lower()
    assert "не удалось" in output.text.lower()


async def test_check_availability_ignores_the_check_out_day(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/availability/roomtypes"):
            return httpx2.Response(
                200,
                json=_wrap(
                    {
                        "71": {
                            "room_type_id": 71,
                            "full_quantity": 5,
                            "availability": {"2026-05-10": 2, "2026-05-11": 3, "2026-05-12": 0},
                        }
                    }
                ),
            )
        if request.url.path.endswith("/api/v1/roomtypes"):
            return httpx2.Response(
                200,
                json=_wrap({"room_types": [{"id": 71, "name": "Стандарт"}], "meta": {"total": 1, "limit": 30}}),
            )
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_check_availability",
        {"date_from": "2026-05-10", "date_to": "2026-05-12"},
    )
    assert "Стандарт: 2 шт." in output.text


async def test_check_availability_never_speaks_a_raw_room_type_id(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/availability/roomtypes"):
            return httpx2.Response(
                200,
                json=_wrap(
                    {
                        "71": {
                            "room_type_id": 71,
                            "full_quantity": 5,
                            "availability": {"2026-05-01": 4, "2026-05-02": 4},
                        },
                        "99": {
                            "room_type_id": 99,
                            "full_quantity": 2,
                            "availability": {"2026-05-01": 2, "2026-05-02": 2},
                        },
                    }
                ),
            )
        if request.url.path.endswith("/api/v1/roomtypes"):
            return httpx2.Response(
                200,
                json=_wrap({"room_types": [{"id": 71, "name": "Стандарт"}], "meta": {"total": 1, "limit": 30}}),
            )
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_check_availability",
        {"date_from": "2026-05-01", "date_to": "2026-05-03"},
    )
    assert "Стандарт" in output.text
    assert "тип 99" not in output.text
    assert "99" not in output.text


async def test_check_availability_names_a_room_type_from_the_second_page(patch_integration_client):
    names = {
        0: [{"id": 100 + i, "name": f"Тип {100 + i}"} for i in range(30)],
        30: [{"id": 71, "name": "Люкс с видом"}],
    }

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/availability/roomtypes"):
            return httpx2.Response(
                200,
                json=_wrap(
                    {
                        "71": {
                            "room_type_id": 71,
                            "full_quantity": 4,
                            "availability": {"2026-05-01": 4, "2026-05-02": 4},
                        }
                    }
                ),
            )
        if request.url.path.endswith("/api/v1/roomtypes"):
            offset = int(dict(request.url.params)["offset"])
            return httpx2.Response(
                200,
                json=_wrap({"room_types": names[offset], "meta": {"total": 31, "limit": 30, "offset": offset}}),
            )
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_check_availability",
        {"date_from": "2026-05-01", "date_to": "2026-05-03"},
    )
    assert "Люкс с видом" in output.text


async def test_check_availability_on_start_tier_is_a_business_error(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        return httpx2.Response(403, json={"error": {"code": 403, "message": "Access denied"}})

    patch_integration_client(BnovoClient, handler)
    with pytest.raises(IntegrationBusinessError) as excinfo:
        await bnovo_provider.execute_tool(
            _make_context(),
            "bnovo_check_availability",
            {"date_from": "2026-05-01", "date_to": "2026-05-03"},
        )
    assert "администратор" in str(excinfo.value).lower()


async def test_check_availability_skips_the_call_when_start_tier_was_recorded(patch_integration_client):
    calls: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        raise AssertionError(f"unexpected request to {request.url.path}")

    patch_integration_client(BnovoClient, handler)
    context = _make_context()
    context.config["tier"] = bnovo_provider.TIER_START
    with pytest.raises(IntegrationBusinessError):
        await bnovo_provider.execute_tool(
            context,
            "bnovo_check_availability",
            {"date_from": "2026-05-01", "date_to": "2026-05-03"},
        )
    assert not [path for path in calls if "availability" in path]


async def test_validator_records_start_tier_when_paid_probe_is_denied(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/roomtypes"):
            return httpx2.Response(403, json={"error": {"code": 403, "message": "Access denied"}})
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    result = await bnovo_provider.validate_credentials({"account_id": 32145, "api_password": "secret"})
    assert result.external_account_id == "32145"
    assert result.config["tier"] == bnovo_provider.TIER_START


async def test_validator_records_professional_tier_when_paid_probe_succeeds(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/roomtypes"):
            return httpx2.Response(
                200,
                json=_wrap(
                    {
                        "room_types": [{"id": 73, "hotel_id": 24, "name": "Standard"}],
                        "meta": {"total": 1, "limit": 1, "offset": 0},
                    }
                ),
            )
        return httpx2.Response(404)

    patch_integration_client(BnovoClient, handler)
    result = await bnovo_provider.validate_credentials({"account_id": 32145, "api_password": "secret"})
    assert result.config["tier"] == bnovo_provider.TIER_PROFESSIONAL


async def test_executor_unknown_tool_raises(patch_integration_client):
    patch_integration_client(BnovoClient, lambda r: _auth_response())
    with pytest.raises(IntegrationConfigError):
        await bnovo_provider.execute_tool(_make_context(), "bnovo_does_not_exist", {})


async def test_spec_self_registers():
    registry.register(bnovo_provider.SPEC)
    spec = registry.get(IntegrationProviderEnum.BNOVO)
    assert spec.tool_prefix == "bnovo_"
    assert {t.name for t in spec.tools} == {"bnovo_check_availability", "bnovo_find_booking_by_phone"}
