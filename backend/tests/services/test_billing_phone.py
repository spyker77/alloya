from uuid import uuid4

import pytest
from sqlalchemy import select
from tests.conftest import FakeRentalManager

from src.enums.billing import CostCategoryEnum, SubscriptionStatusEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.models.billing import Subscription
from src.models.call import Call
from src.models.cost_event import CostEvent
from src.services.billing import (
    can_workspace_claim_pooled_phones,
    can_workspace_rent_phones,
    compute_balance_runway,
    debit_balance,
)
from src.services.numbers import InsufficientBalanceError
from src.taskiq.tasks.billing import revive_workspace_suspended_phones_task


async def test_debit_balance_strict_with_category_logs_cost_event(db_session, test_user, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    phone_id = uuid4()

    await debit_balance(
        test_user.workspace_id,
        37_000,
        strict=True,
        cost_category=CostCategoryEnum.PHONE_NUMBER_RENTAL,
        detail={"phone_id": str(phone_id)},
    )

    await db_session.refresh(sub)
    assert sub.credit_balance == 63_000

    events = (
        (
            await db_session.execute(
                select(CostEvent).where(
                    CostEvent.workspace_id == test_user.workspace_id,
                    CostEvent.category == CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(events) == 1
    assert events[0].amount_minor == 37_000
    assert events[0].detail["phone_id"] == str(phone_id)


async def test_debit_balance_strict_raises_when_short_and_does_not_mutate(db_session, test_user, create_subscription):
    workspace_id = test_user.workspace_id
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100)

    with pytest.raises(InsufficientBalanceError) as e:
        await debit_balance(workspace_id, 37_000, strict=True, cost_category=CostCategoryEnum.PHONE_NUMBER_RENTAL)

    assert e.value.required_minor == 37_000
    assert e.value.available_minor == 100
    refreshed = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == workspace_id))
    ).scalar_one()
    assert refreshed.credit_balance == 100


async def test_debit_balance_non_strict_clamps_at_zero(db_session, test_user, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=2_000)

    await debit_balance(test_user.workspace_id, 5_000)

    await db_session.refresh(sub)
    assert sub.credit_balance == 0


async def test_debit_balance_non_strict_no_event_logged(db_session, test_user, create_subscription):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=10_000)

    await debit_balance(test_user.workspace_id, 1_000)

    events = (
        (await db_session.execute(select(CostEvent).where(CostEvent.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert events == []


@pytest.mark.parametrize("amount", [0, -1, -100], ids=["zero", "negative-one", "negative-hundred"])
async def test_debit_balance_no_op_for_non_positive(db_session, test_user, create_subscription, amount):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=50_000)

    await debit_balance(test_user.workspace_id, amount, strict=True)

    await db_session.refresh(sub)
    assert sub.credit_balance == 50_000


async def test_debit_balance_idempotent_per_call(db_session, test_user, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    call = Call(workspace_id=test_user.workspace_id, called_number="+79161234567", outgoing_number="+74951234567")
    db_session.add(call)
    await db_session.flush()

    for _ in range(2):  # the second pass simulates re-finalization
        await debit_balance(
            test_user.workspace_id,
            30_000,
            cost_category=CostCategoryEnum.CUSTOMER_CALL_CHARGE,
            call_id=call.id,
        )

    await db_session.refresh(sub)
    assert sub.credit_balance == 70_000  # debited exactly once (not 40_000)

    events = (
        (
            await db_session.execute(
                select(CostEvent).where(
                    CostEvent.call_id == call.id,
                    CostEvent.category == CostCategoryEnum.CUSTOMER_CALL_CHARGE.value,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(events) == 1  # the partial unique index blocked the duplicate


async def test_compute_balance_runway_no_phones(db_session, test_user, create_subscription):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=50_000)

    runway = await compute_balance_runway(test_user.workspace_id)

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

    runway = await compute_balance_runway(test_user.workspace_id)

    assert runway.balance_minor == 100_000
    assert runway.monthly_burn_minor == 30_000
    assert runway.months_remaining == pytest.approx(100_000 / 30_000)
    assert runway.days_remaining == int((100_000 / 30_000) * 30)


@pytest.mark.parametrize(
    "status, expected",
    [
        (SubscriptionStatusEnum.ACTIVE, True),
        (SubscriptionStatusEnum.PAST_DUE, True),
        (SubscriptionStatusEnum.TRIALING, False),
        (SubscriptionStatusEnum.CANCELLED, False),
    ],
)
async def test_can_workspace_rent_phones_subscription_status_gating(
    db_session,
    test_user,
    create_subscription,
    status,
    expected,
):
    await create_subscription(status=status)

    ok, _ = await can_workspace_rent_phones(test_user.workspace_id)
    assert ok is expected


@pytest.mark.parametrize(
    "status, expected",
    [
        (SubscriptionStatusEnum.ACTIVE, True),
        (SubscriptionStatusEnum.TRIALING, True),
        (SubscriptionStatusEnum.PAST_DUE, False),  # failing renewal must not acquire new billable inventory
        (SubscriptionStatusEnum.CANCELLED, False),
    ],
)
async def test_can_workspace_claim_pooled_phones_subscription_status_gating(
    db_session,
    test_user,
    create_subscription,
    status,
    expected,
):
    await create_subscription(status=status)

    ok, reason = await can_workspace_claim_pooled_phones(test_user.workspace_id)
    assert ok is expected
    if not expected:
        assert reason


async def test_can_workspace_claim_pooled_phones_past_due_reason_is_distinct(
    db_session,
    test_user,
    create_subscription,
):
    await create_subscription(status=SubscriptionStatusEnum.PAST_DUE)

    ok, reason = await can_workspace_claim_pooled_phones(test_user.workspace_id)
    assert ok is False
    assert "просрочена" in reason  # not the cancelled-subscription wording


async def test_debit_balance_increments_period_debit_minor(db_session, test_user, create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000, period_debit_minor=0)

    await debit_balance(test_user.workspace_id, 25_000)

    await db_session.refresh(sub)
    assert sub.period_debit_minor == 25_000


async def test_debit_balance_strict_does_not_increment_period_debit_when_short(
    db_session,
    test_user,
    create_subscription,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100, period_debit_minor=0)

    with pytest.raises(InsufficientBalanceError):
        await debit_balance(
            test_user.workspace_id, 37_000, strict=True, cost_category=CostCategoryEnum.PHONE_NUMBER_RENTAL
        )

    await db_session.refresh(sub)
    assert sub.period_debit_minor == 0


async def test_revive_task_revives_suspended_phone_after_credit(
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

    await revive_workspace_suspended_phones_task(str(test_user.workspace_id))

    await db_session.refresh(phone)
    await db_session.refresh(sub)
    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert phone.suspended_until is None
    assert sub.credit_balance == 50_000 - 37_000


async def test_revive_task_leaves_phone_suspended_if_credit_too_small(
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

    await revive_workspace_suspended_phones_task(str(test_user.workspace_id))

    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.SUSPENDED
