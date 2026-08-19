from uuid import uuid4

import httpx2
import orjson
import pytest

from src.enums.integration import IntegrationProviderEnum
from src.integrations import registry
from src.integrations.base import IntegrationAuthError, IntegrationConfigError, IntegrationContext
from src.integrations.iiko import provider as iiko_provider
from src.integrations.iiko.client import IikoCloudClient

CUSTOMER_INFO_PATH = "/loyalty/iiko/customer/info"
CREATE_OR_UPDATE_PATH = "/loyalty/iiko/customer/create_or_update"


def _make_context(config: dict | None = None) -> IntegrationContext:
    if config is None:
        config = {"organization_id": "org-1"}
    return IntegrationContext(
        workspace_id=uuid4(),
        connection_id=uuid4(),
        provider=IntegrationProviderEnum.IIKO,
        display_name="Cafe",
        config=config,
        credentials={"api_login": "secret-login"},
    )


def _token_response() -> httpx2.Response:
    return httpx2.Response(200, json={"correlationId": "x", "token": "test-token"})


def _error_response(status: int) -> httpx2.Response:
    return httpx2.Response(
        status,
        json={"correlationId": "3fa85f64-5717-4562-b3fc-2c963f66afa6", "errorDescription": "rejected", "error": None},
    )


def _organizations_response() -> httpx2.Response:
    return httpx2.Response(200, json={"organizations": [{"id": "org-1", "name": "Cafe Pushkin"}]})


def _phones_sent(bodies: list[dict]) -> list[str]:
    return [b.get("phone", "") for b in bodies]


async def test_validator_returns_connect_result(patch_integration_client):
    probes: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/organizations"):
            return _organizations_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            probes.append(orjson.loads(request.read()))
            return httpx2.Response(200, json={})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    result = await iiko_provider.validate_credentials({"api_login": "secret-login"})
    assert result.external_account_id == "org-1"
    assert result.external_account_name == "Cafe Pushkin"
    assert result.config["organization_id"] == "org-1"
    assert result.config["organization_name"] == "Cafe Pushkin"


async def test_validator_probes_the_guests_info_group(patch_integration_client):
    probes: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/organizations"):
            return _organizations_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            probes.append(orjson.loads(request.read()))
            return httpx2.Response(200, json={})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    await iiko_provider.validate_credentials({"api_login": "secret-login"})

    assert len(probes) == 1
    assert probes[0]["organizationId"] == "org-1"
    assert probes[0]["type"] == "phone"


async def test_validator_treats_a_rejected_probe_as_group_present(patch_integration_client):
    probes: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/organizations"):
            return _organizations_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            probes.append(orjson.loads(request.read()))
            return _error_response(400)
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    result = await iiko_provider.validate_credentials({"api_login": "secret-login"})
    assert result.external_account_id == "org-1"
    assert len(probes) == 1


async def test_validator_fails_when_the_guests_info_group_is_missing(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/organizations"):
            return _organizations_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            return _error_response(401)
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    with pytest.raises(IntegrationAuthError) as exc_info:
        await iiko_provider.validate_credentials({"api_login": "secret-login"})
    assert "Guests: info" in str(exc_info.value)


async def test_validator_raises_when_no_organizations(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/organizations"):
            return httpx2.Response(200, json={"organizations": []})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    with pytest.raises(IntegrationAuthError):
        await iiko_provider.validate_credentials({"api_login": "secret-login"})


async def test_validator_rejects_blank_login(patch_integration_client):
    patch_integration_client(IikoCloudClient, lambda r: _token_response())
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.validate_credentials({"api_login": ""})


async def test_executor_find_customer_returns_full_name(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            return httpx2.Response(200, json={"id": "c-42", "name": "Анна", "surname": "Karenina"})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {"phone": "+79991234567"})
    assert "Анна" in output.text
    assert "Karenina" in output.text
    assert "c-42" in output.text


async def test_executor_find_customer_handles_no_match(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        return httpx2.Response(200, json={})

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {"phone": "+79991234567"})
    assert "не найден" in output.text.lower()


async def test_executor_find_customer_requires_phone(patch_integration_client):
    patch_integration_client(IikoCloudClient, lambda r: _token_response())
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {})


async def test_executor_find_customer_normalises_phone(patch_integration_client):
    bodies: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            bodies.append(orjson.loads(request.read()))
            return httpx2.Response(200, json={"id": "c-1", "name": "Анна"})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {"phone": "+7 (999) 123-45-67"})
    assert _phones_sent(bodies) == ["+79991234567"]


