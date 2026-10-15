import base64
import hashlib
import hmac
from datetime import UTC, datetime
from uuid import uuid4

import httpx2
import orjson
import pytest

from src.enums.integration import IntegrationProviderEnum
from src.integrations import registry
from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
    IntegrationNotFoundError,
    IntegrationOutcomeUnknownError,
)
from src.integrations.yclients import provider as yclients_provider
from src.integrations.yclients.client import YclientsClient
from src.integrations.yclients.provider import _run_book_appointment
from src.integrations.yclients.tools import BOOK_APPOINTMENT

PARTNER_TOKEN = "partner-tkn"
USER_TOKEN = "system-user-tkn"


def _ok(payload: dict | list) -> httpx2.Response:
    return httpx2.Response(200, json={"success": True, "data": payload, "meta": {}})


def _signed_install_query(
    salon_id: str = "42",
    salon_name: str = "Beauty Place",
    partner_token: str = PARTNER_TOKEN,
) -> dict[str, str]:
    payload = {"id": 100, "name": "Иванов А.", "email": "a@b.ru", "phone": "79991234567", "salon_name": salon_name}
    decoded = orjson.dumps(payload)
    return {
        "salon_id": salon_id,
        "user_data": base64.b64encode(decoded).decode(),
        "user_data_sign": hmac.new(partner_token.encode(), decoded, hashlib.sha256).hexdigest(),
    }


def _make_context(config: dict | None = None) -> IntegrationContext:
    return IntegrationContext(
        direction=None,
        workspace_id=uuid4(),
        connection_id=uuid4(),
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="Salon",
        config=config or {"company_id": 42, "timezone": "Europe/Moscow"},
        credentials={},
    )


def _set_yclients_env(monkeypatch) -> None:
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_USER_TOKEN", USER_TOKEN)
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_APPLICATION_ID", 7777)
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_API_KEY", "api-key-uuid")
    monkeypatch.setattr("src.config.CONFIG.PUBLIC_BASE_URL", "https://alloya.ru")


async def test_validator_refuses_manual_creds():
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.validate_credentials({"company_id": "42", "user_token": "x"})


async def test_marketplace_installer_completes(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    seen: list[tuple[str, str]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.method, request.url.path))
        if request.url.path == "/marketplace/partner/callback":
            return _ok({"installed": True})
        if request.url.path == "/api/v1/company/42/":
            return _ok({"id": 42, "title": "Beauty Place", "timezone_name": "Europe/Moscow"})
        return _ok({})

    patch_integration_client(YclientsClient, handler)
    install = await yclients_provider.install_from_marketplace(_signed_install_query())

    assert install.external_account_id == "42"
    assert install.external_account_name == "Beauty Place"
    assert install.config["company_id"] == 42
    assert install.config["application_id"] == 7777
    assert install.config["timezone"] == "Europe/Moscow"
    assert install.credentials == {}
    assert ("POST", "/marketplace/partner/callback") in seen


