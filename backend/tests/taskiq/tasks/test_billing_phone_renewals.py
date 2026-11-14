from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from src.enums.billing import BalanceReasonEnum, CostCategoryEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.notification import NotificationChannelKindEnum, NotificationChannelStatusEnum, NotificationEventEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.handlers.call_helpers.telephony.livekit_sip_trunks import LiveKitSipTrunkManager
from src.models.billing import Subscription
from src.models.cost_event import CostEvent
from src.models.phone_number import PhoneNumber
from src.models.user_notification_channel import UserNotificationChannel
from src.services.ledger import apply_balance_delta
from src.services.phone_number import PhoneNumberService
from src.taskiq.tasks.billing import (
    PHONE_SUSPEND_GRACE_DAYS,
    charge_phone_renewals_task,
    notify_low_balance_task,
    process_phone_renewal_task,
    reconcile_byoc_dispatch_rules_task,
    reconcile_platform_dispatch_rule_task,
    reconcile_provisioning_phones_task,
    release_expired_suspended_phones_task,
    release_unreleased_cancelled_phones_task,
    revive_funded_suspended_phones_task,
)
from src.utils.billing_dates import next_billing_date
from src.utils.currency import format_amount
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


async def test_process_phone_renewal_warns_when_rental_drains_the_balance(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
    monkeypatch,
):
    enqueued: list[str] = []
    monkeypatch.setattr(
        "src.taskiq.tasks.billing.notify_low_balance_task.kiq",
        AsyncMock(side_effect=lambda ws_id: enqueued.append(ws_id)),
    )
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=60_000)
    phone = await create_phone_number(
        phone_number="+74950000031",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=37_000,
        next_charged_at=utcnow() - timedelta(hours=1),
    )
    await db_session.commit()

    result = await process_phone_renewal_task(str(phone.id))

    assert result["status"] == "renewed"
    await db_session.refresh(sub)
    assert sub.credit_balance == 23_000
    assert enqueued == [str(sub.workspace_id)]
    assert sub.low_balance_notified_at is not None


async def test_process_phone_renewal_does_not_warn_while_balance_is_healthy(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
    monkeypatch,
):
    enqueued: list[str] = []
    monkeypatch.setattr(
        "src.taskiq.tasks.billing.notify_low_balance_task.kiq",
        AsyncMock(side_effect=lambda ws_id: enqueued.append(ws_id)),
    )
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    phone = await create_phone_number(
        phone_number="+74950000032",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=37_000,
        next_charged_at=utcnow() - timedelta(hours=1),
    )
    await db_session.commit()

    await process_phone_renewal_task(str(phone.id))

    await db_session.refresh(sub)
    assert enqueued == []
    assert sub.low_balance_notified_at is None