async def test_executor_find_customer_canonicalises_russian_leading_8(patch_integration_client):
    bodies: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            bodies.append(orjson.loads(request.read()))
            return httpx2.Response(200, json={"id": "c-1", "name": "Анна"})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {"phone": "89991234567"})
    assert "Анна" in output.text
    assert _phones_sent(bodies)[0] == "+79991234567"


async def test_executor_find_customer_falls_back_through_variants(patch_integration_client):
    bodies: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            body = orjson.loads(request.read())
            bodies.append(body)
            if body.get("phone") == "79991234567":
                return httpx2.Response(200, json={"id": "c-1", "name": "Анна"})
            return httpx2.Response(200, json={})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {"phone": "+79991234567"})
    assert "Анна" in output.text
    assert _phones_sent(bodies) == ["+79991234567", "79991234567"]


async def test_executor_find_customer_survives_a_rejected_variant(patch_integration_client):
    bodies: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            body = orjson.loads(request.read())
            bodies.append(body)
            if body.get("phone") == "79991234567":
                return httpx2.Response(200, json={"id": "c-1", "name": "Анна"})
            return _error_response(400)
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {"phone": "+79991234567"})
    assert "Анна" in output.text
    assert _phones_sent(bodies) == ["+79991234567", "79991234567"]


async def test_executor_find_customer_reraises_when_every_variant_is_rejected(patch_integration_client):
    bodies: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            bodies.append(orjson.loads(request.read()))
            return _error_response(400)
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(_make_context(), "iiko_find_customer", {"phone": "+79991234567"})
    assert _phones_sent(bodies) == ["+79991234567", "79991234567", "89991234567"]


async def test_executor_create_guest_returns_id(patch_integration_client):
    captured: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            return httpx2.Response(200, json={})
        if request.url.path.endswith(CREATE_OR_UPDATE_PATH):
            captured["body"] = orjson.loads(request.read())
            return httpx2.Response(200, json={"id": "guest-7"})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(
        _make_context(),
        "iiko_create_guest",
        {"first_name": "Иван", "last_name": "Петров", "phone": "+7 (999) 123-45-67"},
    )
    assert output.external_ref == "guest-7"  # the id rides external_ref; the caller must not hear it
    assert output.wrote is True
    assert captured["body"]["phone"] == "+79991234567"
    assert captured["body"]["organizationId"] == "org-1"


async def test_executor_create_guest_opts_a_new_guest_out_of_marketing(patch_integration_client):
    captured: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            return httpx2.Response(200, json={})
        if request.url.path.endswith(CREATE_OR_UPDATE_PATH):
            captured["body"] = orjson.loads(request.read())
            return httpx2.Response(200, json={"id": "guest-7"})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    await iiko_provider.execute_tool(
        _make_context(),
        "iiko_create_guest",
        {"first_name": "Иван", "last_name": "Петров", "phone": "+79991234567"},
    )

    body = captured["body"]
    assert body["name"] == "Иван"
    assert body["surName"] == "Петров"
    # Unspecified shouldReceive* defaults to true for new customers — the caller never opted in.
    assert body["shouldReceiveLoyaltyInfo"] is False
    assert body["shouldReceivePromoActionsInfo"] is False
    assert body["consentStatus"] == 0


async def test_executor_create_guest_skips_the_write_when_there_is_nothing_to_change(patch_integration_client):
    writes: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            return httpx2.Response(200, json={"id": "c-1", "name": "Анна", "surname": "Каренина"})
        if request.url.path.endswith(CREATE_OR_UPDATE_PATH):
            writes.append(request.url.path)
            return httpx2.Response(200, json={"id": "c-1"})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(
        _make_context(),
        "iiko_create_guest",
        {"first_name": "Аня", "last_name": "Иванова", "phone": "+79991234567"},
    )

    assert writes == []
    assert "уже есть" in output.text
    assert output.wrote is False  # writes_external is True for this tool, but this call wrote nothing


