from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx2
import orjson
import pytest

from src.enums.integration import IntegrationOutcomeStatusEnum, IntegrationProviderEnum
from src.enums.telephony import CallDirectionEnum
from src.integrations.amocrm.client import AmocrmClient
from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
    IntegrationOutcome,
    IntegrationOutcomeUnknownError,
    IntegrationTransientError,
)
from src.integrations.bitrix24 import provider as bitrix24
from src.integrations.bitrix24.client import Bitrix24Client
from src.integrations.bnovo import provider as bnovo
from src.integrations.bnovo.client import BnovoClient
from src.integrations.iiko import provider as iiko
from src.integrations.iiko.client import IikoCloudClient
from src.integrations.retailcrm import provider as retailcrm
from src.integrations.retailcrm.client import RetailcrmClient
from src.integrations.yclients import provider as yclients
from src.integrations.yclients.client import YclientsClient

WEBHOOK = "https://acme.bitrix24.ru/rest/12/abcdef0123456789/"


def context(provider, config):
    return IntegrationContext(uuid4(), uuid4(), provider, "Test", config, {}, None)


def test_outcome_status_is_the_single_source_for_compatibility_flags():
    outcomes = [
        (IntegrationOutcome.read("read"), False, False, False),
        (IntegrationOutcome.written("confirmed", "42"), True, False, False),
        (IntegrationOutcome.accepted("accepted", "42"), True, False, False),
        (IntegrationOutcome.unknown("unknown", "42"), False, True, False),
        (IntegrationOutcome.declined("declined"), False, True, False),
        (IntegrationOutcome.blocked("blocked"), False, False, True),
        (IntegrationOutcome.readback_required("readback", ("phone",)), False, False, False),
    ]
    assert {outcome.status for outcome, *_ in outcomes} == set(IntegrationOutcomeStatusEnum)
    for outcome, wrote, failed, blocked in outcomes:
        assert (outcome.wrote, outcome.failed, outcome.action_blocked) == (wrote, failed, blocked)
        assert not {"wrote", "failed", "action_blocked"}.intersection(vars(outcome))


@pytest.mark.parametrize("receipt", [True, False, 0, -1, 2.5, "-1", None, {}, []])
async def test_crm_write_ids_are_not_coerced_into_success(receipt):
    requests = []

    def transport(payload):
        def handle(request):
            requests.append(request)
            return httpx2.Response(200, json=payload)

        return httpx2.MockTransport(handle)

    amo = AmocrmClient("acme", "token", transport=transport([{"id": receipt, "merged": False}]))
    retail = RetailcrmClient("acme", "token", transport=transport({"success": True, "id": receipt}))
    for operation, args in [(amo.create_lead, {"name": "Test"}), (retail.create_customer_task, {"text": "Test"})]:
        with pytest.raises(IntegrationOutcomeUnknownError):
            await operation(args)
    with pytest.raises(IntegrationOutcomeUnknownError):
        await retail.create_order({"firstName": "Test"}, "main")
    assert len(requests) == 3


async def test_yclients_uses_persistent_record_id_and_does_not_accept_an_echo_only():
    record = {"id": 1, "record_id": 2820023, "record_hash": "booking-hash"}

    def handle(request):
        body = orjson.loads(request.content)
        assert body["appointments"][0]["id"] == 1
        return httpx2.Response(200, json={"success": True, "data": [record]})

    client = YclientsClient("user", "partner", 42, transport=httpx2.MockTransport(handle))
    args = {"service_id": 7, "datetime": "2026-10-01T10:00:00+03:00", "fullname": "Иван", "phone": "+79991234567"}
    outcome = await yclients._run_book_appointment(client, args)
    assert outcome.external_ref == "2820023"
    assert outcome.status == IntegrationOutcomeStatusEnum.CONFIRMED
    record.pop("record_id")
    with pytest.raises(IntegrationOutcomeUnknownError):
        await yclients._run_book_appointment(client, args)


@pytest.mark.parametrize("returned", [None, "2026-10-01T11:00:00+03:00", False])
async def test_yclients_reschedule_requires_matching_confirmation(returned, monkeypatch):
    monkeypatch.setattr("src.utils.time_utils.utcnow", lambda: datetime(2026, 1, 1, tzinfo=UTC))
    client = YclientsClient(
        "user",
        "partner",
        42,
        transport=httpx2.MockTransport(
            lambda request: httpx2.Response(200, json={"success": True, "data": {"id": 9, "date": returned}})
        ),
    )
    with pytest.raises(IntegrationOutcomeUnknownError):
        await yclients._run_reschedule_appointment(
            client,
            {"record_id": 9, "datetime": "2026-10-01T10:00:00+03:00"},
            context(IntegrationProviderEnum.YCLIENTS, {"timezone": "Europe/Moscow"}),
        )