async def test_marketplace_installer_rejects_unsigned_query(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    with pytest.raises(IntegrationAuthError):
        await yclients_provider.install_from_marketplace({"salon_id": "42"})


async def test_marketplace_installer_rejects_bad_signature(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    query = _signed_install_query(partner_token="WRONG-TOKEN")
    with pytest.raises(IntegrationAuthError):
        await yclients_provider.install_from_marketplace(query)


async def test_marketplace_installer_rejects_invalid_base64(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    with pytest.raises(IntegrationAuthError):
        await yclients_provider.install_from_marketplace(
            {"salon_id": "42", "user_data": "not-base64!!!", "user_data_sign": "abc"}
        )


async def test_marketplace_installer_accepts_user_data_with_spaces_for_plus(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    patch_integration_client(YclientsClient, lambda r: _ok({}))
    query = _signed_install_query()
    query["user_data"] = query["user_data"].replace("+", " ")
    install = await yclients_provider.install_from_marketplace(query)
    assert install.external_account_id == "42"


async def test_marketplace_installer_accepts_urlsafe_base64(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    patch_integration_client(YclientsClient, lambda r: _ok({}))
    query = _signed_install_query()
    standard = base64.b64decode(query["user_data"])
    query["user_data"] = base64.urlsafe_b64encode(standard).decode()
    install = await yclients_provider.install_from_marketplace(query)
    assert install.external_account_id == "42"


async def test_marketplace_installer_requires_partner_config(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", "")
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.install_from_marketplace(_signed_install_query())


async def test_marketplace_installer_requires_application_id(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_APPLICATION_ID", None)
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.install_from_marketplace(_signed_install_query())


async def test_marketplace_installer_rejects_non_numeric_salon_id(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    query = _signed_install_query(salon_id="abc")
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.install_from_marketplace(query)


async def test_marketplace_installer_propagates_auth_error(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401, json={"meta": {"message": "bad partner token"}})

    patch_integration_client(YclientsClient, handler)
    with pytest.raises(IntegrationAuthError):
        await yclients_provider.install_from_marketplace(_signed_install_query())


async def test_marketplace_installer_falls_back_when_company_lookup_fails(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/marketplace/partner/callback":
            return _ok({"installed": True})
        return httpx2.Response(500, json={"meta": {"message": "boom"}})

    patch_integration_client(YclientsClient, handler)
    install = await yclients_provider.install_from_marketplace(_signed_install_query())
    assert install.external_account_name == "Beauty Place"
    assert "timezone" not in install.config


async def test_executor_search_services_returns_lines(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/v1/book_services/42"
        return _ok(
            {
                "categories": [],
                "services": [
                    {"id": 1, "title": "Маникюр", "price_min": 1500, "seance_length": 3600},
                    {"id": 2, "title": "Стрижка", "price_min": 2000, "seance_length": 1800},
                ],
            }
        )

    patch_integration_client(YclientsClient, handler)
    output = await yclients_provider.execute_tool(_make_context(), "yclients_search_services", {})
    assert "Маникюр" in output.text
    assert "Стрижка" in output.text
    assert "id=1" in output.text
    assert "1500 в валюте салона" in output.text


@pytest.mark.parametrize("query", ["маник", "педикюр"])
async def test_executor_search_services_filters_by_query(monkeypatch, patch_integration_client, query):
    _set_yclients_env(monkeypatch)

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return _ok({"services": [{"id": 1, "title": "Маникюр"}, {"id": 2, "title": "Стрижка"}]})

    patch_integration_client(YclientsClient, handler)
    output = await yclients_provider.execute_tool(_make_context(), "yclients_search_services", {"query": query})
    if query == "маник":
        assert "Маникюр" in output.text
    else:
        assert "По этому запросу услуги не найдены" in output.text
        assert "уточните название" in output.text.lower()
        assert "нет услуг для бронирования" not in output.text
    assert "Стрижка" not in output.text


@pytest.mark.parametrize("query", [None, "услуга"])
async def test_executor_search_services_discloses_a_partial_catalog(monkeypatch, patch_integration_client, query):
    _set_yclients_env(monkeypatch)
    services = [{"id": index, "title": f"Услуга {index}"} for index in range(1, 27)]
    patch_integration_client(YclientsClient, lambda r: _ok({"services": services}))
    arguments = {"query": query} if query else {}

    output = await yclients_provider.execute_tool(_make_context(), "yclients_search_services", arguments)

    assert output.text.count("id=") == 25
    assert "id=25" in output.text
    assert "id=26" not in output.text
    assert "Показаны первые 25 из 26 услуг" in output.text
    assert "уточните название" in output.text.lower()


async def test_executor_search_services_empty_returns_friendly_message(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    patch_integration_client(YclientsClient, lambda r: _ok({"services": []}))
    output = await yclients_provider.execute_tool(_make_context(), "yclients_search_services", {})
    assert "услуг" in output.text.lower()


async def test_executor_search_services_requires_user_token(monkeypatch, patch_integration_client):
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_USER_TOKEN", "")
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.execute_tool(_make_context(), "yclients_search_services", {})


async def test_executor_find_slots_returns_times(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path.startswith("/api/v1/book_times/")
        return _ok([{"time": "11:00"}, {"time": "12:30"}, {"time": "15:00"}])

    patch_integration_client(YclientsClient, handler)
    output = await yclients_provider.execute_tool(
        _make_context(), "yclients_find_available_slots", {"service_id": 1, "date": "2026-04-15"}
    )
    assert "11:00" in output.text
    assert "12:30" in output.text
    assert "15:00" in output.text


async def test_executor_find_slots_empty_returns_friendly_message(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    patch_integration_client(YclientsClient, lambda r: _ok([]))
    output = await yclients_provider.execute_tool(
        _make_context(), "yclients_find_available_slots", {"service_id": 1, "date": "2026-04-15"}
    )
    assert "слотов нет" in output.text.lower()


async def test_executor_find_slots_requires_service_and_date(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    patch_integration_client(YclientsClient, lambda r: _ok([]))
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.execute_tool(_make_context(), "yclients_find_available_slots", {"date": "2026-04-15"})


async def test_executor_book_appointment_returns_record_id(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    seen_body: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/v1/book_record/42"
        seen_body.update(orjson.loads(request.content))
        return _ok([{"id": 1, "record_id": 9999}])

    patch_integration_client(YclientsClient, handler)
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
    assert "9999" in output.text
    assert "подтверждена" in output.text.lower()
    assert output.wrote is True
    assert output.external_ref == "9999"
    assert seen_body["phone"] == "79991234567"
    assert "email" not in seen_body
    assert seen_body["fullname"] == "Иван Иванов"


async def test_executor_book_appointment_validates_required_fields(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    patch_integration_client(YclientsClient, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.execute_tool(
            _make_context(),
            "yclients_book_appointment",
            {"service_id": 1, "datetime": "2026-04-15T11:00:00"},
        )


async def test_executor_book_appointment_propagates_not_found(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    patch_integration_client(YclientsClient, lambda r: httpx2.Response(404, json={}))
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


async def test_executor_book_appointment_includes_email_when_provided(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    seen_body: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen_body.update(orjson.loads(request.content))
        return _ok([{"id": 1, "record_id": 2820023}])

    patch_integration_client(YclientsClient, handler)
    await yclients_provider.execute_tool(
        _make_context(),
        "yclients_book_appointment",
        {
            "service_id": 1,
            "datetime": "2026-04-15T11:00:00",
            "fullname": "Иван",
            "phone": "+79991234567",
            "email": "ivan@example.com",
        },
    )
    assert seen_body["email"] == "ivan@example.com"
    assert "не проверяется" in BOOK_APPOINTMENT.parameters["properties"]["email"]["description"]


@pytest.mark.parametrize(
    "yclients_message,expected_phrase",
    [
        ("Поле email обязательно для заполнения", "электронную почту"),
        ("email is required", "электронную почту"),
        ("phone_conformation enabled, smscode missing", "SMS-подтверждение"),
        ("Не передан код подтверждения", "SMS-подтверждение"),
    ],
    ids=["email-ru", "email-en", "smscode-en", "smscode-ru"],
)
async def test_executor_book_appointment_translates_known_rejections(
    monkeypatch, patch_integration_client, yclients_message, expected_phrase
):
    _set_yclients_env(monkeypatch)

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"success": False, "data": None, "meta": {"message": yclients_message}})

    patch_integration_client(YclientsClient, handler)
    output = await yclients_provider.execute_tool(
        _make_context(),
        "yclients_book_appointment",
        {
            "service_id": 1,
            "datetime": "2026-04-15T11:00:00",
            "fullname": "Иван",
            "phone": "+79991234567",
        },
    )
    assert expected_phrase in output.text
    assert output.wrote is False
    assert output.external_ref is None
    if expected_phrase == "SMS-подтверждение":
        assert "Инструмент не поддерживает ввод кода" in output.text
        assert "Передайте" not in output.text
        assert "оформят" not in output.text


async def test_executor_book_appointment_propagates_unrecognised_rejections(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"success": False, "data": None, "meta": {"message": "Internal validation X"}})

    patch_integration_client(YclientsClient, handler)
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.execute_tool(
            _make_context(),
            "yclients_book_appointment",
            {
                "service_id": 1,
                "datetime": "2026-04-15T11:00:00",
                "fullname": "Иван",
                "phone": "+79991234567",
            },
        )


async def test_executor_unknown_tool_raises_config_error(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    patch_integration_client(YclientsClient, lambda r: _ok({}))
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.execute_tool(_make_context(), "yclients_does_not_exist", {})


async def test_spec_self_registers():
    registry.register(yclients_provider.SPEC)
    spec = registry.get(IntegrationProviderEnum.YCLIENTS)
    assert spec.tool_prefix == "yclients_"
    assert {t.name for t in spec.tools} == {
        "yclients_search_services",
        "yclients_find_available_slots",
        "yclients_book_appointment",
        "yclients_find_my_appointment",
        "yclients_reschedule_appointment",
        "yclients_cancel_appointment",
    }


def _make_uninstall_context(config: dict) -> IntegrationContext:
    return IntegrationContext(
        direction=None,
        workspace_id=uuid4(),
        connection_id=uuid4(),
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="Salon",
        config=config,
        credentials={},
    )


async def test_uninstall_calls_partner_endpoint_on_happy_path(monkeypatch, patch_integration_client):
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    seen: list[tuple[str, str]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.method, request.url.path))
        return _ok({"uninstalled": True})

    patch_integration_client(YclientsClient, handler)
    await yclients_provider.uninstall_from_marketplace(
        _make_uninstall_context({"company_id": 42, "application_id": 7777})
    )
    assert ("POST", "/marketplace/salon/42/application/7777/uninstall") in seen


@pytest.mark.parametrize(
    "config",
    [
        {"application_id": 7777},
        {"company_id": 42},
        {},
    ],
    ids=["no-salon-id", "no-application-id", "no-config"],
)
async def test_uninstall_short_circuits_when_config_incomplete(monkeypatch, patch_integration_client, config):
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)
    called = False

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal called
        called = True
        return _ok({})

    patch_integration_client(YclientsClient, handler)
    await yclients_provider.uninstall_from_marketplace(_make_uninstall_context(config))
    assert called is False


async def test_uninstall_short_circuits_when_partner_token_missing(monkeypatch, patch_integration_client):
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", "")
    called = False

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal called
        called = True
        return _ok({})

    patch_integration_client(YclientsClient, handler)
    await yclients_provider.uninstall_from_marketplace(
        _make_uninstall_context({"company_id": 42, "application_id": 7777})
    )
    assert called is False


async def test_uninstall_swallows_client_errors(monkeypatch, patch_integration_client):
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", PARTNER_TOKEN)

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500, json={"meta": {"message": "boom"}})

    patch_integration_client(YclientsClient, handler)
    await yclients_provider.uninstall_from_marketplace(
        _make_uninstall_context({"company_id": 42, "application_id": 7777})
    )


async def test_book_appointment_always_sends_staff_id():
    sent: dict = {}

    class FakeClient:
        async def book_record(self, phone, fullname, email, appointments):
            sent.update({"phone": phone, "appointments": appointments})
            return {"id": 1, "record_id": 555}

    await _run_book_appointment(
        FakeClient(),
        {
            "service_id": 7,
            "datetime": "2026-04-15T11:00:00",
            "fullname": "Иван",
            "phone": "+79991234567",
        },
    )

    appointment = sent["appointments"][0]
    assert appointment["staff_id"] == 0
    assert appointment["services"] == [7]
    assert appointment["datetime"] == "2026-04-15T11:00:00"


async def test_book_appointment_keeps_a_requested_master():
    sent: dict = {}

    class FakeClient:
        async def book_record(self, phone, fullname, email, appointments):
            sent.update({"appointments": appointments})
            return {"id": 1, "record_id": 556}

    await _run_book_appointment(
        FakeClient(),
        {
            "service_id": 7,
            "staff_id": 42,
            "datetime": "2026-04-15T11:00:00",
            "fullname": "Иван",
            "phone": "+79991234567",
        },
    )
    assert sent["appointments"][0]["staff_id"] == 42


async def test_find_my_appointment_sends_the_documented_lookup(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    seen: list[tuple[str, dict]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.url.path, dict(request.url.params)))
        if request.url.path == "/api/v1/clients/42":
            return _ok([{"id": 572, "name": "Анна", "phone": "79991234567"}])
        if request.url.path == "/api/v1/records/42":
            return _ok([{"id": 9999, "datetime": "2026-05-01T15:00:00", "services": [{"title": "Стрижка"}]}])
        raise AssertionError(f"unexpected path {request.url.path}")

    patch_integration_client(YclientsClient, handler)
    output = await yclients_provider.execute_tool(
        _make_context(),
        "yclients_find_my_appointment",
        {"phone": "+79991234567"},
    )

    clients_params = next(p for path, p in seen if path == "/api/v1/clients/42")
    assert clients_params["phone"] == "79991234567"
    records_params = next(p for path, p in seen if path == "/api/v1/records/42")
    assert records_params["client_id"] == "572"
    assert "9999" in output.text
    assert "Стрижка" in output.text
    assert output.wrote is False


async def test_find_my_appointment_does_not_claim_someone_elses_booking(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/v1/clients/42":
            return _ok([{"id": 1, "name": "Пётр", "phone": "79991234500"}])
        raise AssertionError("records must not be fetched for a non-matching client")

    patch_integration_client(YclientsClient, handler)
    output = await yclients_provider.execute_tool(
        _make_context(),
        "yclients_find_my_appointment",
        {"phone": "+79991234567"},
    )

    assert "нет" in output.text.lower()


async def test_reschedule_sends_a_put_to_the_documented_transfer_endpoint(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    monkeypatch.setattr("src.utils.time_utils.utcnow", lambda: datetime(2026, 1, 1, tzinfo=UTC))
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = orjson.loads(request.content)
        return _ok({"id": 9999, "date": receipt})

    patch_integration_client(YclientsClient, handler)
    for timezone, offset in (("Europe/Moscow", "+03:00"), ("Asia/Yekaterinburg", "+05:00")):
        local = f"2026-05-02T11:00:00{offset}"
        instant = datetime.fromisoformat(local)
        utc = instant.astimezone(UTC).isoformat()
        for requested in ("2026-05-02T11:00:00", local, utc):
            for receipt in ("2026-05-02 11:00:00", local, utc, int(instant.timestamp()), instant.timestamp()):
                output = await yclients_provider.execute_tool(
                    _make_context({"company_id": 42, "timezone": timezone}),
                    "yclients_reschedule_appointment",
                    {"record_id": 9999, "datetime": requested},
                )
                assert seen["method"] == "PUT"
                assert seen["path"] == "/api/v1/book_record/42/9999"
                assert seen["body"] == {"datetime": local}
                assert output.wrote is True, (timezone, requested, receipt)
                assert output.external_ref == "9999"
                assert "2026-05-02 11:00" in output.text


async def test_reschedule_requires_branch_timezone_and_valid_future_time_before_write(
    monkeypatch,
    patch_integration_client,
):
    _set_yclients_env(monkeypatch)
    monkeypatch.setattr("src.utils.time_utils.utcnow", lambda: datetime(2026, 1, 1, tzinfo=UTC))
    seen = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return _ok({"id": 9999, "date": "2026-05-02T11:00:00+03:00"})

    patch_integration_client(YclientsClient, handler)
    for timezone in (None, "", "0", "Not/AZone", "/Europe/Moscow", 3, {}):
        for requested in ("2026-05-02T11:00:00", "2026-05-02T11:00:00+03:00"):
            with pytest.raises(IntegrationConfigError):
                await yclients_provider.execute_tool(
                    _make_context({"company_id": 42, "timezone": timezone}),
                    "yclients_reschedule_appointment",
                    {"record_id": 9999, "datetime": requested},
                )
            assert seen == []
    for requested in ("not-a-date", "2025-12-31T11:00:00", "2026-05-02", "20260502", "2026-W18-6"):
        with pytest.raises(IntegrationConfigError):
            await yclients_provider.execute_tool(
                _make_context(),
                "yclients_reschedule_appointment",
                {"record_id": 9999, "datetime": requested},
            )
        assert seen == []


async def test_cancel_sends_a_delete_and_reports_the_write(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        return httpx2.Response(204)

    patch_integration_client(YclientsClient, handler)
    output = await yclients_provider.execute_tool(_make_context(), "yclients_cancel_appointment", {"record_id": 9999})

    assert seen["method"] == "DELETE"
    assert seen["path"] == "/api/v1/record/42/9999"
    assert output.wrote is True
    assert "отменена" in output.text


async def test_reschedule_does_not_confirm_a_time_the_salon_never_echoed(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    monkeypatch.setattr("src.utils.time_utils.utcnow", lambda: datetime(2026, 1, 1, tzinfo=UTC))
    seen = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return _ok({"id": 9999, "date": receipt})

    patch_integration_client(YclientsClient, handler)
    wrong_epoch = int(datetime.fromisoformat("2026-05-02T12:00:00+03:00").timestamp())
    for receipt in (None, False, "invalid", "2026-05-02T12:00:00+03:00", "2026-05-02T11:00:00+02:00", wrong_epoch):
        seen.clear()
        with pytest.raises(IntegrationOutcomeUnknownError):
            await yclients_provider.execute_tool(
                _make_context(),
                "yclients_reschedule_appointment",
                {"record_id": 9999, "datetime": "2026-05-02T11:00:00"},
            )
        assert len(seen) == 1, receipt