async def test_a_free_rental_does_not_warn_about_an_unused_wallet(
    db_session,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(credit_balance=0)
    phone = await create_phone_number(
        phone_number="+70000000031",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=0,
        next_charged_at=utcnow() - timedelta(hours=1),
    )
    await db_session.commit()

    with patch("src.taskiq.tasks.billing.notify_low_balance_task.kiq", new_callable=AsyncMock) as notify:
        result = await process_phone_renewal_task(str(phone.id))

    assert result["status"] == "renewed"
    notify.assert_not_awaited()
    await db_session.refresh(sub)
    assert sub.credit_balance == 0
    assert sub.low_balance_notified_at is None


@pytest.mark.parametrize("balance", [0, 49_999, 50_000, 80_000])
@pytest.mark.parametrize("currency", [CurrencyEnum.RUB, CurrencyEnum.BYN])
async def test_low_balance_delivery_rechecks_wallet_and_preserves_package_wording(
    db_session,
    test_user,
    create_subscription,
    create_billing_plan,
    balance,
    currency,
):
    plan = await create_billing_plan(currency=currency)
    sub = await create_subscription(plan=plan, credit_balance=0, low_balance_notified_at=utcnow())
    await apply_balance_delta(db_session, sub, balance, BalanceReasonEnum.TOPUP, {})
    db_session.add(
        UserNotificationChannel(
            user_id=test_user.user.id,
            kind=NotificationChannelKindEnum.TELEGRAM,
            status=NotificationChannelStatusEnum.ACTIVE,
            destination="100000001",
        )
    )
    await db_session.commit()
    delivered = {
        test_user.user.id: {NotificationChannelKindEnum.EMAIL: True, NotificationChannelKindEnum.TELEGRAM: True}
    }

    with patch(
        "src.taskiq.tasks.notification.deliver_to_channels", new_callable=AsyncMock, return_value=delivered
    ) as send:
        result = await notify_low_balance_task(str(test_user.workspace_id))

    if balance >= 50_000:
        assert result == {"status": "skipped", "reason": "balance_recovered"}
        send.assert_not_awaited()
        return
    assert result["status"] == "sent"
    send.assert_awaited_once()
    channels, payload = send.call_args.args
    assert {channel.kind for channel in channels} == {
        NotificationChannelKindEnum.EMAIL,
        NotificationChannelKindEnum.TELEGRAM,
    }
    assert {channel.user_id for channel in channels} == {test_user.user.id}
    assert payload.event is NotificationEventEnum.BALANCE_LOW
    assert format_amount(balance, currency) in payload.body_text
    assert "звонков сверх пакета и аренды номеров" in payload.body_text
    assert "Минуты из действующего пакета доступны и при нулевом балансе" in payload.body_text
    assert "исходящие" not in payload.body_text
    assert payload.link.endswith("/dashboard/settings?tab=billing")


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
        created_at=previous_due - timedelta(days=7),
        rental_anchor_day=previous_due.day,
        next_charged_at=previous_due,
    )
    await db_session.commit()

    await process_phone_renewal_task(str(phone.id))

    await db_session.refresh(phone)
    expected_next = next_billing_date(previous_due.day, previous_due)

    assert phone.rental_anchor_day == previous_due.day
    assert phone.next_charged_at == expected_next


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
    [
        PhoneNumberStatusEnum.SUSPENDED,
        PhoneNumberStatusEnum.POOLED,
        PhoneNumberStatusEnum.RELEASED,
        PhoneNumberStatusEnum.FAILED,
    ],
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


