from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from src.enums.billing import CostCategoryEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.numbers.exolve_rental_manager import ExolveRentalManager
from src.models.billing import Subscription
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.schemas.phone_number import ByocForwardingCreate, PhoneCapabilities, PhoneNumberRentalRequest
from src.services.numbers import (
    AttachedRental,
    InsufficientBalanceError,
    NumberManagementError,
    RentalCatalog,
    RentalCategory,
    RentalCategoryUnavailableError,
    RentalQuote,
    RentalRegion,
    RentalRegionNotFoundError,
)
from src.services.phone_number import PhoneNumberService
from src.utils.billing_dates import next_billing_date
from src.utils.time_utils import utcnow
from tests.conftest import FakeRentalManager, rolled_back_session


def _make_service(db_session, manager: FakeRentalManager) -> PhoneNumberService:
    return PhoneNumberService(db_session, rental_manager_factory=lambda _country: manager)


def _make_request(**overrides) -> PhoneNumberRentalRequest:
    payload = {
        "country_code": "RU",
        "category_name": "RU MOBILE",
        "region_id": "1",
        "friendly_name": "Mobile",
        "capabilities": PhoneCapabilities(voice=True, sms=False),
    }
    payload.update(overrides)
    return PhoneNumberRentalRequest(**payload)


async def test_list_rental_catalog_passes_country_through(db_session, test_user):
    manager = FakeRentalManager(
        catalog=RentalCatalog(
            country_code="RU",
            categories=[RentalCategory(name="RU MOBILE", title="Мобильный", monthly_fee_minor=37000)],
        )
    )
    service = _make_service(db_session, manager)

    catalog = await service.list_rental_catalog("RU")

    assert manager.catalog_calls == ["RU"]
    assert catalog.country_code == "RU"
    assert len(catalog.categories) == 1


async def test_list_rental_catalog_caches_within_ttl(db_session):
    manager = FakeRentalManager(catalog=RentalCatalog(country_code="RU", categories=[]))
    service = _make_service(db_session, manager)

    await service.list_rental_catalog("RU")
    await service.list_rental_catalog("RU")
    await service.list_rental_catalog("KZ")

    assert manager.catalog_calls == ["RU", "KZ"]


async def test_list_rental_regions_caches_per_category(db_session):
    manager = FakeRentalManager(regions=[])
    service = _make_service(db_session, manager)

    await service.list_rental_regions("RU", "RU MOBILE")
    await service.list_rental_regions("RU", "RU MOBILE")
    await service.list_rental_regions("RU", "RU CITY")

    assert manager.regions_calls == [("RU", "RU MOBILE"), ("RU", "RU CITY")]


async def test_quote_rental_returns_manager_quote(db_session):
    manager = FakeRentalManager(
        regions=[RentalRegion(region_id="1", name="Moscow", monthly_fee_minor=0)],
        quote=RentalQuote(monthly_fee_minor=42_000, setup_fee_minor=5_000),
    )
    service = _make_service(db_session, manager)

    quote = await service.quote_rental("RU", "RU MOBILE", "1")

    assert quote.monthly_fee_minor == 42_000
    assert quote.setup_fee_minor == 5_000


async def test_quote_rental_raises_for_unknown_region(db_session):
    manager = FakeRentalManager(regions=[RentalRegion(region_id="99", name="Other", monthly_fee_minor=0)])
    service = _make_service(db_session, manager)

    with pytest.raises(RentalRegionNotFoundError):
        await service.quote_rental("RU", "RU MOBILE", "1")