async def test_executor_create_guest_fills_only_the_missing_field(patch_integration_client):
    captured: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            return httpx2.Response(200, json={"id": "c-1", "name": "Анна"})
        if request.url.path.endswith(CREATE_OR_UPDATE_PATH):
            captured["body"] = orjson.loads(request.read())
            return httpx2.Response(200, json={"id": "c-1"})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    await iiko_provider.execute_tool(
        _make_context(),
        "iiko_create_guest",
        {"first_name": "Аня", "last_name": "Иванова", "phone": "+79991234567"},
    )

    body = captured["body"]
    assert "name" not in body  # the stored «Анна» is not overwritten by what the caller said
    assert body["surName"] == "Иванова"
    # Addressed by id, so a variant phone spelling cannot fork a second blank record.
    assert body["id"] == "c-1"
    # An existing guest's recorded consent is theirs, not ours to overwrite.
    assert "consentStatus" not in body
    assert "shouldReceiveLoyaltyInfo" not in body
    assert "shouldReceivePromoActionsInfo" not in body


async def test_executor_create_guest_fills_in_a_missing_name(patch_integration_client):
    lookups: list[dict] = []
    captured: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            lookups.append(orjson.loads(request.read()))
            return httpx2.Response(200, json={"id": "c-1"})
        if request.url.path.endswith(CREATE_OR_UPDATE_PATH):
            captured["body"] = orjson.loads(request.read())
            return httpx2.Response(200, json={"id": "c-1"})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    await iiko_provider.execute_tool(
        _make_context(),
        "iiko_create_guest",
        {"first_name": "Аня", "phone": "+79991234567"},
    )

    assert len(lookups) == 1
    assert captured["body"]["name"] == "Аня"
    assert "consentStatus" not in captured["body"]


async def test_executor_create_guest_survives_a_rejected_lookup(patch_integration_client):
    lookups: list[dict] = []
    captured: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith(CUSTOMER_INFO_PATH):
            lookups.append(orjson.loads(request.read()))
            return _error_response(400)
        if request.url.path.endswith(CREATE_OR_UPDATE_PATH):
            captured["body"] = orjson.loads(request.read())
            return httpx2.Response(200, json={"id": "guest-9"})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(
        _make_context(),
        "iiko_create_guest",
        {"first_name": "Аня", "phone": "+79991234567"},
    )

    assert output.external_ref == "guest-9"
    assert _phones_sent(lookups) == ["+79991234567", "79991234567", "89991234567"]
    assert captured["body"]["name"] == "Аня"
    assert captured["body"]["consentStatus"] == 0


@pytest.mark.parametrize(
    "arguments",
    [
        {"phone": "+79991234567"},  # missing first_name
        {"first_name": "Анна"},  # missing phone
    ],
)
async def test_executor_create_guest_validates_required_fields(patch_integration_client, arguments):
    patch_integration_client(IikoCloudClient, lambda r: _token_response())
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(_make_context(), "iiko_create_guest", arguments)


async def test_executor_unknown_tool_raises_config_error(patch_integration_client):
    patch_integration_client(IikoCloudClient, lambda r: _token_response())
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(_make_context(), "iiko_does_not_exist", {})


async def test_executor_missing_organization_id_raises(patch_integration_client):
    patch_integration_client(IikoCloudClient, lambda r: _token_response())
    context = _make_context(config={})  # no organization_id
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(context, "iiko_find_customer", {"phone": "+7999"})


async def test_spec_self_registers():
    registry.register(iiko_provider.SPEC)
    spec = registry.get(IntegrationProviderEnum.IIKO)
    assert spec.tool_prefix == "iiko_"
    assert {t.name for t in spec.tools} == {
        "iiko_find_customer",
        "iiko_create_guest",
        "iiko_find_free_tables",
        "iiko_book_table",
    }


RESERVE_CONTEXT = {
    "organization_id": "org-1",
    "terminal_group_ids": ["tg-1"],
    "restaurant_sections": [
        {
            "id": "sec-1",
            "name": "Основной зал",
            "tables": [
                {"id": "t-2", "name": "2", "seatingCapacity": 2, "isDeleted": False},
                {"id": "t-4", "name": "4", "seatingCapacity": 4, "isDeleted": False},
                {"id": "t-6", "name": "6", "seatingCapacity": 6, "isDeleted": False},
                {"id": "t-old", "name": "снят", "seatingCapacity": 8, "isDeleted": True},
            ],
        }
    ],
}