async def test_process_phone_renewal_redelivery_after_heuristic_window_is_idempotent(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    phone = await create_phone_number(
        phone_number="+74950000032",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=37_000,
        next_charged_at=utcnow() - timedelta(hours=1),
    )
    await db_session.commit()

    first = await process_phone_renewal_task(str(phone.id))
    assert first["status"] == "renewed"

    await db_session.execute(
        update(PhoneNumber).where(PhoneNumber.id == phone.id).values(last_charged_at=utcnow() - timedelta(hours=2))
    )
    await db_session.commit()

    second = await process_phone_renewal_task(str(phone.id))

    assert second == {"status": "already_charged"}
    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000 - 37_000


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


async def test_release_expired_suspended_phones_pools_rented_and_releases_forwarding(
    db_session,
    test_user,
    create_phone_number,
):
    expired_rented = await create_phone_number(
        phone_number="+74950000060",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="vox-expired",
        status=PhoneNumberStatusEnum.SUSPENDED,
        suspended_until=utcnow() - timedelta(days=1),
        country_code="RU",
    )
    expired_fwd = await create_phone_number(
        phone_number="+74950000065",
        source=PhoneNumberSourceEnum.BYOC_FORWARDING,
        sip_provider_resource_id="vox-fwd-expired",
        status=PhoneNumberStatusEnum.SUSPENDED,
        suspended_until=utcnow() - timedelta(days=1),
        country_code="RU",
        marketed_number="+74951234565",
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
    assert result["released"] == 2
    await db_session.refresh(expired_rented)
    await db_session.refresh(expired_fwd)
    await db_session.refresh(fresh)
    assert expired_rented.status == PhoneNumberStatusEnum.POOLED
    assert expired_rented.pooled_at is not None
    assert expired_rented.workspace_id is None
    assert expired_fwd.status == PhoneNumberStatusEnum.RELEASED
    assert expired_fwd.released_at is not None
    assert fresh.status == PhoneNumberStatusEnum.SUSPENDED


async def test_release_expired_suspended_phones_skips_platform_number(
    db_session,
    test_user,
    create_phone_number,
    monkeypatch,
):
    monkeypatch.setattr("src.services.phone_number.CONFIG.PLATFORM_CALLER_ID", "+74950000063")

    phone = await create_phone_number(
        phone_number="+74950000063",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        sip_provider_resource_id="74950000063",
        status=PhoneNumberStatusEnum.SUSPENDED,
        suspended_until=utcnow() - timedelta(days=1),
        country_code="RU",
    )
    await db_session.commit()

    result = await release_expired_suspended_phones_task()

    assert result["released"] == 0
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.SUSPENDED


async def test_release_workspace_rented_phones_releases_billable_only(
    db_session,
    test_user,
    create_phone_number,
):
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

    released = await PhoneNumberService(db_session).release_workspace_rented_phones(test_user.workspace_id)
    await db_session.commit()

    assert len(released) == 2
    await db_session.refresh(rented)
    await db_session.refresh(fwd)
    await db_session.refresh(byoc_sip)
    assert rented.status == PhoneNumberStatusEnum.POOLED
    assert rented.workspace_id is None
    assert fwd.status == PhoneNumberStatusEnum.RELEASED
    assert byoc_sip.status != PhoneNumberStatusEnum.RELEASED


async def test_reconcile_provisioning_phones_compensates_stuck_rows(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=50_000)
    starting_balance = sub.credit_balance

    stuck = await create_phone_number(
        phone_number="P-stuck0000000000001",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id=None,
        country_code="RU",
    )
    stuck.created_at = stuck.updated_at = utcnow() - timedelta(minutes=20)
    stuck.rental_reservation_id = uuid4()
    await apply_balance_delta(
        db_session,
        sub,
        -37_000,
        BalanceReasonEnum.PHONE_RENTAL,
        {"phone_id": str(stuck.id), "rental_reservation_id": str(stuck.rental_reservation_id)},
    )
    db_session.add(
        CostEvent(
            workspace_id=test_user.workspace_id,
            category=CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
            amount_minor=37_000,
            currency=CurrencyEnum.RUB,
            source="legacy-provider",
            detail={"phone_id": str(stuck.id), "reason": "rental_attach_provisional"},
        )
    )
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

    surviving = (await db_session.execute(select(PhoneNumber.id))).scalars().all()
    assert stuck.id not in surviving
    assert fresh.id in surviving

    refreshed_sub = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    ).scalar_one()
    assert refreshed_sub.credit_balance == starting_balance

    comp = (
        await db_session.execute(
            select(CostEvent).where(CostEvent.detail["reason"].astext == "rental_attach_compensation")
        )
    ).scalar_one()
    assert comp.source == "exolve"


async def test_reconcile_provisioning_pools_stuck_row_with_bought_number(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=50_000)
    starting_balance = sub.credit_balance

    stuck = await create_phone_number(
        phone_number="+79300655934",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id="vendor-resource-a16f-907b",
        country_code="RU",
        monthly_fee_minor=21_000,
    )
    stuck.created_at = stuck.updated_at = utcnow() - timedelta(minutes=20)
    stuck.rental_reservation_id = uuid4()
    await apply_balance_delta(
        db_session,
        sub,
        -37_000,
        BalanceReasonEnum.PHONE_RENTAL,
        {"phone_id": str(stuck.id), "rental_reservation_id": str(stuck.rental_reservation_id)},
    )
    db_session.add(
        CostEvent(
            workspace_id=test_user.workspace_id,
            category=CostCategoryEnum.PHONE_NUMBER_RENTAL.value,
            amount_minor=37_000,
            currency=CurrencyEnum.RUB,
            source="exolve",
            detail={"phone_id": str(stuck.id), "reason": "rental_attach_provisional"},
        )
    )
    await db_session.commit()

    result = await reconcile_provisioning_phones_task()

    assert result["status"] == "success"
    assert result["pooled"] == 1
    assert result["compensated"] == 0
    await db_session.refresh(stuck)
    assert stuck.status == PhoneNumberStatusEnum.POOLED
    assert stuck.phone_number == "+79300655934"
    assert stuck.pooled_at is not None
    assert stuck.workspace_id is None
    assert stuck.assistant_id is None
    assert stuck.sip_provider_resource_id == "vendor-resource-a16f-907b"
    assert stuck.rental_reservation_id is None

    refreshed_sub = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    ).scalar_one()
    assert refreshed_sub.credit_balance == starting_balance
    costs = list(
        (
            await db_session.execute(select(CostEvent).where(CostEvent.detail["phone_id"].astext == str(stuck.id)))
        ).scalars()
    )
    assert sum(cost.amount_minor for cost in costs) == 37_000
    assert all(cost.detail["reason"] != "rental_attach_compensation" for cost in costs)


