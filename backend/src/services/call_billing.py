from datetime import datetime

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.billing import BillingPlan, Subscription
from src.models.usage_cycle import SubscriptionUsageCycle
from src.services.subscription_period import clear_prepaid_terms
from src.services.usage_cycle import cycle_start_for, rebase_cycle_bundle, rebased_bundle_seconds, roll_usage_cycle
from src.utils.time_utils import utcnow


async def checkpoint_usage_cycle(
    db: AsyncSession,
    subscription: Subscription,
    at: datetime,
) -> SubscriptionUsageCycle:
    await db.flush()
    statement = pg_insert(SubscriptionUsageCycle).values(
        subscription_id=subscription.id,
        starts_at=subscription.usage_cycle_start,
        bundle_seconds_used=subscription.cycle_bundle_seconds_used,
        bundle_adjustment_seconds=0,
        debit_minor=subscription.cycle_debit_minor,
    )
    cycle = (
        await db.execute(
            statement.on_conflict_do_update(
                index_elements=["subscription_id", "starts_at"],
                set_={
                    "bundle_seconds_used": statement.excluded.bundle_seconds_used
                    - SubscriptionUsageCycle.bundle_adjustment_seconds,
                    "debit_minor": statement.excluded.debit_minor,
                    "updated_at": utcnow(),
                },
            ).returning(SubscriptionUsageCycle),
            execution_options={"populate_existing": True},
        )
    ).scalar_one()
    boundary = subscription.current_period_start
    if subscription.previous_plan_id is not None and boundary <= at:
        boundary_cycle = cycle_start_for(subscription, boundary)
        if cycle.starts_at < boundary_cycle == cycle_start_for(subscription, at):
            return cycle
        if subscription.usage_cycle_start <= boundary and boundary_cycle == cycle.starts_at:
            old_plan = await db.get(BillingPlan, subscription.previous_plan_id)
            new_plan = await db.get(BillingPlan, subscription.plan_id)
            if old_plan is None or new_plan is None:
                raise RuntimeError("Cannot reconcile usage without the funded and preceding tariffs")
            rebase_cycle_bundle(
                subscription,
                cycle,
                rebased_bundle_seconds(
                    subscription,
                    old_plan,
                    new_plan,
                    boundary,
                    subscription.cycle_bundle_seconds_used,
                ),
            )
        clear_prepaid_terms(subscription)
    return cycle


async def rebase_bundle_usage(db: AsyncSession, subscription: Subscription, used_seconds: int) -> None:
    now = utcnow()
    cycle = await checkpoint_usage_cycle(db, subscription, now)
    if roll_usage_cycle(subscription, now):
        cycle = await checkpoint_usage_cycle(db, subscription, now)
    rebase_cycle_bundle(subscription, cycle, used_seconds)


async def rebase_renewal_usage(
    db: AsyncSession,
    subscription: Subscription,
    old_plan: BillingPlan,
    at: datetime,
) -> None:
    boundary = subscription.current_period_start
    if old_plan.id == subscription.plan.id or boundary > at or boundary < subscription.usage_cycle_start:
        return
    used = rebased_bundle_seconds(
        subscription,
        old_plan,
        subscription.plan,
        boundary,
        subscription.cycle_bundle_seconds_used,
    )
    await rebase_bundle_usage(db, subscription, used)
