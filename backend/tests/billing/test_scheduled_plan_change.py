from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from src.enums.billing import SubscriptionStatusEnum
from src.models.billing import RENEWAL_DUE_LEAD, BillingPlan, Invoice, Subscription
from src.services.billing import resolve_entitlement
from src.services.billing_invariants import billing_violations
from src.services.payment import PaymentService
from src.services.payment_errors import NoScheduledPlanChange
from src.services.subscription_renewal import process_subscription_renewal
from src.services.subscription_schedule import payment_renews_this_subscription
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.time_utils import utcnow


async def _reload(db_session, sub_id):
    return (
        await db_session.execute(
            select(Subscription).options(selectinload(Subscription.plan)).where(Subscription.id == sub_id)
        )
    ).scalar_one()


async def _run_renewal(sub_id):
    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock):
        return await process_subscription_renewal(str(sub_id))


async def _publish_new_plan_version(db_session, plan, monthly_price):
    plan.is_current = False
    plan.is_active = False
    successor = BillingPlan(
        slug=plan.slug,
        name=plan.name,
        tier=plan.tier,
        monthly_price=monthly_price,
        currency=plan.currency,
        included_minutes=plan.included_minutes,
        price_per_extra_minute=plan.price_per_extra_minute,
        version=plan.version + 1,
        is_current=True,
        is_active=True,
        sort_order=plan.sort_order,
    )
    db_session.add(successor)
    await db_session.commit()
    return successor


@pytest.fixture
async def cheaper_plan(create_billing_plan):
    return await create_billing_plan(slug="scheduled-down", monthly_price=100_000)


@pytest.fixture
async def pricier_plan(create_billing_plan):
    return await create_billing_plan(slug="scheduled-up", monthly_price=300_000)


async def test_a_downgrade_is_scheduled_for_the_period_end_and_moves_no_money(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    period_end = utcnow() + timedelta(days=20)
    sub = await create_subscription(plan=pricier_plan, current_period_end=period_end, credit_balance=7_000)
    await db_session.commit()

    result = await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )

    assert result.invoice is None
    assert result.amount_charged == 0
    assert result.credit_applied == 0
    assert result.scheduled_change is not None
    assert result.scheduled_change.plan.id == cheaper_plan.id
    assert result.scheduled_change.applies_at == period_end

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == pricier_plan.id
    assert refreshed.pending_plan_id == cheaper_plan.id
    assert refreshed.credit_balance == 7_000
    invoices = (
        await db_session.execute(
            select(func.count()).select_from(Invoice).where(Invoice.workspace_id == test_user.workspace_id)
        )
    ).scalar()
    assert invoices == 0


async def test_an_upgrade_still_lands_immediately(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(
        plan=cheaper_plan,
        current_period_end=utcnow() + timedelta(days=20),
        credit_balance=500_000,
    )
    await db_session.commit()

    result = await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=pricier_plan.id,
    )

    assert result.scheduled_change is None
    assert result.invoice is not None
    assert result.amount_charged > 0

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == pricier_plan.id
    assert refreshed.pending_plan_id is None


async def test_the_renewal_moves_the_subscription_onto_the_scheduled_plan_and_charges_its_price(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(
        plan=pricier_plan,
        current_period_end=utcnow() + timedelta(hours=1),
        credit_balance=cheaper_plan.monthly_price,
    )
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )

    result = await _run_renewal(sub.id)

    assert result["status"] == "renewed"
    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == cheaper_plan.id
    assert refreshed.pending_plan_id is None
    assert refreshed.credit_balance == 0
    invoice = (
        (
            await db_session.execute(
                select(Invoice)
                .where(Invoice.workspace_id == test_user.workspace_id)
                .order_by(Invoice.created_at.desc())
            )
        )
        .scalars()
        .first()
    )
    assert invoice is not None
    assert invoice.subtotal == cheaper_plan.monthly_price
    assert invoice.credit_applied == cheaper_plan.monthly_price


async def test_a_scheduled_change_can_be_cancelled_before_the_period_ends(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(plan=pricier_plan, current_period_end=utcnow() + timedelta(days=20))
    await db_session.commit()

    service = PaymentService(db_session)
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    await service.cancel_scheduled_plan_change(test_user.workspace_id)

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.pending_plan_id is None
    assert refreshed.plan_id == pricier_plan.id

    with pytest.raises(NoScheduledPlanChange):
        await service.cancel_scheduled_plan_change(test_user.workspace_id)


async def test_cancelling_the_subscription_drops_the_scheduled_change(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(plan=pricier_plan, current_period_end=utcnow() + timedelta(days=20))
    await db_session.commit()

    service = PaymentService(db_session)
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    await service.cancel_subscription(test_user.workspace_id)

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.cancel_at_period_end is True
    assert refreshed.pending_plan_id is None


async def test_a_second_downgrade_replaces_the_first(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_billing_plan,
    create_subscription,
):
    middle_plan = await create_billing_plan(slug="scheduled-middle", monthly_price=200_000)
    sub = await create_subscription(plan=pricier_plan, current_period_end=utcnow() + timedelta(days=20))
    await db_session.commit()

    service = PaymentService(db_session)
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=middle_plan.id,
    )
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.pending_plan_id == cheaper_plan.id


async def test_an_upgrade_after_a_scheduled_downgrade_clears_the_schedule(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_billing_plan,
    create_subscription,
):
    middle_plan = await create_billing_plan(slug="scheduled-middle-up", monthly_price=200_000)
    sub = await create_subscription(
        plan=middle_plan,
        current_period_end=utcnow() + timedelta(days=20),
        credit_balance=500_000,
    )
    await db_session.commit()

    service = PaymentService(db_session)
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    await service.change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=pricier_plan.id,
    )

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == pricier_plan.id
    assert refreshed.pending_plan_id is None


