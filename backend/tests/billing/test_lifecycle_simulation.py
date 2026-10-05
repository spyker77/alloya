import contextlib
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from unittest.mock import AsyncMock, patch

import pytest
import time_machine
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from src.enums.billing import (
    EntitlementHoldReasonEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.payments.base import ChargeOutcome, ChargeResult, WebhookEvent, WebhookEventType
from src.models.billing import BillingPlan, Invoice, Payment, Subscription
from src.services.billing import resolve_entitlement
from src.services.billing_invariants import billing_violations
from src.services.payment import PaymentService
from src.services.plan_catalog import PLAN_CATALOG, _reconcile
from src.services.subscription_renewal import process_subscription_renewal
from src.taskiq.tasks.billing import (
    charge_phone_renewals_task,
    check_billing_invariants_task,
    process_phone_renewal_task,
)
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.billing_dates import next_billing_date
from src.utils.time_utils import utcnow

from ._invariants import assert_billing_holds

START = datetime(2027, 1, 15, 12, 0, tzinfo=UTC)


def _approving_provider(cycle: int):
    provider = AsyncMock()
    provider.charge_saved = AsyncMock(
        return_value=ChargeResult(
            outcome=ChargeOutcome.APPROVED,
            provider_transaction_id=f"tx-{cycle}",
            error=None,
        )
    )
    return provider


async def _renew(sub_id, provider):
    with (
        patch("src.services.subscription_renewal.create_card_provider", return_value=provider),
        patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock),
    ):
        return await process_subscription_renewal(str(sub_id))


async def _with_plan(db_session, sub_id) -> Subscription:
    loaded = await db_session.execute(
        select(Subscription).options(joinedload(Subscription.plan)).where(Subscription.id == sub_id)
    )
    return loaded.unique().scalar_one()


async def _reload(db_session, sub_id) -> Subscription:
    subscription = (await db_session.execute(select(Subscription).where(Subscription.id == sub_id))).scalar_one()
    await db_session.refresh(subscription)
    return subscription


async def test_a_subscription_bills_correctly_for_a_year_of_consecutive_cycles(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
):
    with time_machine.travel(START, tick=False) as clock:
        subscription = await create_subscription(provider_token="tok-saved")
        await db_session.commit()
        sub_id = subscription.id
        await assert_billing_holds(db_session, test_user.workspace_id)

        charged = 0
        for cycle in range(12):
            current = await _reload(db_session, sub_id)
            clock.move_to(current.current_period_end + timedelta(minutes=1))

            result = await _renew(sub_id, _approving_provider(cycle))
            assert result["status"] == "renewed"
            charged += 1

            db_session.expire_all()
            await assert_billing_holds(db_session, test_user.workspace_id)

            renewed = await _reload(db_session, sub_id)
            assert renewed.status == SubscriptionStatusEnum.ACTIVE
            assert renewed.current_period_end > renewed.current_period_start

            served = await _with_plan(db_session, sub_id)
            entitlement = await resolve_entitlement(served)
            assert entitlement.admits is True
            assert entitlement.included_seconds_remaining > 0

        invoices = list(
            (
                await db_session.execute(
                    select(Invoice).where(Invoice.subscription_id == sub_id).order_by(Invoice.period_start)
                )
            ).scalars()
        )
        assert len(invoices) == charged


async def test_a_subscription_left_stale_by_a_dead_worker_is_not_charged_once_per_sweep(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
):
    with time_machine.travel(START, tick=False) as clock:
        subscription = await create_subscription(
            provider_token="tok-saved",
            current_period_end=START - timedelta(days=95),
        )
        await db_session.commit()
        sub_id = subscription.id

        charges = 0
        for sweep in range(4):
            clock.move_to(START + timedelta(days=sweep))
            result = await _renew(sub_id, _approving_provider(sweep))
            if result["status"] == "renewed":
                charges += 1
            db_session.expire_all()

        current = await _reload(db_session, sub_id)

        assert charges == 1
        assert current.current_period_end > utcnow()


