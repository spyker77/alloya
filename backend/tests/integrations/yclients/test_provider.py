from uuid import uuid4

import httpx
import pytest

from src.enums.integration import IntegrationProviderEnum
from src.integrations import registry
from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
    IntegrationNotFoundError,
)
from src.integrations.yclients import provider as yclients_provider
from src.integrations.yclients.client import YclientsClient


def _ok(payload: dict | list) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": payload, "meta": {}})


def _patch_client(monkeypatch, handler):
    transport = httpx.MockTransport(handler)
    real_init = YclientsClient.__init__

    def _wrapped(self, *args, **kwargs):
        kwargs["transport"] = transport
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(YclientsClient, "__init__", _wrapped)


def _make_context(config: dict | None = None) -> IntegrationContext:
    return IntegrationContext(
        workspace_id=uuid4(),
        connection_id=uuid4(),
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="Salon",
        config=config or {"company_id": 42, "timezone": "Europe/Moscow"},
        credentials={"user_token": "user-tkn", "company_id": 42},
    )


async def test_validator_returns_connect_result(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/company/42"
        return _ok({"id": 42, "title": "Beauty Place", "timezone_name": "Europe/Moscow"})

    _patch_client(monkeypatch, handler)
    result = await yclients_provider.validate_credentials({"company_id": "42", "user_token": "user-tkn"})
    assert result.external_account_id == "42"
    assert result.external_account_name == "Beauty Place"
    assert result.config["company_id"] == 42
    assert result.config["timezone"] == "Europe/Moscow"


async def test_validator_rejects_missing_user_token(monkeypatch):
    _patch_client(monkeypatch, lambda r: _ok({"id": 1, "title": "x"}))
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.validate_credentials({"company_id": 1, "user_token": ""})


async def test_validator_rejects_non_numeric_company_id(monkeypatch):
    _patch_client(monkeypatch, lambda r: _ok({"id": 1, "title": "x"}))
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.validate_credentials({"company_id": "abc", "user_token": "t"})


async def test_validator_propagates_auth_error(monkeypatch):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"meta": {"message": "bad token"}})

    _patch_client(monkeypatch, handler)
    with pytest.raises(IntegrationAuthError):
        await yclients_provider.validate_credentials({"company_id": 1, "user_token": "t"})


async def test_executor_search_services_returns_lines(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert "/services" in request.url.path
        return _ok(
            [
                {"id": 1, "title": "Маникюр", "price_min": 1500, "seance_length": 3600},
                {"id": 2, "title": "Стрижка", "price_min": 2000, "seance_length": 1800},
            ]
        )

    _patch_client(monkeypatch, handler)
    output = await yclients_provider.execute_tool(
        _make_context(),
        "yclients_search_services",
        {},
    )
    assert "Маникюр" in output
    assert "Стрижка" in output
    assert "id=1" in output
    assert "1500 ₽" in output


async def test_executor_search_services_filters_by_query(monkeypatch):
    def handler(_request: httpx.Request) -> httpx.Response:
        return _ok(
            [
                {"id": 1, "title": "Маникюр"},
                {"id": 2, "title": "Стрижка"},
            ]
        )

    _patch_client(monkeypatch, handler)
    output = await yclients_provider.execute_tool(
        _make_context(),
        "yclients_search_services",
        {"query": "маник"},
    )
    assert "Маникюр" in output
    assert "Стрижка" not in output


async def test_executor_search_services_empty_returns_friendly_message(monkeypatch):
    _patch_client(monkeypatch, lambda r: _ok([]))
    output = await yclients_provider.execute_tool(
        _make_context(),
        "yclients_search_services",
        {},
    )
    assert "услуг" in output.lower()


async def test_executor_find_slots_returns_times(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert "/book_times/" in request.url.path
        return _ok([{"time": "11:00"}, {"time": "12:30"}, {"time": "15:00"}])

    _patch_client(monkeypatch, handler)
    output = await yclients_provider.execute_tool(
        _make_context(),
        "yclients_find_available_slots",
        {"service_id": 1, "date": "2026-04-15"},
    )
    assert "11:00" in output
    assert "12:30" in output
    assert "15:00" in output


async def test_executor_find_slots_empty_returns_friendly_message(monkeypatch):
    _patch_client(monkeypatch, lambda r: _ok([]))
    output = await yclients_provider.execute_tool(
        _make_context(),
        "yclients_find_available_slots",
        {"service_id": 1, "date": "2026-04-15"},
    )
    assert "слотов нет" in output.lower()


async def test_executor_find_slots_requires_service_and_date(monkeypatch):
    _patch_client(monkeypatch, lambda r: _ok([]))
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.execute_tool(
            _make_context(),
            "yclients_find_available_slots",
            {"date": "2026-04-15"},
        )


async def test_executor_book_appointment_returns_record_id(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert "/book_record/" in request.url.path
        return _ok([{"id": 9999}])

    _patch_client(monkeypatch, handler)
    output = await yclients_provider.execute_tool(
        _make_context(),
        "yclients_book_appointment",
        {
            "service_id": 1,
            "datetime": "2026-04-15T11:00:00",
            "fullname": "Иван Иванов",
            "phone": "+79991234567",
        },
    )
    assert "9999" in output
    assert "подтверждена" in output.lower()


async def test_executor_book_appointment_validates_required_fields(monkeypatch):
    _patch_client(monkeypatch, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.execute_tool(
            _make_context(),
            "yclients_book_appointment",
            {"service_id": 1, "datetime": "2026-04-15T11:00:00"},
        )


async def test_executor_book_appointment_propagates_not_found(monkeypatch):
    _patch_client(monkeypatch, lambda r: httpx.Response(404, json={}))
    with pytest.raises(IntegrationNotFoundError):
        await yclients_provider.execute_tool(
            _make_context(),
            "yclients_book_appointment",
            {
                "service_id": 1,
                "datetime": "2026-04-15T11:00:00",
                "fullname": "X",
                "phone": "+79991234567",
            },
        )


async def test_executor_unknown_tool_raises_config_error(monkeypatch):
    _patch_client(monkeypatch, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.execute_tool(
            _make_context(),
            "yclients_does_not_exist",
            {},
        )


async def test_spec_self_registers():
    registry.register(yclients_provider.SPEC)
    spec = registry.get(IntegrationProviderEnum.YCLIENTS)
    assert spec.tool_prefix == "yclients_"
    assert {t.name for t in spec.tools} == {
        "yclients_search_services",
        "yclients_find_available_slots",
        "yclients_book_appointment",
    }
