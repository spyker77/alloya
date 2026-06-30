from uuid import uuid4

import pytest
from sqlalchemy import select
from tests.conftest import FakeRentalManager

from src.enums.billing import SubscriptionStatusEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.models.billing import Subscription
from src.models.phone_number import PhoneNumber
from src.schemas.phone_number import PhoneCapabilities, PhoneNumberRentalRequest
from src.services.numbers import (
    AttachedRental,
    InsufficientBalanceError,
    NumberManagementError,
    RentalCatalog,
    RentalCategory,
    RentalCategoryUnavailableError,
    RentalQuote,
    RentalRegion,
)
from src.services.phone_number import PhoneNumberService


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

    with pytest.raises(ValueError):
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

    # Saga's Phase 1 catches insufficient balance during the pre-debit, before
    # any HTTP call. ``attach`` is never invoked, so no compensation is needed.
    assert manager.attach_calls == []
    assert manager.deactivate_calls == []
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
        regions=[RentalRegion(region_id="1", name="Moscow", monthly_fee_minor=0, setup_fee_minor=0)],  # catalog: free
        quote=RentalQuote(monthly_fee_minor=50_000),  # GetFree: the real price the wallet can't cover
        attach=AttachedRental(provider_resource_id="x", e164_number="+74951234567", monthly_fee_minor=50_000),
    )
    service = _make_service(db_session, manager)

    with pytest.raises(InsufficientBalanceError):
        await service.rent_phone_number(_make_request(), test_user.workspace_id)

    assert manager.attach_calls == []  # guarded before any spend — the number is never bought
    rows = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert rows == []
    sub = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    ).scalar_one()
    assert sub.credit_balance == 10_000  # untouched — no negative balance


@pytest.mark.parametrize(
    "exc",
    [
        RentalCategoryUnavailableError("no available phone numbers"),
        NumberManagementError("voximplant boom"),
    ],
    ids=["category-out-of-stock", "provider-error"],
)
async def test_rent_provider_failure_propagates_without_debit(db_session, test_user, create_subscription, exc):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    manager = FakeRentalManager(attach=exc)
    service = _make_service(db_session, manager)

    with pytest.raises(type(exc)):
        await service.rent_phone_number(_make_request(), test_user.workspace_id)

    assert manager.deactivate_calls == []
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


async def test_release_workspace_rented_phones_releases_rented_only(db_session, test_user, create_phone_number):
    rented_active = await create_phone_number(
        phone_number="+74950000001",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="vox-1",
        country_code="RU",
    )
    rented_suspended = await create_phone_number(
        phone_number="+74950000002",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="vox-2",
        status=PhoneNumberStatusEnum.SUSPENDED,
        country_code="RU",
    )
    byoc = await create_phone_number(
        phone_number="+74950000003",
        source=PhoneNumberSourceEnum.BYOC_SIP,
    )

    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    released = await service.release_workspace_rented_phones(test_user.workspace_id)

    assert released == 2
    assert len(manager.deactivate_calls) == 2
    await db_session.refresh(rented_active)
    await db_session.refresh(rented_suspended)
    await db_session.refresh(byoc)
    assert rented_active.status == PhoneNumberStatusEnum.RELEASED
    assert rented_active.released_at is not None
    assert rented_suspended.status == PhoneNumberStatusEnum.RELEASED
    assert byoc.source == PhoneNumberSourceEnum.BYOC_SIP
    assert byoc.status != PhoneNumberStatusEnum.RELEASED


@pytest.mark.parametrize(
    "catalog_fee,actual_fee,expected_balance_after",
    [
        # Voximplant charged MORE than catalog quoted: extra debit on top of Phase 1 reservation.
        (37_000, 40_000, 100_000 - 40_000),
        # Voximplant charged LESS than catalog quoted: refund the difference.
        (37_000, 35_000, 100_000 - 35_000),
        # No drift: no fee-delta adjustment.
        (37_000, 37_000, 100_000 - 37_000),
    ],
    ids=["upward-drift", "downward-drift", "exact"],
)
async def test_rent_reconciles_fee_delta_when_voximplant_price_drifts(
    db_session, test_user, create_subscription, catalog_fee, actual_fee, expected_balance_after
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    manager = FakeRentalManager(
        attach=AttachedRental(
            provider_resource_id="vox-drift",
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


async def test_compensate_provisional_attach_is_idempotent(db_session, test_user, create_subscription):
    # Phase 2 raises → Phase 1's reservation is compensated. The reconcile cron
    # later re-runs the same compensation and must be a no-op.
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    manager = FakeRentalManager(attach=NumberManagementError("voximplant boom"))
    service = _make_service(db_session, manager)

    with pytest.raises(NumberManagementError):
        await service.rent_phone_number(_make_request(), test_user.workspace_id)

    # First compensation already ran inline; second call (mimicking the cron)
    # finds nothing to compensate and leaves balance + rows untouched.
    await db_session.refresh(sub)
    balance_after_first = sub.credit_balance
    rows_after_first = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )

    await service._compensate_provisional_attach(uuid4(), test_user.workspace_id, 37_000, cost_source="voximplant")

    await db_session.refresh(sub)
    assert sub.credit_balance == balance_after_first
    rows_after_second = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert len(rows_after_first) == len(rows_after_second)