async def test_reconcile_provisioning_repools_crashed_claim_without_refund(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=50_000)
    crashed = await create_phone_number(
        phone_number="+74950009014",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id="74950009014",
        country_code="RU",
        monthly_fee_minor=21_000,
    )
    crashed.created_at = crashed.updated_at = utcnow() - timedelta(minutes=20)
    await db_session.commit()

    result = await reconcile_provisioning_phones_task()

    assert result["status"] == "success"
    assert result["pooled"] == 1
    await db_session.refresh(crashed)
    assert crashed.status == PhoneNumberStatusEnum.POOLED
    assert crashed.workspace_id is None
    await db_session.refresh(sub)
    assert sub.credit_balance == 50_000
    comp = (
        await db_session.execute(
            select(CostEvent).where(CostEvent.detail["reason"].astext == "rental_attach_compensation")
        )
    ).scalar_one_or_none()
    assert comp is None


async def test_reconcile_provisioning_never_deletes_byoc_sip(db_session, test_user, create_phone_number):
    stuck_sip = await create_phone_number(
        phone_number="+74951230099",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.PROVISIONING,
        sip_provider_resource_id=None,
    )
    await db_session.execute(
        update(PhoneNumber).where(PhoneNumber.id == stuck_sip.id).values(updated_at=utcnow() - timedelta(minutes=20))
    )
    await db_session.commit()

    result = await reconcile_provisioning_phones_task()

    assert result["status"] == "success"
    assert result["compensated"] == 0
    assert result["sip_failed"] == 1
    await db_session.refresh(stuck_sip)
    assert stuck_sip.status == PhoneNumberStatusEnum.FAILED
    assert stuck_sip.last_test_result["succeeded"] is False
    assert "повторите" in stuck_sip.last_test_result["reason"].lower()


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


async def test_byoc_dispatch_reconciliation_isolates_each_phone_session(
    db_session,
    create_phone_number,
    fresh_session_db,
):
    await create_phone_number(
        phone_number="+74951230101",
        sip_inbound_trunk_id="IT_01",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
    )
    await create_phone_number(
        phone_number="+74951230102",
        sip_inbound_trunk_id="IT_02",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
    )
    await create_phone_number(
        phone_number="+74951230103",
        source=PhoneNumberSourceEnum.BYOC_SIP,
        status=PhoneNumberStatusEnum.ACTIVE,
    )
    sessions = []

    async def reconcile(service, phone_id):
        sessions.append(service.db)
        if len(sessions) == 1:
            raise RuntimeError("livekit unavailable")
        return True

    with patch.object(PhoneNumberService, "reconcile_byoc_dispatch_rule", reconcile):
        result = await reconcile_byoc_dispatch_rules_task()

    assert result == {"status": "partial", "checked": 2, "repaired": 1, "failed": 1}
    assert sessions[0] is not sessions[1]


async def test_a_funded_workspace_has_its_suspended_phones_revived(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
    caplog,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=50_000)
    suspended = await create_phone_number(
        phone_number="+74950000401",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.SUSPENDED,
        sip_provider_resource_id="vox-suspended-1",
        country_code="RU",
        monthly_fee_minor=37_000,
    )
    await db_session.commit()

    with caplog.at_level("ERROR"):
        result = await revive_funded_suspended_phones_task()

    assert result == {"status": "success", "detected": 1, "revived": 1}
    assert any(str(test_user.workspace_id) in r.message for r in caplog.records)
    await db_session.refresh(suspended)
    assert suspended.status == PhoneNumberStatusEnum.ACTIVE