async def test_the_rental_clock_and_the_subscription_clock_are_independent_over_a_year(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_phone_number,
):
    with time_machine.travel(START, tick=False) as clock:
        subscription = await create_subscription(provider_token="tok-saved", credit_balance=50_000_000)
        await create_phone_number(
            status=PhoneNumberStatusEnum.ACTIVE,
            source=PhoneNumberSourceEnum.PROVIDER_RENTED,
            monthly_fee_minor=30_000,
            next_charged_at=next_billing_date(START.day, START),
        )
        await db_session.commit()
        sub_id = subscription.id

        rental_charges: list[datetime] = []

        async def charge_inline(pid: str) -> None:
            rental_charges.append(utcnow())
            await process_phone_renewal_task(pid)

        renewals = 0
        for day in range(1, 366):
            clock.move_to(START + timedelta(days=day))

            with patch.object(process_phone_renewal_task, "kiq", side_effect=charge_inline):
                await charge_phone_renewals_task()

            current = await _reload(db_session, sub_id)
            if current.current_period_end <= utcnow():
                result = await _renew(sub_id, _approving_provider(renewals))
                if result["status"] == "renewed":
                    renewals += 1
            db_session.expire_all()

        strides = {(b - a).days for a, b in pairwise(rental_charges)}
        billed_days = {moment.day for moment in rental_charges}

        assert strides <= {28, 29, 30, 31}
        assert len(billed_days) == 1
        assert len(rental_charges) == 12
        assert renewals == 12


async def test_a_crash_after_the_card_is_charged_is_recovered_by_the_reconciler(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
):
    subscription = await create_subscription(
        provider_token="tok-saved",
        current_period_end=utcnow() - timedelta(hours=1),
    )
    await db_session.commit()
    sub_id = subscription.id

    charged = AsyncMock()
    charged.charge_saved = AsyncMock(
        return_value=ChargeResult(
            outcome=ChargeOutcome.APPROVED,
            provider_transaction_id="tx-crash",
            error=None,
        )
    )
    boom = patch(
        "src.services.subscription_renewal.db_context",
        side_effect=[nullcontext(db_session), RuntimeError("worker died mid-settlement")],
    )
    with contextlib.suppress(RuntimeError), boom:
        await _renew(sub_id, charged)

    charged.charge_saved.assert_awaited()
    stranded = (
        (
            await db_session.execute(
                select(Payment).where(
                    Payment.subscription_id == sub_id,
                    Payment.plan_id.isnot(None),
                )
            )
        )
        .scalars()
        .all()
    )

    assert [p.status for p in stranded] == [PaymentStatusEnum.PENDING]


