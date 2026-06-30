import httpx
import pytest

from src.infrastructure.numbers.voximplant_rental_manager import VoximplantRentalManager
from src.services.numbers import (
    AttachedRental,
    NumberManagementError,
    RentalAttachSpec,
    RentalCategoryUnavailableError,
    SipAuthenticationError,
    SipReachabilityError,
)


async def test_list_catalog_maps_rub_to_kopecks(mock_httpx_client):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/GetPhoneNumberCategories")
        return httpx.Response(
            200,
            json={
                "result": [
                    {
                        "phone_category_name": "RU MOBILE",
                        "phone_category_localized_name": "Мобильный",
                        "phone_period_subscription_price": 4.64,
                        "phone_installation_price": 0,
                        "can_list_phone_numbers": True,
                    },
                    {
                        "phone_category_name": "RU TOLLFREE",
                        "phone_category_localized_name": "8-800",
                        "phone_period_subscription_price": 19.36,
                        "phone_installation_price": 33.65,
                        "can_list_phone_numbers": True,
                    },
                ]
            },
        )

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    catalog = await manager.list_catalog("RU")

    assert catalog.country_code == "RU"
    assert len(catalog.categories) == 2
    mobile = catalog.categories[0]
    assert mobile.name == "RU MOBILE"
    assert mobile.title == "Мобильный"
    assert mobile.monthly_fee_minor == 464
    assert mobile.setup_fee_minor == 0
    tollfree = catalog.categories[1]
    assert tollfree.monthly_fee_minor == 1936
    assert tollfree.setup_fee_minor == 3365


async def test_list_catalog_skips_entries_without_name(mock_httpx_client):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result": [
                    {"phone_category_name": None, "phone_period_subscription_price": 1.0},
                    {"phone_category_name": "RU MOBILE", "phone_period_subscription_price": 1.0},
                ]
            },
        )

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    catalog = await manager.list_catalog("RU")
    assert [c.name for c in catalog.categories] == ["RU MOBILE"]


async def test_list_regions_filters_missing_ids(mock_httpx_client):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/GetPhoneNumberRegions")
        return httpx.Response(
            200,
            json={
                "result": [
                    {
                        "phone_region_id": 1,
                        "phone_region_name": "Moscow",
                        "phone_period_subscription_price": 3.7,
                        "phone_installation_price": 0,
                    },
                    {"phone_region_id": None, "phone_region_name": "broken"},
                ]
            },
        )

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    regions = await manager.list_regions("RU", "RU CITY")

    assert len(regions) == 1
    assert regions[0].region_id == "1"
    assert regions[0].name == "Moscow"
    assert regions[0].monthly_fee_minor == 370


async def test_attach_returns_e164_and_kopecks(mock_httpx_client, monkeypatch):
    monkeypatch.setattr(
        "src.infrastructure.numbers.voximplant_rental_manager.CONFIG.VOXIMPLANT_REGULATION_ADDRESS_ID", "42"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/AttachPhoneNumber")
        assert b"regulation_address_id=42" in request.content  # sourced from config, sent in the form body
        return httpx.Response(
            200,
            json={
                "result": [
                    {
                        "phone_id": 99,
                        "phone_number": "74951234567",
                        "phone_period_subscription_price": 3.7,
                        "phone_installation_price": 0,
                    }
                ]
            },
        )

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    attached = await manager.attach(RentalAttachSpec(country_code="RU", category_name="RU MOBILE", region_id="1"))

    assert attached.provider_resource_id == "99"
    assert attached.e164_number == "+74951234567"
    assert attached.monthly_fee_minor == 370
    assert attached.setup_fee_minor == 0


@pytest.mark.parametrize(
    "error_payload, expected_exception",
    [
        ({"code": 130, "msg": "no available phone numbers in this category"}, RentalCategoryUnavailableError),
        ({"code": 131, "msg": "no available phone"}, RentalCategoryUnavailableError),
        ({"code": 401, "msg": "invalid api key"}, SipAuthenticationError),
        ({"code": 500, "msg": "internal"}, NumberManagementError),
    ],
    ids=["out-of-stock-130", "out-of-stock-131", "auth-401", "generic-500"],
)
async def test_attach_error_mapping(mock_httpx_client, error_payload, expected_exception):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": error_payload})

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    with pytest.raises(expected_exception):
        await manager.attach(RentalAttachSpec(country_code="RU", category_name="RU MOBILE", region_id="1"))


async def test_attach_no_records_raises(mock_httpx_client):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": []})

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    with pytest.raises(NumberManagementError):
        await manager.attach(RentalAttachSpec(country_code="RU", category_name="RU MOBILE", region_id="1"))


async def test_deactivate_swallows_already_released(mock_httpx_client):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": {"code": 102, "msg": "phone not found"}})

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    await manager.deactivate(
        AttachedRental(provider_resource_id="999", e164_number="+74951234567", monthly_fee_minor=370)
    )


async def test_deactivate_propagates_real_failures(mock_httpx_client):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": {"code": 500, "msg": "server boom"}})

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    with pytest.raises(NumberManagementError):
        await manager.deactivate(
            AttachedRental(provider_resource_id="999", e164_number="+74951234567", monthly_fee_minor=370)
        )


async def test_attach_normalises_e164_without_plus(mock_httpx_client):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"result": [{"phone_id": 7, "phone_number": "+74951234567"}]},
        )

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    attached = await manager.attach(RentalAttachSpec(country_code="RU", category_name="RU MOBILE", region_id="1"))
    assert attached.e164_number == "+74951234567"


