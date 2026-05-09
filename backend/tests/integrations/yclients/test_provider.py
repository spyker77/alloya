import base64
import hashlib
import hmac
import json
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

PARTNER_TOKEN = "partner-tkn"
USER_TOKEN = "system-user-tkn"


def _ok(payload: dict | list) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": payload, "meta": {}})


def _signed_install_query(
    salon_id: str = "42",
    salon_name: str = "Beauty Place",
    partner_token: str = PARTNER_TOKEN,
) -> dict[str, str]:
    payload = {"id": 100, "name": "Иванов А.", "email": "a@b.ru", "phone": "79991234567", "salon_name": salon_name}
    decoded = json.dumps(payload).encode()
    return {
        "salon_id": salon_id,
        "user_data": base64.b64encode(decoded).decode(),
        "user_data_sign": hmac.new(partner_token.encode(), decoded, hashlib.sha256).hexdigest(),
    }


def _make_context(config: dict | None = None) -> IntegrationContext:
    return IntegrationContext(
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

    def handler(request: httpx.Request) -> httpx.Response:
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
    assert install.credentials == {}  # No per-install credentials — auth via YCLIENTS_USER_TOKEN.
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
    # '+' decodes to space in form-urlencoded queries; verifier must tolerate it.
    patch_integration_client(YclientsClient, lambda r: _ok({}))
    query = _signed_install_query()
    query["user_data"] = query["user_data"].replace("+", " ")
    install = await yclients_provider.install_from_marketplace(query)
    assert install.external_account_id == "42"


async def test_marketplace_installer_accepts_urlsafe_base64(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    # URL-safe base64 ('-' '_') must verify the same as standard base64.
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

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"meta": {"message": "bad partner token"}})

    patch_integration_client(YclientsClient, handler)
    with pytest.raises(IntegrationAuthError):
        await yclients_provider.install_from_marketplace(_signed_install_query())


async def test_marketplace_installer_falls_back_when_company_lookup_fails(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)

    # Timezone lookup is best-effort; install should still succeed if get_company errors out.
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/marketplace/partner/callback":
            return _ok({"installed": True})
        return httpx.Response(500, json={"meta": {"message": "boom"}})

    patch_integration_client(YclientsClient, handler)
    install = await yclients_provider.install_from_marketplace(_signed_install_query())
    assert install.external_account_name == "Beauty Place"
    assert "timezone" not in install.config


async def test_executor_search_services_returns_lines(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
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
    assert "Маникюр" in output
    assert "Стрижка" in output
    assert "id=1" in output
    assert "1500 ₽" in output


async def test_executor_search_services_filters_by_query(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)

    def handler(_request: httpx.Request) -> httpx.Response:
        return _ok({"services": [{"id": 1, "title": "Маникюр"}, {"id": 2, "title": "Стрижка"}]})

    patch_integration_client(YclientsClient, handler)
    output = await yclients_provider.execute_tool(_make_context(), "yclients_search_services", {"query": "маник"})
    assert "Маникюр" in output
    assert "Стрижка" not in output


async def test_executor_search_services_empty_returns_friendly_message(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    patch_integration_client(YclientsClient, lambda r: _ok({"services": []}))
    output = await yclients_provider.execute_tool(_make_context(), "yclients_search_services", {})
    assert "услуг" in output.lower()


async def test_executor_search_services_requires_user_token(monkeypatch, patch_integration_client):
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_USER_TOKEN", "")
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.execute_tool(_make_context(), "yclients_search_services", {})


async def test_executor_find_slots_returns_times(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.startswith("/api/v1/book_times/")
        return _ok([{"time": "11:00"}, {"time": "12:30"}, {"time": "15:00"}])

    patch_integration_client(YclientsClient, handler)
    output = await yclients_provider.execute_tool(
        _make_context(), "yclients_find_available_slots", {"service_id": 1, "date": "2026-04-15"}
    )
    assert "11:00" in output
    assert "12:30" in output
    assert "15:00" in output


async def test_executor_find_slots_empty_returns_friendly_message(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    patch_integration_client(YclientsClient, lambda r: _ok([]))
    output = await yclients_provider.execute_tool(
        _make_context(), "yclients_find_available_slots", {"service_id": 1, "date": "2026-04-15"}
    )
    assert "слотов нет" in output.lower()


async def test_executor_find_slots_requires_service_and_date(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    patch_integration_client(YclientsClient, lambda r: _ok([]))
    with pytest.raises(IntegrationConfigError):
        await yclients_provider.execute_tool(_make_context(), "yclients_find_available_slots", {"date": "2026-04-15"})


async def test_executor_book_appointment_returns_record_id(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)
    seen_body: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/v1/book_record/42"
        seen_body.update(json.loads(request.content))
        return _ok([{"id": 9999}])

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
    assert "9999" in output
    assert "подтверждена" in output.lower()
    # YCLIENTS wants phone sans "+"; email is omitted (not empty) for salons that don't enforce it.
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
    patch_integration_client(YclientsClient, lambda r: httpx.Response(404, json={}))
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

    def handler(request: httpx.Request) -> httpx.Response:
        seen_body.update(json.loads(request.content))
        return _ok([{"id": 1}])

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

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": False, "data": None, "meta": {"message": yclients_message}})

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
    assert expected_phrase in output


async def test_executor_book_appointment_propagates_unrecognised_rejections(monkeypatch, patch_integration_client):
    _set_yclients_env(monkeypatch)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": False, "data": None, "meta": {"message": "Internal validation X"}})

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
    }


def _make_uninstall_context(config: dict) -> IntegrationContext:
    return IntegrationContext(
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

    def handler(request: httpx.Request) -> httpx.Response:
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

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return _ok({})

    patch_integration_client(YclientsClient, handler)
    await yclients_provider.uninstall_from_marketplace(_make_uninstall_context(config))
    assert called is False


async def test_uninstall_short_circuits_when_partner_token_missing(monkeypatch, patch_integration_client):
    monkeypatch.setattr("src.config.CONFIG.YCLIENTS_PARTNER_TOKEN", "")
    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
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

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"meta": {"message": "boom"}})

    patch_integration_client(YclientsClient, handler)
    await yclients_provider.uninstall_from_marketplace(
        _make_uninstall_context({"company_id": 42, "application_id": 7777})
    )
