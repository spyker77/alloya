from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from tests.conftest import FakeRentalManager

from src.enums.billing import SubscriptionStatusEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.models.phone_number import PhoneNumber
from src.services.numbers import (
    AttachedRental,
    AvailableNumber,
    NumberManagementError,
    RentalCatalog,
    RentalCategory,
    RentalCategoryUnavailableError,
    RentalRegion,
    UnsupportedCountryError,
)
from src.utils.time_utils import utcnow


def _rental_payload(**overrides) -> dict[str, Any]:
    payload = {
        "country_code": "RU",
        "category_name": "RU MOBILE",
        "region_id": "1",
        "friendly_name": "Test Rented",
        "capabilities": {"voice": True, "sms": False},
    }
    payload.update(overrides)
    return payload


async def test_catalog_returns_categories_in_kopecks(test_client, auth_headers, patch_rental_manager):
    patch_rental_manager(
        FakeRentalManager(
            catalog=RentalCatalog(
                country_code="RU",
                categories=[
                    RentalCategory(name="RU MOBILE", title="Мобильный", monthly_fee_minor=37_000),
                    RentalCategory(
                        name="RU TOLLFREE",
                        title="8-800",
                        monthly_fee_minor=193_600,
                        setup_fee_minor=336_500,
                    ),
                ],
            )
        )
    )

    response = await test_client.get("/phone-numbers/rental/catalog?country_code=RU", headers=auth_headers)

    assert response.status_code == 200
    body = response.json()
    assert body["country_code"] == "RU"
    assert len(body["categories"]) == 2
    assert body["categories"][0]["name"] == "RU MOBILE"
    assert body["categories"][0]["monthly_fee_minor"] == 37_000
    assert body["categories"][1]["setup_fee_minor"] == 336_500


