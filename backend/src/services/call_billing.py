from datetime import datetime

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.billing import Subscription
from src.models.usage_cycle import SubscriptionUsageCycle
from src.services.subscription_period import clear_prepaid_terms
from src.services.usage_cycle import boundary_inside_this_cycle, rebase_cycle_bundle, roll_usage_cycle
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
    settled = subscription.current_period_start <= at and not boundary_inside_this_cycle(subscription, at)
    if subscription.previous_plan_id is not None and settled:
        clear_prepaid_terms(subscription)
    return cycle


async def rebase_bundle_usage(db: AsyncSession, subscription: Subscription, used_seconds: int) -> None:
    now = utcnow()
    cycle = await checkpoint_usage_cycle(db, subscription, now)
    if roll_usage_cycle(subscription, now):
        cycle = await checkpoint_usage_cycle(db, subscription, now)
    rebase_cycle_bundle(subscription, cycle, used_seconds)
