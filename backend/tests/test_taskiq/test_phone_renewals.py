from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from tests.conftest import FakeRentalManager

from src.enums.billing import CostCategoryEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.models.billing import Subscription
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.services.numbers import AttachedRental
from src.taskiq.tasks.billing import (
    PHONE_SUSPEND_GRACE_DAYS,
    charge_phone_renewals_task,
    process_phone_renewal_task,
    reconcile_pending_revives_task,
    reconcile_provisioning_phones_task,
    reconcile_voximplant_orphans_task,
    release_expired_suspended_phones_task,
    release_workspace_phones_task,
)
from src.utils.time_utils import utcnow


async def test_charge_phone_renewals_task_enqueues_due_active_rented_only(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    now = utcnow()
    due = await create_phone_number(
        phone_number="+74950000020",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=37_000,
        next_charged_at=now - timedelta(hours=1),
    )
    await create_phone_number(
        phone_number="+74950000021",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=37_000,
        next_charged_at=now + timedelta(days=10),
    )
    await create_phone_number(
        phone_number="+74950000022",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=37_000,
        next_charged_at=now - timedelta(hours=1),
        status=PhoneNumberStatusEnum.SUSPENDED,
    )
    # BYOC must never be enqueued.
    await create_phone_number(
        phone_number="+74950000023",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        next_charged_at=now - timedelta(hours=1),
    )
    await db_session.commit()

    with patch.object(process_phone_renewal_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await charge_phone_renewals_task()

    assert result["status"] == "success"
    assert result["enqueued"] == 1
    mock_kiq.assert_any_call(str(due.id))


async def test_process_phone_renewal_renews_when_funded(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    now = utcnow()
    phone = await create_phone_number(
        phone_number="+74950000030",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=37_000,
        next_charged_at=now - timedelta(hours=1),
    )
    await db_session.commit()

    result = await process_phone_renewal_task(str(phone.id))

    assert result["status"] == "renewed"
    await db_session.refresh(phone)
    assert phone.last_charged_at is not None
    assert phone.next_charged_at > now
    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000 - 37_000


async def test_process_phone_renewal_anchors_from_previous_due_date(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    previous_due = utcnow() - timedelta(hours=2)
    phone = await create_phone_number(
        phone_number="+74950000031",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=37_000,
        next_charged_at=previous_due,
    )
    await db_session.commit()

    await process_phone_renewal_task(str(phone.id))

    await db_session.refresh(phone)
    expected_next = previous_due + timedelta(days=30)
    drift = abs((phone.next_charged_at - expected_next).total_seconds())
    assert drift < 1, f"Anchor drift: {drift}s between expected {expected_next} and actual {phone.next_charged_at}"


async def test_process_phone_renewal_suspends_on_insufficient_balance(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100)
    phone = await create_phone_number(
        phone_number="+74950000040",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=37_000,
        next_charged_at=utcnow() - timedelta(hours=1),
    )
    await db_session.commit()

    result = await process_phone_renewal_task(str(phone.id))

    assert result["status"] == "suspended"
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.SUSPENDED
    assert phone.suspended_until is not None
    assert phone.suspended_until > utcnow() + timedelta(days=PHONE_SUSPEND_GRACE_DAYS - 1)


async def test_process_phone_renewal_skips_when_phone_missing(db_session, test_user, create_subscription):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    result = await process_phone_renewal_task(str(uuid4()))
    assert result == {"status": "skipped"}


async def test_process_phone_renewal_skips_byoc_rows(db_session, test_user, create_subscription, create_phone_number):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    phone = await create_phone_number(
        phone_number="+74950000051",
        source=PhoneNumberSourceEnum.BYOC_SIP,
    )
    await db_session.commit()

    result = await process_phone_renewal_task(str(phone.id))
    assert result == {"status": "skipped"}


@pytest.mark.parametrize(
    "status",
    [PhoneNumberStatusEnum.SUSPENDED, PhoneNumberStatusEnum.RELEASED, PhoneNumberStatusEnum.FAILED],
)
async def test_process_phone_renewal_skips_non_active(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
    status,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    phone = await create_phone_number(
        phone_number="+74950000050",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=37_000,
        status=status,
    )
    await db_session.commit()

    result = await process_phone_renewal_task(str(phone.id))

    assert result["status"] == "skipped"


async def test_charge_phone_renewals_task_includes_byoc_forwarding(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    now = utcnow()
    fwd = await create_phone_number(
        phone_number="+74950000080",
        source=PhoneNumberSourceEnum.BYOC_FORWARDING,
        marketed_number="+74951234580",
        monthly_fee_minor=37_000,
        next_charged_at=now - timedelta(hours=1),
    )
    rented = await create_phone_number(
        phone_number="+74950000081",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=37_000,
        next_charged_at=now - timedelta(hours=1),
    )
    await create_phone_number(
        phone_number="+74950000082",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        next_charged_at=now - timedelta(hours=1),
    )
    await db_session.commit()

    with patch.object(process_phone_renewal_task, "kiq", new_callable=AsyncMock) as mock_kiq:
        result = await charge_phone_renewals_task()

    assert result["enqueued"] == 2
    enqueued_ids = {call.args[0] for call in mock_kiq.await_args_list}
    assert {str(fwd.id), str(rented.id)} == enqueued_ids


async def test_process_phone_renewal_renews_byoc_forwarding(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    phone = await create_phone_number(
        phone_number="+74950000090",
        source=PhoneNumberSourceEnum.BYOC_FORWARDING,
        marketed_number="+74951234590",
        monthly_fee_minor=37_000,
        next_charged_at=utcnow() - timedelta(hours=1),
    )
    await db_session.commit()

    result = await process_phone_renewal_task(str(phone.id))

    assert result["status"] == "renewed"
    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000 - 37_000


async def test_release_expired_suspended_phones_releases_via_provider(
    db_session,
    test_user,
    create_phone_number,
    monkeypatch,
):
    fake = FakeRentalManager()
    monkeypatch.setattr("src.services.phone_number.get_rental_manager", lambda _c: fake)

    expired = await create_phone_number(
        phone_number="+74950000060",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="vox-expired",
        status=PhoneNumberStatusEnum.SUSPENDED,
        suspended_until=utcnow() - timedelta(days=1),
        country_code="RU",
    )
    fresh = await create_phone_number(
        phone_number="+74950000061",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="vox-fresh",
        status=PhoneNumberStatusEnum.SUSPENDED,
        suspended_until=utcnow() + timedelta(days=10),
        country_code="RU",
    )
    await db_session.commit()

    result = await release_expired_suspended_phones_task()

    assert result["status"] == "success"
    assert result["released"] == 1
    rows = (
        (await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    surviving_ids = {r.id for r in rows}
    assert expired.id not in surviving_ids
    assert fresh.id in surviving_ids
    assert len(fake.deactivate_calls) == 1


async def test_release_workspace_phones_task_releases_billable_only(
    db_session,
    test_user,
    create_phone_number,
    monkeypatch,
):
    fake = FakeRentalManager()
    monkeypatch.setattr("src.services.phone_number.get_rental_manager", lambda _c: fake)

    rented = await create_phone_number(
        phone_number="+74950000200",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="vox-rented",
        country_code="RU",
    )
    fwd = await create_phone_number(
        phone_number="+74950000201",
        source=PhoneNumberSourceEnum.BYOC_FORWARDING,
        sip_provider_resource_id="vox-fwd",
        country_code="RU",
        marketed_number="+74951234599",
    )
    byoc_sip = await create_phone_number(
        phone_number="+74950000202",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        sip_provider_resource_id="vox-sip",
    )
    await db_session.commit()

    result = await release_workspace_phones_task(str(test_user.workspace_id))

    assert result["status"] == "success"
    assert result["released"] == 2
    await db_session.refresh(rented)
    await db_session.refresh(fwd)
    await db_session.refresh(byoc_sip)
    assert rented.status == PhoneNumberStatusEnum.RELEASED
    assert fwd.status == PhoneNumberStatusEnum.RELEASED
    # BYOC SIP is the customer's own carrier — never released by saga.
    assert byoc_sip.status != PhoneNumberStatusEnum.RELEASED
    assert len(fake.deactivate_calls) == 2


async def test_reconcile_provisioning_phones_compensates_stuck_rows(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=50_000)
    starting_balance = sub.credit_balance

    # Stuck PROVISIONING phone: no resource_id, created >5 minutes ago.
    stuck = await create_phone_number(
        phone_number="P-stuck0000000000001",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id=None,
        country_code="RU",
    )
    stuck.created_at = utcnow() - timedelta(minutes=10)
    sub.credit_balance -= 37_000  # mirror the Phase 1 debit
    db_session.add(
        CostEvent(
            workspace_id=test_user.workspace_id,
            category=CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
            amount_minor=37_000,
            currency=CurrencyEnum.RUB,
            source="voximplant",
            detail={"phone_id": str(stuck.id), "reason": "rental_attach_provisional"},
        )
    )
    # Fresh PROVISIONING phone (just created): should NOT be touched.
    fresh = await create_phone_number(
        phone_number="P-fresh0000000000001",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id=None,
        country_code="RU",
    )
    await db_session.commit()

    result = await reconcile_provisioning_phones_task()

    assert result["status"] == "success"
    assert result["compensated"] == 1

    # Stuck row removed, balance refunded, fresh row left alone.
    surviving = (await db_session.execute(select(PhoneNumber.id))).scalars().all()
    assert stuck.id not in surviving
    assert fresh.id in surviving

    refreshed_sub = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    ).scalar_one()
    assert refreshed_sub.credit_balance == starting_balance

    # RU/Exolve refund attributes to exolve, not the voximplant default — keeps per-provider reconciliation honest.
    comp = (
        await db_session.execute(
            select(CostEvent).where(CostEvent.detail["reason"].astext == "rental_attach_compensation")
        )
    ).scalar_one()
    assert comp.source == "exolve"


async def test_reconcile_provisioning_never_deletes_byoc_sip(db_session, test_user, create_phone_number):
    stuck_sip = await create_phone_number(
        phone_number="+74951230099",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id=None,
    )
    await db_session.execute(
        update(PhoneNumber).where(PhoneNumber.id == stuck_sip.id).values(updated_at=utcnow() - timedelta(minutes=10))
    )
    await db_session.commit()

    result = await reconcile_provisioning_phones_task()

    assert result["status"] == "success"
    assert result["compensated"] == 0
    assert result["sip_failed"] == 1
    await db_session.refresh(stuck_sip)
    assert stuck_sip.status == PhoneNumberStatusEnum.FAILED  # surfaced for retry, row intact


async def test_reconcile_provisioning_leaves_fresh_byoc_sip_alone(db_session, test_user, create_phone_number):
    fresh_sip = await create_phone_number(
        phone_number="+74951230098",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id=None,
    )
    await db_session.commit()

    result = await reconcile_provisioning_phones_task()

    assert result["sip_failed"] == 0
    await db_session.refresh(fresh_sip)
    assert fresh_sip.status == PhoneNumberStatusEnum.PROVISIONING


async def test_reconcile_voximplant_orphans_deactivates_unknown_numbers(
    db_session,
    test_user,
    create_phone_number,
    monkeypatch,
):
    # We own ``vox-known``; the rest are orphans on the Voximplant side.
    await create_phone_number(
        phone_number="+74950000301",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="vox-known",
        country_code="RU",
    )
    await db_session.commit()

    fake = FakeRentalManager(
        owned=[
            AttachedRental(provider_resource_id="vox-known", e164_number="+74950000301", monthly_fee_minor=37_000),
            AttachedRental(provider_resource_id="vox-orphan-1", e164_number="+74958887701", monthly_fee_minor=37_000),
            AttachedRental(provider_resource_id="vox-orphan-2", e164_number="+74958887702", monthly_fee_minor=37_000),
        ]
    )
    monkeypatch.setattr("src.taskiq.tasks.billing.all_rental_managers", lambda: [fake])

    result = await reconcile_voximplant_orphans_task()

    assert result == {"status": "success", "deactivated": 2}
    deactivated_ids = {a.provider_resource_id for a in fake.deactivate_calls}
    assert deactivated_ids == {"vox-orphan-1", "vox-orphan-2"}


async def test_reconcile_voximplant_orphans_skips_when_all_known(
    db_session,
    test_user,
    create_phone_number,
    monkeypatch,
):
    await create_phone_number(
        phone_number="+74950000302",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="vox-only-known",
        country_code="RU",
    )
    await db_session.commit()

    fake = FakeRentalManager(
        owned=[
            AttachedRental(provider_resource_id="vox-only-known", e164_number="+74950000302", monthly_fee_minor=37_000),
        ]
    )
    monkeypatch.setattr("src.taskiq.tasks.billing.all_rental_managers", lambda: [fake])

    result = await reconcile_voximplant_orphans_task()

    assert result == {"status": "success", "deactivated": 0}
    assert fake.deactivate_calls == []


async def test_reconcile_pending_revives_task_revives_when_balance_covers_fee(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=50_000)
    suspended = await create_phone_number(
        phone_number="+74950000401",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.SUSPENDED,
        sip_provider_resource_id="vox-suspended-1",
        country_code="RU",
        monthly_fee_minor=37_000,
    )
    await db_session.commit()

    result = await reconcile_pending_revives_task()

    assert result["status"] == "success"
    assert result["revived_workspaces"] == 1
    await db_session.refresh(suspended)
    await db_session.refresh(sub)
    assert suspended.status == PhoneNumberStatusEnum.ACTIVE
    assert sub.credit_balance == 50_000 - 37_000


async def test_reconcile_pending_revives_task_skips_when_balance_too_low(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    # Balance > 0 but < monthly fee — workspace returned by the query but
    # ``revive_suspended_phones`` declines to revive (returns 0).
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100)
    suspended = await create_phone_number(
        phone_number="+74950000402",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.SUSPENDED,
        sip_provider_resource_id="vox-suspended-2",
        country_code="RU",
        monthly_fee_minor=37_000,
    )
    await db_session.commit()

    result = await reconcile_pending_revives_task()

    assert result == {"status": "success", "revived_workspaces": 0}
    await db_session.refresh(suspended)
    assert suspended.status == PhoneNumberStatusEnum.SUSPENDED


async def test_reconcile_pending_revives_task_no_op_when_no_suspended(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    # Workspaces with positive balance + only ACTIVE phones aren't touched.
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    await create_phone_number(
        phone_number="+74950000403",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-active",
        country_code="RU",
    )
    await db_session.commit()

    result = await reconcile_pending_revives_task()

    assert result == {"status": "success", "revived_workspaces": 0}
