from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import time_machine
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from src.enums.billing import BillingIntervalEnum, PaymentProviderEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.payments.base import ChargeOutcome, ChargeResult
from src.models.billing import Payment, Subscription
from src.models.phone_number import PhoneNumber
from src.services.billing import resolve_entitlement
from src.services.subscription_renewal import process_subscription_renewal
from src.services.subscription_state import TERMINATION_FLOOR
from src.taskiq.tasks.billing import (
    charge_phone_renewals_task,
    check_subscription_renewals_task,
    process_phone_renewal_task,
    process_subscription_renewal_task,
    reconcile_wire_invoices_task,
    retry_past_due_subscriptions_task,
)
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.billing_dates import next_billing_date

START = datetime(2027, 3, 10, 12, 0, tzinfo=UTC)
HORIZON_DAYS = 200


@dataclass(frozen=True)
class Day:
    day: int
    status: SubscriptionStatusEnum
    admitted: bool
    dunning_attempts: int
    pending_invoices: int


async def _snapshot(db_session, sub_id, day) -> Day:
    db_session.expire_all()
    subscription = (
        (
            await db_session.execute(
                select(Subscription).options(joinedload(Subscription.plan)).where(Subscription.id == sub_id)
            )
        )
        .unique()
        .scalar_one()
    )
    pending = (
        await db_session.execute(
            select(Payment.id).where(
                Payment.subscription_id == sub_id,
                Payment.plan_id.is_not(None),
                Payment.status == PaymentStatusEnum.PENDING,
            )
        )
    ).all()
    entitlement = await resolve_entitlement(subscription)
    return Day(day, subscription.status, entitlement.admits, subscription.dunning_attempts, len(pending))


async def _run_billing_day(card_provider=None) -> None:
    async def inline_renewal(sub_id: str) -> None:
        with (
            patch("src.services.subscription_renewal.create_card_provider", return_value=card_provider),
            patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock),
        ):
            await process_subscription_renewal(sub_id)

    with (
        patch.object(process_subscription_renewal_task, "kiq", side_effect=inline_renewal),
        patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock),
    ):
        await check_subscription_renewals_task()
        await retry_past_due_subscriptions_task()
    with (
        patch("src.services.payment_reconciler.poll_wire_payment", AsyncMock(return_value=None)),
        patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock),
    ):
        await reconcile_wire_invoices_task()


def _summary(timeline: list[Day]) -> dict:
    cancelled_on = next((d.day for d in timeline if d.status is SubscriptionStatusEnum.CANCELLED), None)
    unpaid_days = [d for d in timeline if d.day > 0 and (cancelled_on is None or d.day < cancelled_on)]
    return {
        "admitted_unpaid_days": sum(1 for d in unpaid_days if d.admitted),
        "blocked_days_before_cancel": sum(1 for d in unpaid_days if not d.admitted),
        "cancelled_on_day": cancelled_on,
        "max_dunning_attempts": max(d.dunning_attempts for d in timeline),
        "invoices_issued": max(d.dunning_attempts for d in timeline),
        "final_status": timeline[-1].status.value,
        "admission_flips": sum(1 for a, b in pairwise(timeline) if a.admitted != b.admitted),
    }


async def test_a_wire_customer_who_never_pays_is_measured_over_the_whole_ladder(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    patch_wire_provider,
    tbank_config,
):
    tbank_config()
    with time_machine.travel(START, tick=False) as clock:
        subscription = await create_subscription(
            payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
            credit_balance=0,
            current_period_start=START - timedelta(days=30),
            current_period_end=START,
        )
        await create_legal_entity_profile(entity_name="ООО Молчун", contact_email="bills@molchun.ru")
        await db_session.commit()
        sub_id = subscription.id

        timeline = [await _snapshot(db_session, sub_id, 0)]
        for day in range(1, HORIZON_DAYS + 1):
            clock.move_to(START + timedelta(days=day))
            patch_wire_provider(
                PaymentProviderEnum.TBANK_BUSINESS,
                {"invoiceId": f"tbk_unpaid_{day}", "pdfUrl": "https://x/unpaid.pdf"},
            )
            await _run_billing_day()
            timeline.append(await _snapshot(db_session, sub_id, day))

    summary = _summary(timeline)
    print(f"\nWIRE NEVER-PAYS: {summary}")
    print("  admitted days:", [d.day for d in timeline if d.admitted])

    assert summary["final_status"] == SubscriptionStatusEnum.CANCELLED.value
    assert summary["admitted_unpaid_days"] <= 14
    assert summary["admission_flips"] <= 2
    assert summary["cancelled_on_day"] >= 4 * 21 + TERMINATION_FLOOR.days