@pytest.mark.parametrize("returned", ["2026-10-01T10:00:00+03:00", 1790838000])
async def test_yclients_reschedule_accepts_documented_date_representations(returned, monkeypatch):
    monkeypatch.setattr("src.utils.time_utils.utcnow", lambda: datetime(2026, 1, 1, tzinfo=UTC))
    client = YclientsClient(
        "user",
        "partner",
        42,
        transport=httpx2.MockTransport(
            lambda request: httpx2.Response(200, json={"success": True, "data": {"id": 9, "date": returned}})
        ),
    )
    result = await yclients._run_reschedule_appointment(
        client,
        {"record_id": 9, "datetime": "2026-10-01T10:00:00+03:00"},
        context(IntegrationProviderEnum.YCLIENTS, {"timezone": "Europe/Moscow"}),
    )
    assert result.status == IntegrationOutcomeStatusEnum.CONFIRMED
    assert result.external_ref == "9"
    assert "2026-10-01 10:00" in result.text


@pytest.mark.parametrize(
    "direction,wire", [(CallDirectionEnum.INCOMING, 1), (CallDirectionEnum.OUTGOING, 2), (None, None)]
)
async def test_bitrix_call_note_uses_only_captured_direction(direction, wire):
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.path.endswith("crm.duplicate.findbycomm.json"):
            return httpx2.Response(200, json={"result": {"CONTACT": [9]}})
        assert orjson.loads(request.content)["fields"]["DIRECTION"] == wire
        return httpx2.Response(200, json={"result": 502})

    client = Bitrix24Client(WEBHOOK, transport=httpx2.MockTransport(handle))
    ctx = replace(context(IntegrationProviderEnum.BITRIX24, {}), direction=direction)
    args = {"subject": "Звонок", "description": "Произвольное описание исходящего звонка", "phone": "+79991234567"}
    if wire is None:
        with pytest.raises(IntegrationConfigError):
            await bitrix24._run_log_call_note(client, ctx, args)
        assert requests == []
    else:
        result = await bitrix24._run_log_call_note(client, ctx, args)
        assert result.external_ref == "502"
        assert len(requests) == 2


async def test_retail_lookup_pages_within_the_selected_shop_and_keeps_country_identity():
    requests = []

    def handle(request):
        requests.append(request)
        assert request.url.params["filter[sites][]"] == "main"
        page = int(request.url.params["page"])
        rows = (
            [{"id": 1, "phones": [{"number": "+19991234567"}]}]
            if page == 1
            else [{"id": 2, "phones": [{"number": "+79991234567"}]}]
        )
        return httpx2.Response(200, json={"success": True, "customers": rows, "pagination": {"totalPageCount": 2}})

    client = RetailcrmClient("acme", " token ", transport=httpx2.MockTransport(handle))
    found = await client.find_customer_by_phone("+79991234567", "main")
    assert found["id"] == 2
    assert len(requests) == 2
    assert all(request.url.params["apiKey"] == "token" for request in requests)
    assert retailcrm._order_belongs_to({"customer": found}, "+79991234567")
    assert not retailcrm._order_belongs_to({"customer": found}, "+19991234567")


@pytest.mark.parametrize("value", ["1", "+19991234567"])
async def test_bnovo_does_not_disclose_booking_for_suffix_or_other_country(value):
    booking = {"id": 1, "customer": {"phone": "+79991234567", "name": "Private"}}
    assert bnovo._match_booking([booking], bnovo._normalise_phone(value)) is None
    if value == "1":
        client = AsyncMock()
        with pytest.raises(IntegrationConfigError):
            await bnovo._run_find_booking_by_phone(client, context(IntegrationProviderEnum.BNOVO, {}), {"phone": value})
        client.list_bookings.assert_not_awaited()