async def test_rent_happy_path_persists_active_and_debits(db_session, test_user, test_assistant, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    manager = FakeRentalManager(
        attach=AttachedRental(
            provider_resource_id="vox-99",
            e164_number="+74951234567",
            monthly_fee_minor=37_000,
        )
    )
    service = _make_service(db_session, manager)

    phone = await service.rent_phone_number(_make_request(assistant_id=test_assistant.id), test_user.workspace_id)

    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert phone.source == PhoneNumberSourceEnum.PROVIDER_RENTED
    assert phone.phone_number == "+74951234567"
    assert phone.monthly_fee_minor == 37_000
    assert phone.sip_provider_resource_id == "vox-99"
    assert phone.next_charged_at is not None
    assert phone.last_charged_at is not None

    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000 - 37_000


async def test_rent_charges_setup_fee_alongside_monthly(db_session, test_user, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=1_000_000)
    manager = FakeRentalManager(
        attach=AttachedRental(
            provider_resource_id="vox-100",
            e164_number="+78001234567",
            monthly_fee_minor=193_600,
            setup_fee_minor=336_500,
        )
    )
    service = _make_service(db_session, manager)

    await service.rent_phone_number(_make_request(category_name="RU TOLLFREE"), test_user.workspace_id)

    await db_session.refresh(sub)
    assert sub.credit_balance == 1_000_000 - (193_600 + 336_500)


async def test_rent_rolls_back_provider_attach_when_balance_runs_out(db_session, test_user, create_subscription):
    workspace_id = test_user.workspace_id
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100)
    manager = FakeRentalManager(
        attach=AttachedRental(
            provider_resource_id="vox-rollback",
            e164_number="+74951230001",
            monthly_fee_minor=37_000,
        )
    )
    service = _make_service(db_session, manager)

    with pytest.raises(InsufficientBalanceError):
        await service.rent_phone_number(_make_request(), workspace_id)

    assert manager.attach_calls == []
    rows = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == workspace_id))).scalars().all()
    )
    assert rows == []
    refreshed = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == workspace_id))
    ).scalar_one()
    assert refreshed.credit_balance == 100


async def test_rent_blocks_overdraft_when_catalog_underprices(db_session, test_user, create_subscription):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=10_000)
    manager = FakeRentalManager(
        regions=[RentalRegion(region_id="1", name="Moscow", monthly_fee_minor=0, setup_fee_minor=0)],
        quote=RentalQuote(monthly_fee_minor=50_000),
        attach=AttachedRental(provider_resource_id="x", e164_number="+74951234567", monthly_fee_minor=50_000),
    )
    service = _make_service(db_session, manager)

    with pytest.raises(InsufficientBalanceError):
        await service.rent_phone_number(_make_request(), test_user.workspace_id)

    assert manager.attach_calls == []
    rows = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert rows == []
    sub = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    ).scalar_one()
    assert sub.credit_balance == 10_000


@pytest.mark.parametrize(
    "exc",
    [
        RentalCategoryUnavailableError("no available phone numbers"),
        NumberManagementError("provider boom"),
    ],
    ids=["category-out-of-stock", "provider-error"],
)
async def test_rent_provider_failure_propagates_without_debit(db_session, test_user, create_subscription, exc):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    manager = FakeRentalManager(attach=exc)
    service = _make_service(db_session, manager)

    with pytest.raises(type(exc)):
        await service.rent_phone_number(_make_request(), test_user.workspace_id)

    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000


@pytest.mark.parametrize(
    "status",
    [SubscriptionStatusEnum.TRIALING, SubscriptionStatusEnum.CANCELLED],
    ids=["trialing", "cancelled"],
)
async def test_rent_blocked_by_subscription_status(db_session, test_user, create_subscription, status):
    await create_subscription(status=status)
    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    with pytest.raises(PermissionError):
        await service.rent_phone_number(_make_request(), test_user.workspace_id)

    assert manager.attach_calls == []


async def test_release_workspace_rented_phones_pools_rented_and_releases_forwarding(
    db_session,
    test_user,
    create_phone_number,
):
    rented_active = await create_phone_number(
        phone_number="+74950000001",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="vox-1",
        country_code="RU",
        assistant_id=None,
        friendly_name="Mine",
    )
    rented_suspended = await create_phone_number(
        phone_number="+74950000002",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="vox-2",
        status=PhoneNumberStatusEnum.SUSPENDED,
        country_code="RU",
    )
    forwarding = await create_phone_number(
        phone_number="+74950000004",
        source=PhoneNumberSourceEnum.BYOC_FORWARDING,
        sip_provider_resource_id="vox-fwd-4",
        country_code="RU",
        marketed_number="+74951234504",
    )
    byoc = await create_phone_number(
        phone_number="+74950000003",
        source=PhoneNumberSourceEnum.BYOC_SIP,
    )

    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    released = await service.release_workspace_rented_phones(test_user.workspace_id)
    await db_session.commit()

    assert len(released) == 3
    await db_session.refresh(rented_active)
    await db_session.refresh(rented_suspended)
    await db_session.refresh(forwarding)
    await db_session.refresh(byoc)
    for pooled in (rented_active, rented_suspended):
        assert pooled.status == PhoneNumberStatusEnum.POOLED
        assert pooled.pooled_at is not None
        assert pooled.workspace_id is None
        assert pooled.assistant_id is None
        assert pooled.friendly_name is None
        assert pooled.next_charged_at is None
        assert pooled.sip_provider_resource_id is not None
    assert forwarding.status == PhoneNumberStatusEnum.RELEASED
    assert byoc.source == PhoneNumberSourceEnum.BYOC_SIP
    assert byoc.status != PhoneNumberStatusEnum.RELEASED


