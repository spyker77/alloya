from typing import Any

import pytest
from sqlalchemy import select
from tests.conftest import FakeRentalManager

from src.enums.billing import SubscriptionStatusEnum
from src.enums.telephony import PhoneNumberSourceEnum
from src.models.phone_number import PhoneNumber
from src.services.numbers import AttachedRental, NumberManagementError, RentalCategoryUnavailableError


def _payload(**overrides) -> dict[str, Any]:
    payload = {
        "marketed_number": "+74951234500",
        "country_code": "RU",
        "category_name": "RU MOBILE",
        "region_id": "1",
        "friendly_name": "Reception",
    }
    payload.update(overrides)
    return payload


async def test_attach_201_persists_marketed_number(
    db_session, test_client, auth_headers, test_user, create_subscription, patch_rental_manager
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    patch_rental_manager(
        FakeRentalManager(
            attach=AttachedRental(
                provider_resource_id="vox-fwd-201",
                e164_number="+74958887800",
                monthly_fee_minor=37_000,
            )
        )
    )

    response = await test_client.post("/phone-numbers/byoc/forwarding", json=_payload(), headers=auth_headers)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["source"] == "byoc_forwarding"
    assert body["phone_number"] == "+74958887800"
    assert body["marketed_number"] == "+74951234500"
    assert body["capabilities"] == {"voice": True, "sms": False}

    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000 - 37_000

    rows = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].source == PhoneNumberSourceEnum.BYOC_FORWARDING


async def test_attach_402_when_balance_too_low(test_client, auth_headers, create_subscription, patch_rental_manager):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100)
    patch_rental_manager(
        FakeRentalManager(
            attach=AttachedRental(
                provider_resource_id="vox-fwd-402",
                e164_number="+74958887801",
                monthly_fee_minor=37_000,
            )
        )
    )

    response = await test_client.post("/phone-numbers/byoc/forwarding", json=_payload(), headers=auth_headers)

    assert response.status_code == 402


async def test_attach_409_when_category_out_of_stock(
    test_client, auth_headers, create_subscription, patch_rental_manager
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    patch_rental_manager(FakeRentalManager(attach=RentalCategoryUnavailableError("no available phone numbers")))

    response = await test_client.post("/phone-numbers/byoc/forwarding", json=_payload(), headers=auth_headers)

    assert response.status_code == 409


@pytest.mark.parametrize(
    "status",
    [SubscriptionStatusEnum.TRIALING, SubscriptionStatusEnum.CANCELLED],
    ids=["trialing", "cancelled"],
)
async def test_attach_403_when_subscription_status_blocks(
    test_client, auth_headers, create_subscription, patch_rental_manager, status
):
    await create_subscription(status=status)
    manager = FakeRentalManager()
    patch_rental_manager(manager)

    response = await test_client.post("/phone-numbers/byoc/forwarding", json=_payload(), headers=auth_headers)

    assert response.status_code == 403
    assert manager.attach_calls == []


async def test_attach_502_on_provider_failure(test_client, auth_headers, create_subscription, patch_rental_manager):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    patch_rental_manager(FakeRentalManager(attach=NumberManagementError("provider down")))

    response = await test_client.post("/phone-numbers/byoc/forwarding", json=_payload(), headers=auth_headers)

    assert response.status_code == 502


@pytest.mark.parametrize(
    "marketed_number, expected_status",
    [
        ("not-an-e164", 422),
        ("+1234", 422),
        ("+12345678901234567", 422),
    ],
    ids=["non-e164", "too-short", "too-long"],
)
async def test_attach_422_invalid_marketed_number(
    test_client, auth_headers, create_subscription, marketed_number, expected_status
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)

    response = await test_client.post(
        "/phone-numbers/byoc/forwarding",
        json=_payload(marketed_number=marketed_number),
        headers=auth_headers,
    )

    assert response.status_code == expected_status


async def test_the_number_the_dialog_quoted_is_the_number_that_gets_billed(
    db_session,
    test_client,
    auth_headers,
    test_user,
    create_subscription,
    patch_rental_manager,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    manager = FakeRentalManager(
        attach=AttachedRental(
            provider_resource_id="vox-fwd-quoted",
            e164_number="+74958887801",
            monthly_fee_minor=37_000,
        )
    )
    patch_rental_manager(manager)

    payload = {**_payload(), "number_code": "79001112233"}
    response = await test_client.post("/phone-numbers/byoc/forwarding", json=payload, headers=auth_headers)

    assert response.status_code == 201, response.text
    assert [spec.number_code for spec in manager.quote_calls] == ["79001112233"]
    assert [spec.number_code for spec in manager.attach_calls] == ["79001112233"]
