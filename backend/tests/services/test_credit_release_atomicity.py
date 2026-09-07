from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from taskiq.decor import AsyncTaskiqDecoratedTask
from tests.conftest import FakeRentalManager

from src.enums.billing import (
    BalanceReasonEnum,
    BillingIntervalEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.payments.base import WebhookEvent
from src.models.billing import Subscription
from src.models.phone_number import PhoneNumber
from src.services.ledger import apply_balance_delta
from src.services.payment import PaymentService
from src.services.phone_number import PhoneNumberService
from src.services.subscription_renewal import process_subscription_renewal
from src.utils.time_utils import utcnow


@pytest.fixture
def patched_rental_manager(patch_rental_manager):
    return patch_rental_manager(FakeRentalManager())


@pytest.fixture
def broker_down(monkeypatch):
    async def _refuse(self, *args, **kwargs):
        raise ConnectionError("broker down")

    monkeypatch.setattr(AsyncTaskiqDecoratedTask, "kiq", _refuse)


async def _suspended_phone(create_phone_number, number: str) -> PhoneNumber:
    return await create_phone_number(
        phone_number=number,
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.SUSPENDED,
        monthly_fee_minor=37_000,
        country_code="RU",
        sip_provider_resource_id="exolve-suspended",
    )


async def test_topup_webhook_revives_suspended_phone_without_the_broker(
    db_session,
    test_user,
    create_subscription,
    create_payment,
    create_phone_number,
    patched_rental_manager,
    broker_down,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=0)
    phone = await _suspended_phone(create_phone_number, "+74950000601")
    payment = await create_payment(amount=50_000, status=PaymentStatusEnum.PENDING)
    await db_session.commit()

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-atomic-revive-1",
        amount=50_000,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
    )
    await PaymentService(db_session).process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    await db_session.refresh(phone)
    await db_session.refresh(sub)
    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert phone.suspended_until is None
    assert sub.credit_balance == 50_000 - 37_000


async def test_topup_credit_rolls_back_when_the_revive_fails(
    db_session,
    test_user,
    create_subscription,
    create_payment,
    create_phone_number,
    patched_rental_manager,
    broker_down,
    monkeypatch,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=0)
    await _suspended_phone(create_phone_number, "+74950000602")
    payment = await create_payment(amount=50_000, status=PaymentStatusEnum.PENDING)
    await db_session.commit()

    async def _explode(self, workspace_id):
        raise RuntimeError("revive blew up")

    monkeypatch.setattr(PhoneNumberService, "revive_suspended_phones", _explode)

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-atomic-revive-2",
        amount=50_000,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
    )
    with pytest.raises(RuntimeError):
        await PaymentService(db_session).process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    db_session.expunge_all()
    persisted = (
        await db_session.execute(
            select(Subscription).where(Subscription.id == sub.id).execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert persisted.credit_balance == 0


async def test_downgrade_proration_credit_revives_suspended_phone(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_phone_number,
    patched_rental_manager,
    broker_down,
):
    old_plan = await create_billing_plan(slug="fold-down-old", monthly_price=200_000)
    new_plan = await create_billing_plan(slug="fold-down-new", monthly_price=100_000)
    sub = await create_subscription(plan=old_plan, credit_balance=0)
    phone = await _suspended_phone(create_phone_number, "+74950000603")
    await db_session.commit()

    await PaymentService(db_session).change_plan(test_user.workspace_id, new_plan.id, BillingIntervalEnum.MONTHLY)

    await db_session.refresh(phone)
    await db_session.refresh(sub)
    assert phone.status == PhoneNumberStatusEnum.ACTIVE


async def test_provisional_attach_compensation_revives_suspended_phone(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
    patched_rental_manager,
    broker_down,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=50_000)
    stuck = await create_phone_number(
        phone_number="+74950000604",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.PROVISIONING,
        monthly_fee_minor=50_000,
        country_code="RU",
        sip_provider_resource_id=None,
        rental_reservation_id=uuid4(),
    )
    phone = await _suspended_phone(create_phone_number, "+74950000605")
    await apply_balance_delta(
        db_session,
        sub,
        -50_000,
        BalanceReasonEnum.PHONE_RENTAL,
        {"phone_id": str(stuck.id), "rental_reservation_id": str(stuck.rental_reservation_id)},
    )
    await db_session.commit()
    assert sub.credit_balance == 0

    await PhoneNumberService(db_session)._compensate_provisional_attach(stuck.id, test_user.workspace_id, "exolve_ru")

    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.ACTIVE


async def test_cancel_at_period_end_releases_phones_without_the_broker(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
    broker_down,
):
    sub = await create_subscription(cancel_at_period_end=True, current_period_end=utcnow() - timedelta(hours=1))
    phone = await create_phone_number(
        phone_number="+74950000606",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="exolve-active-1",
    )
    await db_session.commit()

    result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "cancelled"
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.POOLED
    assert phone.workspace_id is None


async def test_full_plan_refund_releases_phones_without_the_broker(
    db_session,
    test_user,
    create_payment,
    create_subscription,
    create_phone_number,
    broker_down,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await create_payment(
        provider_transaction_id="txn-atomic-refund-1",
        amount=100_000,
        plan_id=sub.plan_id,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        status=PaymentStatusEnum.SUCCEEDED,
        service_period_start=sub.current_period_start,
        service_period_end=sub.current_period_end,
    )
    phone = await create_phone_number(
        phone_number="+74950000607",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="exolve-active-2",
    )
    await db_session.commit()

    await PaymentService(db_session).record_refund(
        PaymentProviderEnum.CLOUDPAYMENTS,
        "txn-atomic-refund-1",
        100_000,
        "atomic-refund",
    )

    await db_session.refresh(sub)
    await db_session.refresh(phone)
    assert sub.status == SubscriptionStatusEnum.CANCELLED
    assert phone.status == PhoneNumberStatusEnum.POOLED


async def test_compensating_a_failed_attach_revives_in_the_same_transaction(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
    patched_rental_manager,
    broker_down,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=50_000)
    suspended = await _suspended_phone(create_phone_number, "+74950000621")
    provisional = await create_phone_number(
        phone_number="+74950000622",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.PROVISIONING,
        monthly_fee_minor=50_000,
        country_code="RU",
        sip_provider_resource_id="exolve-provisional",
        rental_reservation_id=uuid4(),
    )
    await apply_balance_delta(
        db_session,
        sub,
        -50_000,
        BalanceReasonEnum.PHONE_RENTAL,
        {"phone_id": str(provisional.id), "rental_reservation_id": str(provisional.rental_reservation_id)},
    )
    await db_session.commit()
    assert sub.credit_balance == 0

    await PhoneNumberService(db_session)._compensate_provisional_attach(
        provisional.id,
        test_user.workspace_id,
        "exolve",
    )

    await db_session.refresh(suspended)
    await db_session.refresh(sub)
    assert suspended.status == PhoneNumberStatusEnum.ACTIVE
    assert sub.credit_balance == 50_000 - 37_000


async def test_a_second_revive_in_one_transaction_does_not_debit_the_fee_twice(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
    patched_rental_manager,
    broker_down,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    phone = await _suspended_phone(create_phone_number, "+74950000641")
    await db_session.commit()

    service = PhoneNumberService(db_session)
    first = await service.revive_suspended_phones(test_user.workspace_id)
    second = await service.revive_suspended_phones(test_user.workspace_id)

    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert [p.id for p in first] == [phone.id]
    assert second == []
    assert sub.credit_balance == 100_000 - 37_000