async def test_bnovo_does_not_infer_professional_access_after_failed_probe(monkeypatch):
    monkeypatch.setattr(BnovoClient, "_ensure_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(BnovoClient, "list_room_types", AsyncMock(side_effect=IntegrationTransientError("upstream")))
    with pytest.raises(IntegrationTransientError):
        await bnovo.validate_credentials({"account_id": 42, "api_password": "password"})


@pytest.mark.parametrize("selected", [None, "org-b", "not-permitted"])
async def test_iiko_requires_a_unique_permitted_organization(monkeypatch, selected):
    monkeypatch.setattr(
        IikoCloudClient,
        "list_organizations",
        AsyncMock(return_value=[{"id": "org-a"}, {"id": "org-b"}]),
    )
    monkeypatch.setattr(IikoCloudClient, "find_customer_by_phone", AsyncMock(return_value=None))
    monkeypatch.setattr(IikoCloudClient, "list_terminal_groups", AsyncMock(return_value=["tg-1"]))
    monkeypatch.setattr(IikoCloudClient, "list_restaurant_sections", AsyncMock(return_value=[{"id": "sec-1"}]))
    credentials = {"api_key": "key", "app_id": "app", "client_secret": "secret", "organization_id": selected}
    if selected == "org-b":
        result = await iiko.validate_credentials(credentials)
        assert result.external_account_id == selected
    else:
        with pytest.raises(IntegrationConfigError):
            await iiko.validate_credentials(credentials)


@pytest.mark.parametrize(
    "selection", [{}, {"site_code": "other", "performer_id": 2}, {"site_code": "main", "performer_id": 9}]
)
async def test_retail_setup_does_not_guess_shop_or_assignee(monkeypatch, selection):
    monkeypatch.setattr(
        RetailcrmClient,
        "get_credentials",
        AsyncMock(
            return_value={
                "success": True,
                "scopes": list(retailcrm.REQUIRED_SCOPES),
                "siteAccess": "access_selective",
                "sitesAvailable": ["main"],
            }
        ),
    )
    monkeypatch.setattr(RetailcrmClient, "list_sites", AsyncMock(return_value=[{"code": "main"}, {"code": "other"}]))
    monkeypatch.setattr(
        RetailcrmClient,
        "list_manager_users",
        AsyncMock(
            return_value=[{"id": 1, "active": True, "isManager": True}, {"id": 2, "active": True, "isManager": True}]
        ),
    )
    with pytest.raises(IntegrationConfigError):
        await retailcrm.validate_credentials({"subdomain": "acme", "api_key": "token", **selection})


async def test_retail_setup_accepts_only_the_explicit_permitted_pair(monkeypatch):
    monkeypatch.setattr(
        RetailcrmClient,
        "get_credentials",
        AsyncMock(
            return_value={
                "success": True,
                "scopes": list(retailcrm.REQUIRED_SCOPES),
                "siteAccess": "access_selective",
                "sitesAvailable": ["main"],
            }
        ),
    )
    monkeypatch.setattr(RetailcrmClient, "list_sites", AsyncMock(return_value=[{"code": "other"}, {"code": "main"}]))
    monkeypatch.setattr(
        RetailcrmClient,
        "list_manager_users",
        AsyncMock(
            return_value=[{"id": 1, "active": True, "isManager": True}, {"id": 2, "active": True, "isManager": True}]
        ),
    )
    monkeypatch.setattr(RetailcrmClient, "list_status_names", AsyncMock(return_value={}))
    result = await retailcrm.validate_credentials(
        {"subdomain": "acme", "api_key": "token", "site_code": "main", "performer_id": 2}
    )
    assert result.config["site_code"] == "main"
    assert result.config["performer_id"] == 2


async def test_retail_setup_does_not_accept_missing_scope_metadata(monkeypatch):
    monkeypatch.setattr(RetailcrmClient, "get_credentials", AsyncMock(return_value={"success": True}))
    with pytest.raises(IntegrationAuthError):
        await retailcrm.validate_credentials({"subdomain": "acme", "api_key": "token"})


async def test_iiko_uses_current_three_credential_authentication(token_cache_backend):
    requests = []
    app_id = "8ea0fd72-675b-49b0-b6c6-2218b3d49d2e"
    organization_id = "cbdc4ee8-893a-427c-8e62-6f27420d870b"

    def handle(request):
        requests.append(request)
        if request.url.path == "/api/v2/access_token":
            assert orjson.loads(request.content) == {
                "apiKey": "restaurant-key",
                "appId": app_id,
                "clientSecret": "app-secret",
            }
            return httpx2.Response(200, json={"token": "session-token"})
        assert request.url.path == "/api/1/organizations"
        assert request.headers["Authorization"] == "Bearer session-token"
        return httpx2.Response(200, json={"organizations": [{"id": organization_id}]})

    client = IikoCloudClient(" restaurant-key ", app_id, " app-secret ", transport=httpx2.MockTransport(handle))
    assert await client.list_organizations() == [{"id": organization_id}]
    assert len(requests) == 2


async def test_bnovo_ambiguous_stays_and_cancellation_are_explicit():
    client = AsyncMock()
    bookings = [
        {"id": value, "customer": {"phone": "+375291234567"}, "dates": {"arrival": f"2026-10-0{value}"}}
        for value in (1, 2)
    ]
    client.list_bookings.return_value = {"bookings": bookings, "meta": {"total": 2}}
    result = await bnovo._run_find_booking_by_phone(
        client,
        context(IntegrationProviderEnum.BNOVO, {}),
        {"phone": "+375291234567", "date_from": "2026-10-01", "date_to": "2026-10-10"},
    )
    assert "несколько" in result.text
    bookings[0]["dates"]["cancel_date"] = "2026-09-10"
    assert "отменено" in bnovo._describe_booking(bookings[0])
