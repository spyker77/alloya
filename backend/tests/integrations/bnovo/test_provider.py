from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest

from src.enums.integration import IntegrationProviderEnum
from src.integrations import registry
from src.integrations.base import (
    IntegrationConfigError,
    IntegrationContext,
)
from src.integrations.bnovo import provider as bnovo_provider
from src.integrations.bnovo.client import BnovoClient


def _auth_response(token: str = "test-jwt") -> httpx.Response:
    return httpx.Response(
        200,
        json={"data": {"access_token": token, "token_type": "bearer", "expires_in": 86400}},
    )


def _wrap(payload: dict) -> dict:
    return {"data": payload}


def _patch_client(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    real_init = BnovoClient.__init__

    def _wrapped(self, *args, **kwargs):
        kwargs["transport"] = transport
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(BnovoClient, "__init__", _wrapped)


def _make_context(config: dict | None = None) -> IntegrationContext:
    return IntegrationContext(
        workspace_id=uuid4(),
        connection_id=uuid4(),
        provider=IntegrationProviderEnum.BNOVO,
        display_name="Test Hotel",
        config=config or {"account_id": 32145},
        credentials={"account_id": 32145, "api_password": "secret"},
    )


async def test_validator_returns_connect_result_with_hotel_id(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/roomtypes"):
            return httpx.Response(
                200,
                json=_wrap(
                    {
                        "room_types": [{"id": 73, "hotel_id": 24, "name": "Standard"}],
                        "meta": {"total": 1, "limit": 1, "offset": 0},
                    }
                ),
            )
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    result = await bnovo_provider.validate_credentials({"account_id": 32145, "api_password": "secret"})
    assert result.external_account_id == "32145"
    assert "24" in result.external_account_name
    assert result.config["account_id"] == 32145


async def test_validator_falls_back_when_room_types_empty(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/roomtypes"):
            return httpx.Response(200, json=_wrap({"room_types": [], "meta": {}}))
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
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
async def test_validator_rejects_bad_credentials(monkeypatch, credentials):
    _patch_client(monkeypatch, lambda r: _auth_response())
    with pytest.raises(IntegrationConfigError):
        await bnovo_provider.validate_credentials(credentials)


async def test_check_availability_returns_free_room_types(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/availability/roomtypes"):
            return httpx.Response(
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
            return httpx.Response(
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
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_check_availability",
        {"date_from": "2026-05-01", "date_to": "2026-05-03"},
    )
    # Стандарт is the only room type with non-zero min availability (3 left).
    assert "Стандарт" in output
    assert "3" in output
    assert "Делюкс" not in output


async def test_check_availability_handles_no_free_rooms(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/availability/roomtypes"):
            return httpx.Response(200, json=_wrap({}))
        if request.url.path.endswith("/api/v1/roomtypes"):
            return httpx.Response(200, json=_wrap({"room_types": [], "meta": {}}))
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_check_availability",
        {"date_from": "2026-05-01", "date_to": "2026-05-03"},
    )
    assert "свободных" in output.lower()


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
async def test_check_availability_validates_dates(monkeypatch, arguments):
    _patch_client(monkeypatch, lambda r: _auth_response())
    with pytest.raises(IntegrationConfigError):
        await bnovo_provider.execute_tool(_make_context(), "bnovo_check_availability", arguments)


async def test_find_booking_by_phone_matches_on_last_10_digits(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/bookings"):
            return httpx.Response(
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
                                    # Bnovo stores phones with formatting; the
                                    # client must normalise both sides.
                                    "phone": "+7(901)123-34-56",
                                },
                                "dates": {"arrival": "2026-05-10 14:00:00+03", "departure": "2026-05-12 12:00:00+03"},
                            },
                        ],
                        "meta": {"total": 2},
                    }
                ),
            )
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_find_booking_by_phone",
        {"phone": "+79011233456"},
    )
    assert "BNV-777" in output
    assert "Анна" in output
    assert "2026-05-10" in output
    assert "Lux 12" in output


async def test_find_booking_by_phone_handles_no_match(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/bookings"):
            return httpx.Response(200, json=_wrap({"bookings": [], "meta": {"total": 0}}))
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    output = await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_find_booking_by_phone",
        {"phone": "+79991234567"},
    )
    assert "не нашлось" in output.lower()


async def test_find_booking_by_phone_uses_default_date_window(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/v1/auth"):
            return _auth_response()
        if request.url.path.endswith("/api/v1/bookings"):
            seen["params"] = dict(request.url.params)
            return httpx.Response(200, json=_wrap({"bookings": [], "meta": {}}))
        return httpx.Response(404)

    _patch_client(monkeypatch, handler)
    await bnovo_provider.execute_tool(
        _make_context(),
        "bnovo_find_booking_by_phone",
        {"phone": "+79991234567"},
    )
    today = datetime.now(UTC).date()
    assert seen["params"]["date_from"] == (today - timedelta(days=30)).isoformat()
    assert seen["params"]["date_to"] == (today + timedelta(days=60)).isoformat()
    assert seen["params"]["data_type"] == "checkmate"


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"phone": ""},
        {"phone": "no-digits"},
    ],
)
async def test_find_booking_by_phone_validates_phone(monkeypatch, arguments):
    _patch_client(monkeypatch, lambda r: _auth_response())
    with pytest.raises(IntegrationConfigError):
        await bnovo_provider.execute_tool(_make_context(), "bnovo_find_booking_by_phone", arguments)


async def test_executor_unknown_tool_raises(monkeypatch):
    _patch_client(monkeypatch, lambda r: _auth_response())
    with pytest.raises(IntegrationConfigError):
        await bnovo_provider.execute_tool(_make_context(), "bnovo_does_not_exist", {})


async def test_spec_self_registers():
    registry.register(bnovo_provider.SPEC)
    spec = registry.get(IntegrationProviderEnum.BNOVO)
    assert spec.tool_prefix == "bnovo_"
    assert {t.name for t in spec.tools} == {
        "bnovo_check_availability",
        "bnovo_find_booking_by_phone",
    }