async def test_release_workspace_rented_phones_skips_provisioning_rows(db_session, test_user, create_phone_number):
    provisioning = await create_phone_number(
        phone_number="P-prov0000000000101",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id=None,
    )
    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    released = await service.release_workspace_rented_phones(test_user.workspace_id)
    await db_session.commit()

    assert len(released) == 0
    await db_session.refresh(provisioning)
    assert provisioning.status == PhoneNumberStatusEnum.PROVISIONING


async def test_release_workspace_rented_phones_skips_platform_number(
    db_session,
    test_user,
    create_phone_number,
    monkeypatch,
):
    monkeypatch.setattr("src.services.phone_number.CONFIG.PLATFORM_CALLER_ID", "+74950000777")
    platform_phone = await create_phone_number(
        phone_number="+74950000777",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="74950000777",
        country_code="RU",
    )
    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    released = await service.release_workspace_rented_phones(test_user.workspace_id)
    await db_session.commit()

    assert len(released) == 0
    await db_session.refresh(platform_phone)
    assert platform_phone.status == PhoneNumberStatusEnum.ACTIVE


@pytest.mark.parametrize(
    ("interference_category", "interference_source"),
    [
        (CostCategoryEnum.CUSTOMER_CALL_CHARGE, "exolve"),
        (CostCategoryEnum.PHONE_NUMBER_RENTAL, "another-provider"),
    ],
)
async def test_rent_raises_without_provider_delete_when_reservation_released_mid_attach(
    db_session,
    test_user,
    create_subscription,
    interference_category,
    interference_source,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)

    class ReleasingMidAttachManager(FakeRentalManager):
        def __init__(self, db):
            super().__init__(
                attach=AttachedRental(
                    provider_resource_id="race-777",
                    e164_number="+74951230777",
                    monthly_fee_minor=37_000,
                )
            )
            self._db = db

        async def attach(self, spec):
            attached = await super().attach(spec)
            phone_id = await self._db.scalar(
                select(PhoneNumber.id).where(
                    PhoneNumber.workspace_id == test_user.workspace_id,
                    PhoneNumber.status == PhoneNumberStatusEnum.PROVISIONING,
                )
            )
            self._db.add(
                CostEvent(
                    workspace_id=test_user.workspace_id,
                    category=interference_category.value,
                    amount_minor=99_000,
                    currency=CurrencyEnum.RUB,
                    source=interference_source,
                    detail={"phone_id": str(phone_id)},
                )
            )
            await self._db.execute(
                update(PhoneNumber)
                .where(PhoneNumber.status == PhoneNumberStatusEnum.PROVISIONING)
                .values(status=PhoneNumberStatusEnum.RELEASED)
            )
            await self._db.commit()
            return attached

    manager = ReleasingMidAttachManager(db_session)
    service = _make_service(db_session, manager)

    with pytest.raises(RuntimeError, match="reconciled away"):
        await service.rent_phone_number(_make_request(), test_user.workspace_id)

    row = (
        await db_session.execute(select(PhoneNumber).where(PhoneNumber.sip_provider_resource_id == "race-777"))
    ).scalar_one()
    assert row.status == PhoneNumberStatusEnum.POOLED
    assert row.phone_number == "+74951230777"
    assert row.workspace_id is None
    costs = list(
        (
            await db_session.execute(select(CostEvent).where(CostEvent.detail["phone_id"].astext == str(row.id)))
        ).scalars()
    )
    vendor_rental = [
        cost
        for cost in costs
        if cost.category == CostCategoryEnum.PHONE_NUMBER_RENTAL.value and cost.source == "exolve"
    ]
    assert sum(cost.amount_minor for cost in vendor_rental) == 37_000
    interference = [
        cost for cost in costs if cost.category == interference_category.value and cost.source == interference_source
    ]
    assert len(interference) == 1
    assert interference[0].amount_minor == 99_000