async def test_a_scheduled_change_onto_a_withdrawn_plan_leaves_the_customer_on_the_current_plan(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(
        plan=pricier_plan,
        current_period_end=utcnow() + timedelta(hours=1),
        credit_balance=pricier_plan.monthly_price,
    )
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    cheaper_plan.is_active = False
    await db_session.commit()

    result = await _run_renewal(sub.id)

    assert result["status"] == "renewed"
    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == pricier_plan.id
    assert refreshed.pending_plan_id is None
    assert refreshed.status == SubscriptionStatusEnum.ACTIVE


async def test_the_downgrade_does_not_land_while_the_paid_period_is_still_running(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(
        plan=pricier_plan,
        current_period_end=utcnow() + RENEWAL_DUE_LEAD / 2,
        provider_token=None,
        credit_balance=0,
    )
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )

    result = await _run_renewal(sub.id)

    assert result == {"status": "skipped", "reason": "no_token_within_grace"}
    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == pricier_plan.id
    assert refreshed.pending_plan_id == cheaper_plan.id
    entitlement = await resolve_entitlement(refreshed)
    assert entitlement.included_seconds_remaining == pricier_plan.included_minutes * 60


async def test_a_renewal_the_bank_never_settles_leaves_the_schedule_standing(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(
        plan=pricier_plan,
        current_period_end=utcnow() + timedelta(hours=1),
        provider_token=None,
        credit_balance=0,
    )
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )

    assert (await _run_renewal(sub.id))["reason"] == "no_token_within_grace"
    assert (await _run_renewal(sub.id))["reason"] == "no_token_within_grace"

    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan_id == pricier_plan.id
    assert refreshed.pending_plan_id == cheaper_plan.id


async def test_a_plan_price_change_carries_the_schedule_onto_the_new_version(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(
        plan=pricier_plan,
        current_period_end=utcnow() + timedelta(hours=1),
        credit_balance=cheaper_plan.monthly_price * 2,
    )
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    raised_price = cheaper_plan.monthly_price + 50_000
    await _publish_new_plan_version(db_session, cheaper_plan, raised_price)

    result = await _run_renewal(sub.id)

    assert result["status"] == "renewed"
    refreshed = await _reload(db_session, sub.id)
    assert refreshed.plan.slug == cheaper_plan.slug
    assert refreshed.plan_id != cheaper_plan.id
    assert refreshed.plan.monthly_price == raised_price
    assert refreshed.pending_plan_id is None
    invoice = (
        (
            await db_session.execute(
                select(Invoice)
                .where(Invoice.workspace_id == test_user.workspace_id)
                .order_by(Invoice.created_at.desc())
            )
        )
        .scalars()
        .first()
    )
    assert invoice.subtotal == raised_price


@pytest.mark.breaks_money_specification
async def test_a_schedule_onto_a_plan_we_can_no_longer_sell_is_a_money_violation(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    await create_subscription(plan=pricier_plan, current_period_end=utcnow() + timedelta(days=20))
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    cheaper_plan.is_active = False
    await db_session.commit()

    broken = await billing_violations(db_session, test_user.workspace_id)

    assert [v.invariant for v in broken] == ["scheduled_change_is_servable"]


@pytest.mark.breaks_money_specification
async def test_a_cancelled_subscription_still_carrying_a_schedule_is_a_money_violation(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(plan=pricier_plan, current_period_end=utcnow() + timedelta(days=20))
    sub.pending_plan_id = cheaper_plan.id
    sub.status = SubscriptionStatusEnum.CANCELLED
    await db_session.commit()

    broken = await billing_violations(db_session, test_user.workspace_id)

    assert "scheduled_change_is_servable" in [v.invariant for v in broken]


async def test_the_schedule_reader_never_touches_the_lazy_plan_relationship(
    db_session,
    test_user,
    cheaper_plan,
    pricier_plan,
    create_subscription,
):
    sub = await create_subscription(plan=pricier_plan, current_period_end=utcnow() + timedelta(days=20))
    await db_session.commit()

    await PaymentService(db_session).change_plan(
        workspace_id=test_user.workspace_id,
        new_plan_id=cheaper_plan.id,
    )
    await db_session.commit()
    db_session.expunge_all()

    bare = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()

    assert await payment_renews_this_subscription(db_session, bare, cheaper_plan.id) is True
    assert await payment_renews_this_subscription(db_session, bare, pricier_plan.id) is True
    assert await payment_renews_this_subscription(db_session, bare, uuid4()) is False