async def test_re_subscribing_late_in_the_month_bills_a_full_month_from_that_day(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    resubscribed_on = datetime(2032, 12, 31, 10, 0, tzinfo=UTC)
    with time_machine.travel(resubscribed_on, tick=False):
        subscription = await create_subscription(
            status=SubscriptionStatusEnum.CANCELLED,
            billing_anchor_day=1,
            current_period_end=datetime(2032, 3, 1, tzinfo=UTC),
        )
        payment = await create_payment(
            amount=test_billing_plan.monthly_price,
            plan_id=test_billing_plan.id,
            provider_transaction_id="txn-winback",
        )
        await db_session.commit()

        await PaymentService(db_session).process_payment_webhook(
            WebhookEvent(
                event_type=WebhookEventType.PAYMENT_SUCCEEDED,
                provider_transaction_id="txn-winback",
                amount=payment.amount,
                currency="RUB",
            ),
            PaymentProviderEnum.CLOUDPAYMENTS,
        )

        revived = await _reload(db_session, subscription.id)

    assert revived.billing_anchor_day == 31
    assert revived.current_period_start == resubscribed_on
    assert revived.current_period_end == datetime(2033, 1, 31, 10, 0, tzinfo=UTC)


@pytest.mark.breaks_money_specification("the violation is the subject: it proves the nightly checker fires")
async def test_the_nightly_invariant_check_reports_a_subscription_that_stopped_billing(
    db_session,
    test_user,
    create_subscription,
    caplog,
):
    await create_subscription(current_period_end=utcnow() - timedelta(days=40))
    await db_session.commit()

    with caplog.at_level("ERROR"):
        result = await check_billing_invariants_task()

    assert result["violations"] >= 1
    assert any("renewal_liveness" in record.message for record in caplog.records)


@pytest.mark.parametrize(
    ("field", "delta"),
    (("monthly_price", 100_000), ("included_minutes", -250), ("price_per_extra_minute", 1_300)),
)
async def test_a_catalog_price_change_never_reprices_an_existing_subscription(
    db_session,
    test_user,
    create_subscription,
    create_payment,
    create_call,
    field,
    delta,
):
    plan = (
        await db_session.execute(
            select(BillingPlan).where(
                BillingPlan.slug == "sprout",
                BillingPlan.is_current,
            ),
        )
    ).scalar_one()
    subscription = await create_subscription(plan=plan)
    payment = await create_payment(
        plan_id=plan.id, subscription_id=subscription.id, amount=plan.monthly_price, currency=plan.currency
    )
    call = await create_call(
        billing_plan_id=plan.id,
        billing_cycle_start=subscription.usage_cycle_start,
        billing_included_seconds=plan.included_minutes * 60,
        currency=plan.currency,
    )
    await db_session.commit()
    subscription_id = subscription.id
    bought_terms = {
        name: getattr(plan, name)
        for name in ("monthly_price", "included_minutes", "price_per_extra_minute", "currency")
    }
    bought_id = plan.id
    bought_version = plan.version

    changed = replace(
        next(spec for spec in PLAN_CATALOG if spec.slug == "sprout"),
        **{field: bought_terms[field] + delta},
    )
    with patch("src.services.plan_catalog.PLAN_CATALOG", (changed,)):
        await _reconcile(db_session)
        await _reconcile(db_session)

    db_session.expire_all()
    still_on = (
        await db_session.execute(
            select(BillingPlan)
            .join(Subscription, Subscription.plan_id == BillingPlan.id)
            .where(Subscription.id == subscription_id)
        )
    ).scalar_one()
    sellable = (
        await db_session.execute(
            select(BillingPlan).where(
                BillingPlan.slug == "sprout",
                BillingPlan.is_current,
            )
        )
    ).scalar_one()

    assert still_on.id == bought_id
    assert {name: getattr(still_on, name) for name in bought_terms} == bought_terms
    assert still_on.version == bought_version
    assert still_on.is_current is False
    assert getattr(sellable, field) == bought_terms[field] + delta
    assert sellable.version == bought_version + 1
    assert sellable.is_active
    assert not still_on.is_active
    await db_session.refresh(payment)
    await db_session.refresh(call)
    assert payment.plan_id == call.billing_plan_id == bought_id
    assert payment.amount == bought_terms["monthly_price"]
    assert call.billing_included_seconds == bought_terms["included_minutes"] * 60


async def test_the_invariant_catches_a_customer_promised_time_but_refused_service(
    db_session,
    test_user,
    create_subscription,
):
    await create_subscription(
        credit_balance=0,
        current_period_end=utcnow() - timedelta(days=3),
        next_retry_at=utcnow() + timedelta(days=11),
        entitlement_hold_until=utcnow() + timedelta(days=11),
        entitlement_hold_reason=EntitlementHoldReasonEnum.INVOICE_TERM,
        cycle_bundle_seconds_used=10**9,
    )
    await db_session.commit()

    violations = await billing_violations(db_session, test_user.workspace_id)

    assert [v.invariant for v in violations] == []


async def test_a_cycle_rolled_inside_a_promised_dunning_window_is_not_a_refill_violation(
    db_session,
    test_user,
    create_subscription,
):
    period_end = utcnow() - timedelta(days=1)
    await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        current_period_end=period_end,
        next_retry_at=utcnow() + timedelta(days=6),
        entitlement_hold_until=utcnow() + timedelta(days=6),
        entitlement_hold_reason=EntitlementHoldReasonEnum.CARD_RETRY,
        usage_cycle_start=period_end,
    )
    await db_session.commit()

    violations = await billing_violations(db_session, test_user.workspace_id)

    assert [v.invariant for v in violations if v.invariant == "usage_cycle_within_period"] == []


@pytest.mark.breaks_money_specification("the violation is the subject: it proves the refill check fires")
async def test_a_cycle_opened_past_every_promise_is_still_a_refill_violation(
    db_session,
    test_user,
    create_subscription,
):
    period_end = utcnow() - timedelta(days=10)
    await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        current_period_end=period_end,
        next_retry_at=period_end + timedelta(days=3),
        usage_cycle_start=period_end + timedelta(days=5),
    )
    await db_session.commit()

    violations = await billing_violations(db_session, test_user.workspace_id)

    assert "usage_cycle_within_period" in [v.invariant for v in violations]