async def test_release_expired_suspended_recheck_spares_phone_revived_mid_sweep(
    db_session,
    test_user,
    create_phone_number,
    monkeypatch,
):
    for suffix, resource in (("+74950000801", "race-a"), ("+74950000802", "race-b")):
        await create_phone_number(
            phone_number=suffix,
            source=PhoneNumberSourceEnum.BYOC_FORWARDING,
            status=PhoneNumberStatusEnum.SUSPENDED,
            suspended_until=utcnow() - timedelta(days=1),
            sip_provider_resource_id=resource,
            country_code="RU",
            marketed_number="+74951234801",
        )
    await db_session.commit()

    async def _publish_and_revive(workspace_id, phone_id, status):
        await db_session.execute(
            update(PhoneNumber)
            .where(PhoneNumber.status == PhoneNumberStatusEnum.SUSPENDED, PhoneNumber.id != phone_id)
            .values(status=PhoneNumberStatusEnum.ACTIVE, suspended_until=None)
        )
        await db_session.commit()

    monkeypatch.setattr("src.services.phone_number.publish_phone_status_changed", _publish_and_revive)
    service = _make_service(db_session, FakeRentalManager())

    released = await service.release_expired_suspended_phones()

    assert len(released) == 1
    statuses = {
        p.status
        for p in (
            (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == test_user.workspace_id)))
            .scalars()
            .all()
        )
    }
    assert statuses == {PhoneNumberStatusEnum.RELEASED, PhoneNumberStatusEnum.ACTIVE}