async def test_find_free_tables_subtracts_existing_reserves(patch_integration_client):
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/reserve/restaurant_sections_workload"):
            seen["body"] = orjson.loads(request.read())
            return httpx2.Response(200, json={"reserves": [{"id": "r1", "tableIds": ["t-4"]}]})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(
        _make_context(RESERVE_CONTEXT), "iiko_find_free_tables", {"datetime": "2026-05-01T19:00:00", "guests": 4}
    )

    assert seen["body"]["restaurantSectionIds"] == ["sec-1"]
    # "yyyy-MM-dd HH:mm:ss.fff" local to the terminal — not ISO, not UTC.
    assert seen["body"]["dateFrom"] == "2026-05-01 19:00:00.000"
    assert "t-4" not in output.text  # already reserved
    assert "t-6" in output.text  # free and big enough
    assert "t-2" not in output.text  # too small for four
    assert "t-old" not in output.text  # deleted
    assert output.wrote is False


async def test_booking_sends_the_documented_required_set(patch_integration_client):
    seen: dict = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/reserve/create"):
            seen["body"] = orjson.loads(request.read())
            return httpx2.Response(200, json={"reserveInfo": {"id": "res-9", "creationStatus": "Success"}})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(
        _make_context(RESERVE_CONTEXT),
        "iiko_book_table",
        {
            "table_id": "t-4",
            "datetime": "2026-05-01T19:00:00",
            "guests": 4,
            "name": "Дмитрий",
            "phone": "+79991234567",
        },
    )

    body = seen["body"]
    # Every field the vendor marks required — the class of defect that silently broke three providers.
    for field in ("organizationId", "customer", "phone", "durationInMinutes", "shouldRemind", "tableIds"):
        assert field in body, f"reserve/create is missing required field {field}"
    assert body["estimatedStartTime"] == "2026-05-01 19:00:00.000"
    assert body["tableIds"] == ["t-4"]
    assert body["phone"].startswith("+")  # "Must begin with symbol \"+\""
    assert body["id"]  # client-generated key, documented "Must be unique"
    assert output.wrote is True
    assert output.external_ref == "res-9"


async def test_a_rejected_booking_is_not_reported_as_confirmed(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/reserve/create"):
            return httpx2.Response(
                200,
                json={
                    "reserveInfo": {
                        "id": "res-9",
                        "creationStatus": "Error",
                        "errorInfo": {"description": "Стол уже занят"},
                    }
                },
            )
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(
        _make_context(RESERVE_CONTEXT),
        "iiko_book_table",
        {
            "table_id": "t-4",
            "datetime": "2026-05-01T19:00:00",
            "guests": 4,
            "name": "Дмитрий",
            "phone": "+79991234567",
        },
    )

    assert output.wrote is False
    assert "Стол уже занят" in output.text


async def test_a_connection_without_reserve_setup_says_so(patch_integration_client):
    patch_integration_client(IikoCloudClient, lambda r: _token_response())
    with pytest.raises(IntegrationConfigError):
        await iiko_provider.execute_tool(
            _make_context(),
            "iiko_find_free_tables",
            {"datetime": "2026-05-01T19:00:00", "guests": 2},
        )


async def test_an_unconfirmed_reserve_is_not_announced_as_booked(patch_integration_client):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/access_token"):
            return _token_response()
        if request.url.path.endswith("/reserve/create"):
            return httpx2.Response(200, json={"reserveInfo": {"id": "res-10", "creationStatus": "InProgress"}})
        return _error_response(400)

    patch_integration_client(IikoCloudClient, handler)
    output = await iiko_provider.execute_tool(
        _make_context(RESERVE_CONTEXT),
        "iiko_book_table",
        {
            "table_id": "t-4",
            "datetime": "2026-05-01T19:00:00",
            "guests": 4,
            "name": "Дмитрий",
            "phone": "+79991234567",
        },
    )

    assert "забронирован" not in output.text
    assert output.wrote is True