async def test_a_workspace_that_cannot_afford_the_fee_keeps_its_phones_suspended(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100)
    await create_phone_number(
        phone_number="+74950000402",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.SUSPENDED,
        sip_provider_resource_id="vox-suspended-2",
        country_code="RU",
        monthly_fee_minor=37_000,
    )
    await db_session.commit()

    result = await revive_funded_suspended_phones_task()

    assert result == {"status": "success", "detected": 0, "revived": 0}


async def test_a_cancelled_workspace_has_its_held_phones_released(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
    caplog,
):
    await create_subscription(status=SubscriptionStatusEnum.CANCELLED)
    held = await create_phone_number(
        phone_number="+74950000403",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-cancelled-1",
        country_code="RU",
    )
    await db_session.commit()

    with caplog.at_level("ERROR"):
        result = await release_unreleased_cancelled_phones_task()

    assert result == {"status": "success", "detected": 1, "released": 1}
    assert any(str(test_user.workspace_id) in r.message for r in caplog.records)
    await db_session.refresh(held)
    assert held.status == PhoneNumberStatusEnum.POOLED


async def test_a_cancelled_workspace_already_released_needs_no_repair(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    await create_subscription(status=SubscriptionStatusEnum.CANCELLED)
    await create_phone_number(
        phone_number="+74950000404",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="vox-cancelled-2",
        country_code="RU",
    )
    await db_session.commit()
    await PhoneNumberService(db_session).release_workspace_rented_phones(test_user.workspace_id)
    await db_session.commit()

    result = await release_unreleased_cancelled_phones_task()

    assert result == {"status": "success", "detected": 0, "released": 0}


async def test_the_platform_dispatch_rule_is_reconciled_on_its_own_schedule(monkeypatch):
    monkeypatch.setattr(
        LiveKitSipTrunkManager,
        "reconcile_platform_dispatch_rule",
        AsyncMock(return_value="SDR_platform"),
    )

    assert await reconcile_platform_dispatch_rule_task() == {"status": "success", "rule_id": "SDR_platform"}


async def test_a_livekit_outage_leaves_the_platform_rule_alone_and_says_so(monkeypatch):
    monkeypatch.setattr(
        LiveKitSipTrunkManager,
        "reconcile_platform_dispatch_rule",
        AsyncMock(side_effect=RuntimeError("livekit unavailable")),
    )

    result = await reconcile_platform_dispatch_rule_task()

    assert result["status"] == "error"
    assert "livekit unavailable" in result["message"]


async def test_a_suspended_number_tells_the_owner_what_happened_and_how_to_recover(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100)
    phone = await create_phone_number(
        phone_number="+74950000041",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        monthly_fee_minor=37_000,
        next_charged_at=utcnow() - timedelta(hours=1),
    )
    await db_session.commit()

    with patch("src.taskiq.tasks.notification.dispatch_notification_task.kiq", new_callable=AsyncMock) as kiq:
        result = await process_phone_renewal_task(str(phone.id))

    assert result["status"] == "suspended"
    notice = kiq.await_args.kwargs
    assert notice["user_id"] == str(test_user.user.id)
    assert notice["event"] == NotificationEventEnum.PHONE_SUSPENDED.value
    assert "+74950000041" in notice["body_text"]
    assert f"{PHONE_SUSPEND_GRACE_DAYS} дней" in notice["body_text"]
    assert format_amount(37_000, CurrencyEnum.RUB) in notice["body_text"]


async def test_releasing_an_expired_suspension_tells_the_owner(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=0)
    await create_phone_number(
        phone_number="+74950000043",
        source=PhoneNumberSourceEnum.BYOC_FORWARDING,
        status=PhoneNumberStatusEnum.SUSPENDED,
        suspended_until=utcnow() - timedelta(days=1),
    )
    await db_session.commit()

    with patch("src.taskiq.tasks.notification.dispatch_notification_task.kiq", new_callable=AsyncMock) as kiq:
        result = await release_expired_suspended_phones_task()

    assert result["released"] == 1
    notice = kiq.await_args.kwargs
    assert notice["event"] == NotificationEventEnum.PHONE_RELEASED.value
    assert "+74950000043" in notice["body_text"]
