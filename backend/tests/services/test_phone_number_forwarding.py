import pytest

pytestmark = pytest.mark.xdist_group(name="rental_cache")

from sqlalchemy import select
from tests.conftest import FakeRentalManager

from src.enums.billing import SubscriptionStatusEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum, PhoneUnavailableReasonEnum
from src.models.phone_number import PhoneNumber
from src.schemas.phone_number import ByocForwardingCreate
from src.services.numbers import AttachedRental, InsufficientBalanceError
from src.services.phone_number import PhoneNumberService


def _make_service(db_session, manager: FakeRentalManager) -> PhoneNumberService:
    return PhoneNumberService(db_session, rental_manager_factory=lambda _country: manager)


def _make_request(**overrides) -> ByocForwardingCreate:
    payload = {
        "marketed_number": "+74951234500",
        "country_code": "RU",
        "category_name": "RU MOBILE",
        "region_id": "1",
        "friendly_name": "Reception",
    }
    payload.update(overrides)
    return ByocForwardingCreate(**payload)


async def test_attach_byoc_forwarding_persists_active_with_marketed_number(db_session, test_user, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    manager = FakeRentalManager(
        attach=AttachedRental(
            provider_resource_id="vox-fwd-1",
            e164_number="+74958887700",
            monthly_fee_minor=37_000,
        )
    )
    service = _make_service(db_session, manager)

    phone = await service.attach_byoc_forwarding(_make_request(), test_user.workspace_id)

    assert phone.source == PhoneNumberSourceEnum.BYOC_FORWARDING
    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert phone.phone_number == "+74958887700"
    assert phone.marketed_number == "+74951234500"
    # SMS forced off; forwarded calls don't carry SMS through.
    assert phone.capabilities == {"voice": True, "sms": False}

    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000 - 37_000


async def test_attach_byoc_forwarding_rejects_insufficient_balance_without_calling_provider(
    db_session, test_user, create_subscription
):
    workspace_id = test_user.workspace_id
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100)
    manager = FakeRentalManager(
        attach=AttachedRental(
            provider_resource_id="vox-fwd-2",
            e164_number="+74958887701",
            monthly_fee_minor=37_000,
        )
    )
    service = _make_service(db_session, manager)

    with pytest.raises(InsufficientBalanceError):
        await service.attach_byoc_forwarding(_make_request(), workspace_id)

    # Saga's Phase 1 catches insufficient balance during the pre-debit, before
    # any HTTP call. ``attach`` is never invoked, so no compensation is needed.
    assert manager.attach_calls == []
    assert manager.deactivate_calls == []
    rows = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == workspace_id))).scalars().all()
    )
    assert rows == []


@pytest.mark.parametrize(
    "status",
    [SubscriptionStatusEnum.TRIALING, SubscriptionStatusEnum.CANCELLED],
    ids=["trialing", "cancelled"],
)
async def test_attach_byoc_forwarding_blocked_by_subscription_status(
    db_session, test_user, create_subscription, status
):
    await create_subscription(status=status)
    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    with pytest.raises(PermissionError):
        await service.attach_byoc_forwarding(_make_request(), test_user.workspace_id)

    assert manager.attach_calls == []


async def test_byoc_forwarding_excluded_from_outbound_selection(db_session, test_user, create_phone_number):
    await create_phone_number(
        phone_number="+74958887702",
        source=PhoneNumberSourceEnum.BYOC_FORWARDING,
        marketed_number="+74951234500",
    )
    service = _make_service(db_session, FakeRentalManager())

    phone, reason = await service.get_available_phone_for_workspace(test_user.workspace_id)

    assert phone is None
    assert reason == PhoneUnavailableReasonEnum.NO_PHONES_CONFIGURED


async def test_byoc_forwarding_not_excluded_when_other_active_phone_exists(db_session, test_user, create_phone_number):
    await create_phone_number(
        phone_number="+74958887703",
        source=PhoneNumberSourceEnum.BYOC_FORWARDING,
        marketed_number="+74951234501",
    )
    rented = await create_phone_number(
        phone_number="+74958887704",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
    )
    service = _make_service(db_session, FakeRentalManager())

    phone, reason = await service.get_available_phone_for_workspace(test_user.workspace_id)

    assert phone is not None
    assert phone.id == rented.id
    assert reason is None


async def test_release_workspace_rented_phones_includes_byoc_forwarding(db_session, test_user, create_phone_number):
    fwd = await create_phone_number(
        phone_number="+74958887705",
        source=PhoneNumberSourceEnum.BYOC_FORWARDING,
        sip_provider_resource_id="vox-fwd-1",
        country_code="RU",
        marketed_number="+74951234502",
    )
    rented = await create_phone_number(
        phone_number="+74958887706",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="vox-rent-1",
        country_code="RU",
    )
    byoc_sip = await create_phone_number(
        phone_number="+74958887707",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        sip_provider_resource_id="vox-sip-1",
    )

    manager = FakeRentalManager()
    service = _make_service(db_session, manager)

    released = await service.release_workspace_rented_phones(test_user.workspace_id)

    assert released == 2
    assert len(manager.deactivate_calls) == 2
    await db_session.refresh(fwd)
    await db_session.refresh(rented)
    await db_session.refresh(byoc_sip)
    assert fwd.status == PhoneNumberStatusEnum.RELEASED
    assert rented.status == PhoneNumberStatusEnum.RELEASED
    assert byoc_sip.status != PhoneNumberStatusEnum.RELEASED