@pytest.mark.parametrize(
    "catalog_fee,actual_fee,expected_balance_after",
    [
        (37_000, 40_000, 100_000 - 40_000),
        (37_000, 35_000, 100_000 - 35_000),
        (37_000, 37_000, 100_000 - 37_000),
    ],
    ids=["upward-drift", "downward-drift", "exact"],
)
async def test_rent_reconciles_fee_delta_when_provider_price_drifts(
    db_session, test_user, create_subscription, catalog_fee, actual_fee, expected_balance_after
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    manager = FakeRentalManager(
        attach=AttachedRental(
            provider_resource_id="rent-drift",
            e164_number="+74951234567",
            monthly_fee_minor=actual_fee,
        ),
        regions=[RentalRegion(region_id="1", name="Moscow", monthly_fee_minor=catalog_fee)],
    )
    service = _make_service(db_session, manager)

    phone = await service.rent_phone_number(_make_request(), test_user.workspace_id)

    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert phone.monthly_fee_minor == actual_fee
    await db_session.refresh(sub)
    assert sub.credit_balance == expected_balance_after


async def test_rent_refuses_a_number_the_provider_did_not_price(db_session, test_user, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    manager = FakeRentalManager(
        attach=AttachedRental(provider_resource_id="rent-free", e164_number="+74951234567", monthly_fee_minor=0),
        regions=[RentalRegion(region_id="1", name="Moscow", monthly_fee_minor=0)],
    )
    service = _make_service(db_session, manager)

    with pytest.raises(NumberManagementError):
        await service.rent_phone_number(_make_request(), test_user.workspace_id)

    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000
    rows = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert rows == []


async def test_rent_holds_the_quote_when_the_provider_attaches_without_a_fee(
    db_session,
    test_user,
    create_subscription,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    manager = FakeRentalManager(
        attach=AttachedRental(provider_resource_id="rent-nofee", e164_number="+74951234567", monthly_fee_minor=0),
        quote=RentalQuote(monthly_fee_minor=37_000),
        regions=[RentalRegion(region_id="1", name="Moscow", monthly_fee_minor=None)],
    )
    service = _make_service(db_session, manager)

    phone = await service.rent_phone_number(_make_request(), test_user.workspace_id)

    assert phone.monthly_fee_minor == 37_000
    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000 - 37_000


async def test_compensate_provisional_attach_is_idempotent(db_session, test_user, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    manager = FakeRentalManager(attach=NumberManagementError("provider boom"))
    service = _make_service(db_session, manager)

    with pytest.raises(NumberManagementError):
        await service.rent_phone_number(_make_request(), test_user.workspace_id)

    await db_session.refresh(sub)
    balance_after_first = sub.credit_balance
    rows_after_first = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )

    await service._compensate_provisional_attach(uuid4(), test_user.workspace_id, cost_source="exolve")

    await db_session.refresh(sub)
    assert sub.credit_balance == balance_after_first
    rows_after_second = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert len(rows_after_first) == len(rows_after_second)


def _pooled_overrides(**overrides) -> dict:
    data = {
        "workspace_id": None,
        "assistant_id": None,
        "friendly_name": None,
        "source": PhoneNumberSourceEnum.PROVIDER_RENTED,
        "status": PhoneNumberStatusEnum.POOLED,
        "pooled_at": utcnow() - timedelta(days=10),
        "country_code": "RU",
        "monthly_fee_minor": 21_000,
    }
    data.update(overrides)
    return data


async def test_rent_claims_pooled_number_before_buying(db_session, test_user, create_phone_number, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    pooled = await create_phone_number(
        phone_number="+74950009001",
        sip_provider_resource_id="74950009001",
        **_pooled_overrides(),
    )
    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    phone = await service.rent_phone_number(_make_request(friendly_name="Reused"), test_user.workspace_id)

    assert phone.id == pooled.id
    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert phone.workspace_id == test_user.workspace_id
    assert phone.friendly_name == "Reused"
    assert phone.pooled_at is None
    assert phone.next_charged_at is not None
    assert manager.attach_calls == []
    assert [a.provider_resource_id for a in manager.ensure_forwarding_calls] == ["74950009001"]
    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000 - 21_000
    event = (
        await db_session.execute(
            select(CostEvent).where(CostEvent.detail["reason"].astext == "rental_attach_from_pool")
        )
    ).scalar_one()
    assert event.amount_minor == 21_000
    assert event.detail["setup_fee_minor"] == 0


async def test_rent_claims_specific_pooled_number_by_code(
    db_session,
    test_user,
    create_phone_number,
    create_subscription,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    await create_phone_number(
        phone_number="+74950009002",
        sip_provider_resource_id="74950009002",
        **_pooled_overrides(pooled_at=utcnow() - timedelta(days=30)),
    )
    picked = await create_phone_number(
        phone_number="+74950009003",
        sip_provider_resource_id="74950009003",
        **_pooled_overrides(),
    )
    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    phone = await service.rent_phone_number(_make_request(number_code="74950009003"), test_user.workspace_id)

    assert phone.id == picked.id
    assert manager.attach_calls == []


async def test_rent_with_provider_number_code_buys_and_leaves_pool_alone(
    db_session,
    test_user,
    create_phone_number,
    create_subscription,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    pooled = await create_phone_number(
        phone_number="+74950009004",
        sip_provider_resource_id="74950009004",
        **_pooled_overrides(),
    )
    manager = FakeRentalManager(
        attach=AttachedRental(provider_resource_id="79001112233", e164_number="+79001112233", monthly_fee_minor=37_000)
    )
    service = _make_service(db_session, manager)

    phone = await service.rent_phone_number(_make_request(number_code="79001112233"), test_user.workspace_id)

    assert phone.phone_number == "+79001112233"
    assert len(manager.attach_calls) == 1
    await db_session.refresh(pooled)
    assert pooled.status == PhoneNumberStatusEnum.POOLED


async def test_rent_skips_quarantined_pooled_number(db_session, test_user, create_phone_number, create_subscription):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    fresh = await create_phone_number(
        phone_number="+74950009005",
        sip_provider_resource_id="74950009005",
        **_pooled_overrides(pooled_at=utcnow() - timedelta(days=1)),
    )
    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    phone = await service.rent_phone_number(_make_request(), test_user.workspace_id)

    assert phone.id != fresh.id
    assert len(manager.attach_calls) == 1
    await db_session.refresh(fresh)
    assert fresh.status == PhoneNumberStatusEnum.POOLED


async def test_rent_claim_forwarding_failure_restores_pool_and_buys(
    db_session,
    test_user,
    create_phone_number,
    create_subscription,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    pooled = await create_phone_number(
        phone_number="+74950009006",
        sip_provider_resource_id="74950009006",
        **_pooled_overrides(),
    )
    manager = FakeRentalManager(
        ensure_forwarding_error=NumberManagementError("SetCallForwarding boom", status_code=500)
    )
    service = _make_service(db_session, manager)

    phone = await service.rent_phone_number(_make_request(), test_user.workspace_id)

    assert phone.id != pooled.id
    assert len(manager.attach_calls) == 1
    await db_session.refresh(pooled)
    assert pooled.status == PhoneNumberStatusEnum.POOLED
    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000 - 37_000


async def test_rent_claim_reserves_and_commits_before_forwarding_call(
    db_session,
    test_user,
    create_phone_number,
    create_subscription,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    pooled = await create_phone_number(
        phone_number="+74950009013",
        sip_provider_resource_id="74950009013",
        **_pooled_overrides(),
    )
    seen: dict = {}

    async def _observe():
        row = (
            await db_session.execute(
                select(PhoneNumber.status, PhoneNumber.workspace_id).where(PhoneNumber.id == pooled.id)
            )
        ).one()
        balance = (
            await db_session.execute(
                select(Subscription.credit_balance).where(Subscription.workspace_id == test_user.workspace_id)
            )
        ).scalar_one()
        seen["status"], seen["workspace_id"], seen["balance"] = row[0], row[1], balance

    manager = FakeRentalManager(ensure_forwarding_side_effect=_observe)
    service = _make_service(db_session, manager)

    phone = await service.rent_phone_number(_make_request(), test_user.workspace_id)

    assert phone.id == pooled.id
    assert seen["status"] == PhoneNumberStatusEnum.PROVISIONING
    assert seen["workspace_id"] == test_user.workspace_id
    assert seen["balance"] == 100_000
    assert phone.status == PhoneNumberStatusEnum.ACTIVE


async def test_rent_claim_insufficient_balance_raises_monthly_fee_only(
    db_session,
    test_user,
    create_phone_number,
    create_subscription,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100)
    await create_phone_number(
        phone_number="+74950009007",
        sip_provider_resource_id="74950009007",
        **_pooled_overrides(),
    )
    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    with pytest.raises(InsufficientBalanceError) as exc:
        await service.rent_phone_number(_make_request(), test_user.workspace_id)

    assert exc.value.required_minor == 21_000
    assert manager.attach_calls == []


@pytest.mark.parametrize("pooled", [False, True])
async def test_new_number_admission_does_not_depend_on_inventory(
    db_session,
    test_user,
    create_phone_number,
    create_subscription,
    pooled,
):
    sub = await create_subscription(credit_balance=100_000, spend_cap=10_000, cycle_debit_minor=10_000)
    if pooled:
        await create_phone_number(
            phone_number="+74950009801",
            sip_provider_resource_id="74950009801",
            **_pooled_overrides(),
        )
    manager = FakeRentalManager()

    with pytest.raises(PermissionError, match="лимит"):
        await _make_service(db_session, manager).rent_phone_number(_make_request(), test_user.workspace_id)

    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000
    assert sub.cycle_debit_minor == 10_000
    assert manager.attach_calls == []


async def test_pool_claim_rechecks_cap_after_forwarding(
    db_session,
    db_connection,
    test_user,
    create_phone_number,
    create_subscription,
):
    sub = await create_subscription(credit_balance=100_000, spend_cap=10_000)
    pooled = await create_phone_number(
        phone_number="+74950009802",
        sip_provider_resource_id="74950009802",
        **_pooled_overrides(),
    )

    async def exhaust_cap():
        async with rolled_back_session(db_connection) as other:
            await other.execute(update(Subscription).where(Subscription.id == sub.id).values(cycle_debit_minor=10_000))
            await other.commit()

    manager = FakeRentalManager(ensure_forwarding_side_effect=exhaust_cap)
    with pytest.raises(PermissionError, match="лимит"):
        await _make_service(db_session, manager).rent_phone_number(_make_request(), test_user.workspace_id)

    await db_session.refresh(sub)
    await db_session.refresh(pooled)
    assert sub.credit_balance == 100_000
    assert sub.cycle_debit_minor == 10_000
    assert pooled.status == PhoneNumberStatusEnum.POOLED
    assert pooled.workspace_id is None


async def test_trial_workspace_claims_pooled_but_cannot_buy(
    db_session,
    test_user,
    create_phone_number,
    create_subscription,
):
    await create_subscription(status=SubscriptionStatusEnum.TRIALING, credit_balance=50_000)
    pooled = await create_phone_number(
        phone_number="+74950009008",
        sip_provider_resource_id="74950009008",
        **_pooled_overrides(),
    )
    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    phone = await service.rent_phone_number(_make_request(), test_user.workspace_id)

    assert phone.id == pooled.id
    assert manager.attach_calls == []

    with pytest.raises(PermissionError):
        await service.rent_phone_number(_make_request(), test_user.workspace_id)
    assert manager.attach_calls == []


async def test_pooled_platform_number_never_claimed(
    db_session,
    test_user,
    create_phone_number,
    create_subscription,
    monkeypatch,
):
    monkeypatch.setattr("src.services.phone_number.CONFIG.PLATFORM_CALLER_ID", "+74950009009")
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    platform_pooled = await create_phone_number(
        phone_number="+74950009009",
        sip_provider_resource_id="74950009009",
        **_pooled_overrides(),
    )
    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    phone = await service.rent_phone_number(_make_request(), test_user.workspace_id)

    assert phone.id != platform_pooled.id
    assert len(manager.attach_calls) == 1
    await db_session.refresh(platform_pooled)
    assert platform_pooled.status == PhoneNumberStatusEnum.POOLED


async def test_claimed_number_is_gone_from_pool_for_the_next_rent(
    db_session,
    test_user,
    create_phone_number,
    create_subscription,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=200_000)
    pooled = await create_phone_number(
        phone_number="+74950009010",
        sip_provider_resource_id="74950009010",
        **_pooled_overrides(),
    )
    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    first = await service.rent_phone_number(_make_request(), test_user.workspace_id)
    second = await service.rent_phone_number(_make_request(), test_user.workspace_id)

    assert first.id == pooled.id
    assert second.id != pooled.id
    assert len(manager.attach_calls) == 1


async def test_byoc_forwarding_claims_pooled_receiver(db_session, test_user, create_phone_number, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    pooled = await create_phone_number(
        phone_number="+74950009011",
        sip_provider_resource_id="74950009011",
        **_pooled_overrides(),
    )
    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    phone = await service.attach_byoc_forwarding(
        ByocForwardingCreate(marketed_number="+74951234511", region_id="1"),
        test_user.workspace_id,
    )

    assert phone.id == pooled.id
    assert phone.source == PhoneNumberSourceEnum.BYOC_FORWARDING
    assert phone.marketed_number == "+74951234511"
    assert manager.attach_calls == []
    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000 - 21_000


async def test_list_available_numbers_surfaces_pooled_first_with_zero_setup(db_session, test_user, create_phone_number):
    await create_phone_number(
        phone_number="+74950009012",
        sip_provider_resource_id="74950009012",
        **_pooled_overrides(),
    )
    await create_phone_number(
        phone_number="+74950009013",
        sip_provider_resource_id="74950009013",
        **_pooled_overrides(pooled_at=utcnow() - timedelta(days=2)),
    )
    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    numbers = await service.list_available_numbers("RU", "RU MOBILE", "1")

    assert numbers[0].e164_number == "+74950009012"
    assert numbers[0].number_code == "74950009012"
    assert numbers[0].monthly_fee_minor == 21_000
    assert numbers[0].setup_fee_minor == 0
    offered = {n.e164_number for n in numbers}
    assert "+74950009013" not in offered
    assert len(numbers) == 3


async def test_a_price_drift_refund_revives_suspended_phones_in_the_same_transaction(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    suspended = await create_phone_number(
        phone_number="+74950000631",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.SUSPENDED,
        monthly_fee_minor=37_000,
        country_code="RU",
        sip_provider_resource_id="exolve-drift-suspended",
    )
    await db_session.commit()

    manager = FakeRentalManager(
        attach=AttachedRental(
            provider_resource_id="rent-drift-refund",
            e164_number="+74951234599",
            monthly_fee_minor=30_000,
        ),
        quote=RentalQuote(monthly_fee_minor=50_000),
        regions=[RentalRegion(region_id="1", name="Moscow", monthly_fee_minor=None)],
    )
    await _make_service(db_session, manager).rent_phone_number(_make_request(), test_user.workspace_id)

    await db_session.refresh(suspended)
    await db_session.refresh(sub)
    assert suspended.status == PhoneNumberStatusEnum.ACTIVE
    assert sub.credit_balance == 100_000 - 50_000 + 20_000 - 37_000


async def test_the_finalize_guard_sees_a_release_committed_by_another_session(
    db_session,
    db_connection,
    test_user,
    create_subscription,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)

    class ReleasingFromAnotherSession(FakeRentalManager):
        def __init__(self):
            super().__init__(
                attach=AttachedRental(
                    provider_resource_id="race-778",
                    e164_number="+74951230778",
                    monthly_fee_minor=37_000,
                )
            )

        async def attach(self, spec):
            attached = await super().attach(spec)
            async with rolled_back_session(db_connection) as other:
                await other.execute(
                    update(PhoneNumber)
                    .where(PhoneNumber.status == PhoneNumberStatusEnum.PROVISIONING)
                    .values(status=PhoneNumberStatusEnum.RELEASED)
                )
                await other.commit()
            return attached

    service = _make_service(db_session, ReleasingFromAnotherSession())

    with pytest.raises(RuntimeError, match="reconciled away"):
        await service.rent_phone_number(_make_request(), test_user.workspace_id)


async def test_a_reclaimed_number_is_billed_a_month_from_the_claim_not_from_its_first_renter(
    db_session,
    test_user,
    create_phone_number,
    create_subscription,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    await create_phone_number(
        phone_number="+74950009010",
        sip_provider_resource_id="74950009010",
        created_at=utcnow() - timedelta(days=47),
        **_pooled_overrides(),
    )
    service = _make_service(db_session, FakeRentalManager())

    phone = await service.rent_phone_number(_make_request(friendly_name="Reclaimed"), test_user.workspace_id)

    now = utcnow()
    assert phone.next_charged_at.date() == next_billing_date(now.day, now).date()
    assert phone.next_charged_at - now >= timedelta(days=27)


async def test_a_number_bought_but_left_unrouted_is_pooled_with_its_identity_not_forgotten(
    db_session,
    test_user,
    create_subscription,
    monkeypatch,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    monkeypatch.setattr("src.infrastructure.numbers.exolve_rental_manager.CONFIG.EXOLVE_ALLOW_NUMBER_PURCHASE", True)
    monkeypatch.setattr("src.infrastructure.numbers.exolve_rental_manager.CONFIG.LIVEKIT_SIP_STATIC_IP", "203.0.113.9")
    calls = []

    async def non_idempotent(path, body):
        calls.append(path)
        return {"Id": 1001884} if path == "v1/Lock" else {}

    async def idempotent(path, body):
        calls.append(path)
        if path == "reference/v1/GetList":
            return {
                "categories": [
                    {"type_id": 1104, "category_id": 10000, "type_name": "Мобильный", "category_name": "Обычный"}
                ],
                "regions": [{"region_id": 10230, "description": "Москва"}],
            }
        if path == "v1/GetFree":
            return {"numbers": [{"number_code": "79300655934", "subscription_fee": 150}]}
        if path == "v1/SetCallForwarding":
            raise NumberManagementError("Exolve v1/SetCallForwarding client error: HTTP 400", status_code=400)
        raise AssertionError(f"unexpected Exolve call {path}")

    manager = ExolveRentalManager(http_client=MagicMock())
    manager._api = MagicMock(
        post_non_idempotent=AsyncMock(side_effect=non_idempotent),
        post_idempotent=AsyncMock(side_effect=idempotent),
    )
    service = _make_service(db_session, manager)

    with pytest.raises(NumberManagementError):
        await service.rent_phone_number(
            _make_request(category_name="1104:10000", region_id="10230"),
            test_user.workspace_id,
        )

    bought = (
        await db_session.execute(select(PhoneNumber).where(PhoneNumber.sip_provider_resource_id == "79300655934"))
    ).scalar_one_or_none()
    await db_session.refresh(sub)
    assert "v1/Buy" in calls
    assert (bought.status, bought.workspace_id, bought.monthly_fee_minor) == (
        PhoneNumberStatusEnum.POOLED,
        None,
        15_000,
    )
    assert sub.credit_balance == 100_000