async def test_rental_numbers_returns_available_pool(test_client, auth_headers, patch_rental_manager):
    patch_rental_manager(
        FakeRentalManager(
            regions=[RentalRegion(region_id="1", name="Moscow", monthly_fee_minor=0)],
            available=[
                AvailableNumber(
                    number_code="79001112233",
                    e164_number="+79001112233",
                    monthly_fee_minor=15_500,
                    setup_fee_minor=60_000,
                )
            ],
        )
    )

    response = await test_client.get(
        "/phone-numbers/rental/numbers",
        params={"country_code": "RU", "category_name": "RU MOBILE", "region_id": "1"},
        headers=auth_headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["id"] == "79001112233"
    assert body[0]["phone_number"] == "+79001112233"
    assert body[0]["monthly_fee_minor"] == 15_500


async def test_rental_numbers_404_for_unknown_region(test_client, auth_headers, patch_rental_manager):
    patch_rental_manager(FakeRentalManager(regions=[RentalRegion(region_id="99", name="Other", monthly_fee_minor=0)]))

    response = await test_client.get(
        "/phone-numbers/rental/numbers",
        params={"country_code": "RU", "category_name": "RU MOBILE", "region_id": "1"},
        headers=auth_headers,
    )

    assert response.status_code == 404


async def test_catalog_502_on_provider_failure(test_client, auth_headers, patch_rental_manager):
    class _Boom:
        async def list_catalog(self, _c):
            raise NumberManagementError("provider down")

    patch_rental_manager(_Boom())

    response = await test_client.get("/phone-numbers/rental/catalog?country_code=RU", headers=auth_headers)

    assert response.status_code == 502


async def test_catalog_400_on_unsupported_country(test_client, auth_headers, monkeypatch):
    def _raise(_c):
        raise UnsupportedCountryError("No rental manager configured for country 'XX'")

    monkeypatch.setattr("src.services.phone_number.get_rental_manager", _raise)

    response = await test_client.get("/phone-numbers/rental/catalog?country_code=XX", headers=auth_headers)

    assert response.status_code == 400


async def test_regions_400_on_unsupported_country(test_client, auth_headers, monkeypatch):
    def _raise(_c):
        raise UnsupportedCountryError("No rental manager configured for country 'XX'")

    monkeypatch.setattr("src.services.phone_number.get_rental_manager", _raise)

    response = await test_client.get(
        "/phone-numbers/rental/regions?country_code=XX&category_name=anything",
        headers=auth_headers,
    )

    assert response.status_code == 400


async def test_regions_502_on_provider_failure(test_client, auth_headers, patch_rental_manager):
    class _Boom:
        async def list_regions(self, _c, _cat):
            raise NumberManagementError("provider down")

    patch_rental_manager(_Boom())

    response = await test_client.get(
        "/phone-numbers/rental/regions?country_code=RU&category_name=RU%20MOBILE",
        headers=auth_headers,
    )

    assert response.status_code == 502


async def test_regions_returns_kopecks(test_client, auth_headers, patch_rental_manager):
    patch_rental_manager(
        FakeRentalManager(
            regions=[
                RentalRegion(region_id="1", name="Moscow", monthly_fee_minor=37_000),
                RentalRegion(region_id="2", name="St Petersburg", monthly_fee_minor=37_000),
            ]
        )
    )

    response = await test_client.get(
        "/phone-numbers/rental/regions?country_code=RU&category_name=RU%20MOBILE",
        headers=auth_headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 2
    assert body[0]["region_id"] == "1"
    assert body[0]["name"] == "Moscow"


async def test_rent_201_debits_balance_and_persists_active(
    db_session,
    test_client,
    auth_headers,
    test_user,
    create_subscription,
    patch_rental_manager,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    patch_rental_manager(
        FakeRentalManager(
            attach=AttachedRental(
                provider_resource_id="vox-201",
                e164_number="+74951230099",
                monthly_fee_minor=37_000,
            )
        )
    )

    response = await test_client.post("/phone-numbers/rental", json=_rental_payload(), headers=auth_headers)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["phone_number"] == "+74951230099"
    assert body["source"] == "provider_rented"
    assert body["status"] == "active"
    assert body["monthly_fee_minor"] == 37_000

    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000 - 37_000

    rows = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].sip_provider_resource_id == "vox-201"


async def test_rent_402_when_balance_too_low(
    test_client,
    auth_headers,
    test_user,
    create_subscription,
    patch_rental_manager,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100)
    patch_rental_manager(
        FakeRentalManager(
            attach=AttachedRental(
                provider_resource_id="vox-402",
                e164_number="+74951230402",
                monthly_fee_minor=37_000,
            )
        )
    )

    response = await test_client.post("/phone-numbers/rental", json=_rental_payload(), headers=auth_headers)

    assert response.status_code == 402
    assert "Недостаточно средств" in response.json()["error"]["message"]


async def test_rent_409_when_category_out_of_stock(
    test_client,
    auth_headers,
    create_subscription,
    patch_rental_manager,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    patch_rental_manager(FakeRentalManager(attach=RentalCategoryUnavailableError("no available phone numbers")))

    response = await test_client.post("/phone-numbers/rental", json=_rental_payload(), headers=auth_headers)

    assert response.status_code == 409


async def test_rent_404_when_region_not_in_catalog(
    test_client,
    auth_headers,
    create_subscription,
    patch_rental_manager,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    patch_rental_manager(
        FakeRentalManager(regions=[RentalRegion(region_id="99", name="Other", monthly_fee_minor=37_000)])
    )

    response = await test_client.post("/phone-numbers/rental", json=_rental_payload(), headers=auth_headers)

    assert response.status_code == 404
    assert response.json()["error"]["message"] == "Выбранный регион не найден в каталоге"


@pytest.mark.parametrize(
    "exc, expected_status",
    [
        ("unsupported_country", 400),
        ("provider_error", 502),
    ],
)
async def test_rent_provider_errors_mapped_to_http_status(
    test_client,
    auth_headers,
    create_subscription,
    monkeypatch,
    exc,
    expected_status,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    raised = (
        UnsupportedCountryError("No rental manager configured for country 'XX'")
        if exc == "unsupported_country"
        else NumberManagementError("provider down")
    )
    stub = FakeRentalManager(attach=raised)
    monkeypatch.setattr("src.services.phone_number.get_rental_manager", lambda _c: stub)

    response = await test_client.post("/phone-numbers/rental", json=_rental_payload(), headers=auth_headers)

    assert response.status_code == expected_status


@pytest.mark.parametrize(
    "status, expected_status",
    [
        (SubscriptionStatusEnum.TRIALING, 403),
        (SubscriptionStatusEnum.CANCELLED, 403),
    ],
    ids=["trialing", "cancelled"],
)
async def test_rent_403_when_subscription_status_blocks(
    test_client,
    auth_headers,
    create_subscription,
    patch_rental_manager,
    status,
    expected_status,
):
    await create_subscription(status=status)
    manager = FakeRentalManager()
    patch_rental_manager(manager)

    response = await test_client.post("/phone-numbers/rental", json=_rental_payload(), headers=auth_headers)

    assert response.status_code == expected_status
    assert manager.attach_calls == []


async def test_balance_runway_no_phones(test_client, auth_headers, create_subscription):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=50_000)

    response = await test_client.get("/phone-numbers/balance-runway", headers=auth_headers)

    assert response.status_code == 200
    body = response.json()
    assert body["balance_minor"] == 50_000
    assert body["monthly_burn_minor"] == 0
    assert body["months_remaining"] is None


async def test_balance_runway_sums_active_rented(test_client, auth_headers, create_subscription, create_phone_number):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    await create_phone_number(
        phone_number="+74950000020",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=20_000,
    )
    await create_phone_number(
        phone_number="+74950000021",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=10_000,
    )

    response = await test_client.get("/phone-numbers/balance-runway", headers=auth_headers)

    assert response.status_code == 200
    body = response.json()
    assert body["balance_minor"] == 100_000
    assert body["monthly_burn_minor"] == 30_000
    assert body["months_remaining"] is not None


async def test_rental_numbers_lists_pooled_first_with_zero_setup(
    db_session,
    test_client,
    auth_headers,
    create_phone_number,
    patch_rental_manager,
):
    await create_phone_number(
        phone_number="+74950009101",
        workspace_id=None,
        assistant_id=None,
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.POOLED,
        pooled_at=utcnow() - timedelta(days=10),
        sip_provider_resource_id="74950009101",
        country_code="RU",
        monthly_fee_minor=21_000,
    )
    patch_rental_manager(
        FakeRentalManager(
            regions=[RentalRegion(region_id="1", name="Moscow", monthly_fee_minor=0)],
            available=[
                AvailableNumber(
                    number_code="79001112233",
                    e164_number="+79001112233",
                    monthly_fee_minor=15_500,
                    setup_fee_minor=60_000,
                )
            ],
        )
    )

    response = await test_client.get(
        "/phone-numbers/rental/numbers",
        params={"country_code": "RU", "category_name": "RU MOBILE", "region_id": "1"},
        headers=auth_headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 2
    # The reclaimed number leads the list and carries no setup fee («0 ₽ подключение»).
    assert body[0]["phone_number"] == "+74950009101"
    assert body[0]["setup_fee_minor"] == 0
    assert body[0]["monthly_fee_minor"] == 21_000
    assert body[1]["phone_number"] == "+79001112233"


async def test_rent_pooled_number_by_code_debits_monthly_only(
    db_session,
    test_client,
    auth_headers,
    test_user,
    create_subscription,
    create_phone_number,
    patch_rental_manager,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    pooled = await create_phone_number(
        phone_number="+74950009102",
        workspace_id=None,
        assistant_id=None,
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.POOLED,
        pooled_at=utcnow() - timedelta(days=10),
        sip_provider_resource_id="74950009102",
        country_code="RU",
        monthly_fee_minor=21_000,
    )
    manager = patch_rental_manager(FakeRentalManager())

    response = await test_client.post(
        "/phone-numbers/rental",
        json=_rental_payload(number_code="74950009102"),
        headers=auth_headers,
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["id"] == str(pooled.id)
    assert body["phone_number"] == "+74950009102"
    assert body["status"] == "active"
    assert manager.attach_calls == []  # claimed, not bought
    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000 - 21_000  # monthly only, no setup fee