async def test_attach_missing_phone_fields_raises(mock_httpx_client):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": [{"phone_id": None, "phone_number": ""}]})

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    with pytest.raises(NumberManagementError):
        await manager.attach(RentalAttachSpec(country_code="RU", category_name="RU MOBILE", region_id="1"))


@pytest.mark.parametrize(
    "exception_factory, expected_substring",
    [
        (lambda req: httpx.ConnectError("dns down", request=req), "Cannot reach Voximplant"),
        (lambda req: httpx.ReadTimeout("timed out", request=req), "Voximplant API timed out"),
    ],
    ids=["connect-error", "timeout"],
)
async def test_transport_errors_become_reachability_errors(mock_httpx_client, exception_factory, expected_substring):
    def handler(request: httpx.Request) -> httpx.Response:
        raise exception_factory(request)

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    with pytest.raises(SipReachabilityError) as e:
        await manager.list_catalog("RU")
    assert expected_substring in str(e.value)


@pytest.mark.parametrize(
    "status_code, expected_substring",
    [
        (503, "server error: HTTP 503"),
        (400, "client error: HTTP 400"),
    ],
    ids=["http-503", "http-400"],
)
async def test_http_status_errors_propagate(mock_httpx_client, status_code, expected_substring):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text="upstream said no")

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    with pytest.raises(NumberManagementError) as e:
        await manager.list_catalog("RU")
    assert expected_substring in str(e.value)


async def test_transient_errors_retry_then_succeed(mock_httpx_client):
    # Simulate two flaky attempts followed by success — proves the tenacity
    # retry actually retries on httpx.RequestError before giving up.
    attempt = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempt["count"] += 1
        if attempt["count"] < 3:
            raise httpx.ConnectError("transient", request=request)
        return httpx.Response(200, json={"result": []})

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    catalog = await manager.list_catalog("RU")

    assert attempt["count"] == 3
    assert catalog.country_code == "RU"


async def test_transient_errors_propagate_after_exhausting_retries(mock_httpx_client):
    attempt = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempt["count"] += 1
        raise httpx.ConnectError("permanent", request=request)

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    with pytest.raises(SipReachabilityError):
        await manager.list_catalog("RU")

    # 3 retry attempts × 1 call per attempt.
    assert attempt["count"] == 3


async def test_application_errors_are_not_retried(mock_httpx_client):
    attempt = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempt["count"] += 1
        return httpx.Response(200, json={"error": {"code": 500, "msg": "boom"}})

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    with pytest.raises(NumberManagementError):
        await manager.list_catalog("RU")

    assert attempt["count"] == 1


async def test_quote_returns_region_price_from_catalog(mock_httpx_client):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/GetPhoneNumberRegions")
        return httpx.Response(
            200,
            json={
                "result": [
                    {
                        "phone_region_id": 1,
                        "phone_region_name": "Москва",
                        "phone_period_subscription_price": 3.70,
                        "phone_installation_price": 0,
                    }
                ]
            },
        )

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    q = await manager.quote(RentalAttachSpec(country_code="RU", category_name="RU MOBILE", region_id="1"))
    assert q.monthly_fee_minor == 370  # 3.70 RUB -> kopecks


async def test_quote_unavailable_when_region_missing(mock_httpx_client):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": []})

    manager = VoximplantRentalManager(http_client=mock_httpx_client(handler))
    with pytest.raises(RentalCategoryUnavailableError):
        await manager.quote(RentalAttachSpec(country_code="RU", category_name="RU MOBILE", region_id="1"))