async def test_an_abandoned_sbp_plan_purchase_cannot_stop_the_renewal_sweep(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
    create_legal_entity_profile,
    patch_wire_provider,
    tochka_config,
):
    tochka_config()
    with time_machine.travel(START, tick=False) as clock:
        subscription = await create_subscription(
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            credit_balance=0,
            current_period_start=START - timedelta(days=29),
            current_period_end=START + timedelta(days=1),
        )
        await create_legal_entity_profile(entity_name="ООО Чек", contact_email="bills@chek.ru")
        await create_payment(
            plan_id=test_billing_plan.id,
            billing_interval=BillingIntervalEnum.MONTHLY,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            amount=test_billing_plan.monthly_price,
            provider_transaction_id=f"qr-{uuid4().hex[:8]}",
            provider_data={"channel": "sbp_b2b", "qr_id": "qr-abandoned"},
        )
        await db_session.commit()
        sub_id = subscription.id

        timeline = [await _snapshot(db_session, sub_id, 0)]
        for day in range(1, 61):
            clock.move_to(START + timedelta(days=day))
            patch_wire_provider(
                PaymentProviderEnum.TOCHKA_BUSINESS,
                {"Data": {"documentId": f"doc_{day}", "pdfUrl": "https://x/i.pdf"}},
            )
            await _run_billing_day()
            timeline.append(await _snapshot(db_session, sub_id, day))

    summary = _summary(timeline)
    print(f"\nSBP ABANDONED PURCHASE: {summary}")

    assert summary["invoices_issued"] >= 1
    assert not (timeline[-1].status is SubscriptionStatusEnum.ACTIVE and not timeline[-1].admitted)


async def test_a_card_whose_provider_keeps_failing_is_never_stranded_out_of_every_sweep(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_phone_number,
):
    unsupported = AsyncMock()
    unsupported.charge_saved = AsyncMock(
        return_value=ChargeResult(
            outcome=ChargeOutcome.UNSUPPORTED,
            provider_transaction_id=None,
            error="not_configured",
        )
    )
    with time_machine.travel(START, tick=False) as clock:
        subscription = await create_subscription(
            provider_token="tok-saved",
            credit_balance=100_000,
            current_period_start=START - timedelta(days=30),
            current_period_end=START,
        )
        await create_phone_number(
            status=PhoneNumberStatusEnum.ACTIVE,
            source=PhoneNumberSourceEnum.PROVIDER_RENTED,
            monthly_fee_minor=21_000,
            next_charged_at=next_billing_date(START.day, START, BillingIntervalEnum.MONTHLY),
        )
        await db_session.commit()
        sub_id = subscription.id

        async def charge_inline(pid: str) -> None:
            await process_phone_renewal_task(pid)

        timeline = [await _snapshot(db_session, sub_id, 0)]
        for day in range(1, 91):
            clock.move_to(START + timedelta(days=day))
            await _run_billing_day(card_provider=unsupported)
            with patch.object(process_phone_renewal_task, "kiq", side_effect=charge_inline):
                await charge_phone_renewals_task()
            timeline.append(await _snapshot(db_session, sub_id, day))

        db_session.expire_all()
        final = (await db_session.execute(select(Subscription).where(Subscription.id == sub_id))).scalar_one()
        phones = list(
            (
                await db_session.execute(select(PhoneNumber).where(PhoneNumber.workspace_id == final.workspace_id))
            ).scalars()
        )

    summary = _summary(timeline)
    print(f"\nCARD PROVIDER UNSUPPORTED: {summary} next_retry_at={final.next_retry_at} balance={final.credit_balance}")
    print("  phones:", [(p.status.value, p.last_charged_at and p.last_charged_at.date().isoformat()) for p in phones])

    reachable = final.status is SubscriptionStatusEnum.CANCELLED or (
        final.status is SubscriptionStatusEnum.PAST_DUE and final.next_retry_at is not None
    )
    assert reachable
