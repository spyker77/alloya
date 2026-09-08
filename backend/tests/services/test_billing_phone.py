import pytest
from tests.conftest import FakeRentalManager

from src.enums.billing import SubscriptionStatusEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.services.billing import (
    compute_balance_runway,
    rental_admission,
    workspace_subscription,
)
from src.services.phone_number import PhoneNumberService


async def test_compute_balance_runway_no_phones(db_session, test_user, create_subscription):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=50_000)

    runway = await compute_balance_runway(db_session, test_user.workspace_id)

    assert runway.balance_minor == 50_000
    assert runway.monthly_burn_minor == 0
    assert runway.months_remaining is None
    assert runway.days_remaining is None


async def test_compute_balance_runway_sums_active_rented_only(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)

    await create_phone_number(
        phone_number="+74950000010",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=20_000,
    )
    await create_phone_number(
        phone_number="+74950000011",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=10_000,
    )
    # SUSPENDED must NOT count — customer is in grace, we don't bill them.
    await create_phone_number(
        phone_number="+74950000012",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=50_000,
        status=PhoneNumberStatusEnum.SUSPENDED,
    )
    # BYOC fees never count — they're not on our wallet.
    await create_phone_number(
        phone_number="+74950000013",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        monthly_fee_minor=50_000,
    )

    runway = await compute_balance_runway(db_session, test_user.workspace_id)

    assert runway.balance_minor == 100_000
    assert runway.monthly_burn_minor == 30_000
    assert runway.months_remaining == pytest.approx(100_000 / 30_000)
    assert runway.days_remaining == int((100_000 / 30_000) * 30)


@pytest.mark.parametrize(
    "status, expected",
    [
        (SubscriptionStatusEnum.ACTIVE, True),
        (SubscriptionStatusEnum.PAST_DUE, False),
        (SubscriptionStatusEnum.TRIALING, False),
        (SubscriptionStatusEnum.CANCELLED, False),
    ],
)
async def test_a_new_rental_is_gated_by_subscription_status(
    db_session,
    test_user,
    create_subscription,
    status,
    expected,
):
    await create_subscription(status=status)

    ok, _ = rental_admission(await workspace_subscription(test_user.workspace_id), new_rental=True)
    assert ok is expected


async def test_rent_gate_blocks_at_spend_cap(db_session, test_user, create_subscription):
    await create_subscription(spend_cap=50_000, cycle_debit_minor=50_000)

    ok, reason = rental_admission(await workspace_subscription(test_user.workspace_id), new_rental=True)

    assert ok is False
    assert "лимит" in reason.lower()


async def test_rent_gate_allows_below_spend_cap(db_session, test_user, create_subscription):
    await create_subscription(spend_cap=50_000, cycle_debit_minor=49_999)

    ok, _ = rental_admission(await workspace_subscription(test_user.workspace_id), new_rental=True)

    assert ok is True


@pytest.mark.parametrize(
    "status, expected",
    [
        (SubscriptionStatusEnum.ACTIVE, True),
        (SubscriptionStatusEnum.TRIALING, True),
        (SubscriptionStatusEnum.PAST_DUE, False),  # failing renewal must not acquire new billable inventory
        (SubscriptionStatusEnum.CANCELLED, False),
    ],
)
async def test_a_pooled_claim_is_gated_by_subscription_status(
    db_session,
    test_user,
    create_subscription,
    status,
    expected,
):
    await create_subscription(status=status)

    ok, reason = rental_admission(await workspace_subscription(test_user.workspace_id), new_rental=False)
    assert ok is expected
    if not expected:
        assert reason


async def test_a_pooled_claim_past_due_gives_its_own_reason(
    db_session,
    test_user,
    create_subscription,
):
    await create_subscription(status=SubscriptionStatusEnum.PAST_DUE)

    ok, reason = rental_admission(await workspace_subscription(test_user.workspace_id), new_rental=False)
    assert ok is False
    assert "просрочена" in reason  # not the cancelled-subscription wording


async def test_revive_revives_suspended_phone_after_credit(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
    monkeypatch,
):
    monkeypatch.setattr("src.services.phone_number.get_rental_manager", lambda _c: FakeRentalManager())
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=50_000)
    phone = await create_phone_number(
        phone_number="+74950000099",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.SUSPENDED,
        monthly_fee_minor=37_000,
        country_code="RU",
    )
    await db_session.commit()

    await PhoneNumberService(db_session).revive_suspended_phones(test_user.workspace_id)
    await db_session.commit()

    await db_session.refresh(phone)
    await db_session.refresh(sub)
    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert phone.suspended_until is None
    assert sub.credit_balance == 50_000 - 37_000


async def test_revive_leaves_phone_suspended_if_credit_too_small(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
    monkeypatch,
):
    monkeypatch.setattr("src.services.phone_number.get_rental_manager", lambda _c: FakeRentalManager())
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100)
    phone = await create_phone_number(
        phone_number="+74950000100",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.SUSPENDED,
        monthly_fee_minor=37_000,
        country_code="RU",
    )
    await db_session.commit()

    await PhoneNumberService(db_session).revive_suspended_phones(test_user.workspace_id)
    await db_session.commit()

    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.SUSPENDED
