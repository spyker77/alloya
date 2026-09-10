import logging
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.billing import BillingPlan, Subscription

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScheduledPlanChange:
    plan: BillingPlan
    applies_at: datetime


def schedule_plan_change(subscription: Subscription, plan_id: UUID) -> None:
    subscription.pending_plan_id = plan_id
    logger.info(
        f"Subscription {subscription.id} scheduled to move to plan {plan_id} "
        f"at {subscription.current_period_end.isoformat() if subscription.current_period_end else 'period end'}"
    )


def clear_scheduled_plan_change(subscription: Subscription) -> bool:
    if subscription.pending_plan_id is None:
        return False
    subscription.pending_plan_id = None
    return True


def has_scheduled_plan_change(subscription: Subscription) -> bool:
    return subscription.pending_plan_id is not None


def scheduled_change_is_servable(plan: BillingPlan, current_plan: BillingPlan) -> bool:
    return plan.is_active and plan.currency == current_plan.currency


async def load_scheduled_plan_change(db: AsyncSession, subscription: Subscription) -> ScheduledPlanChange | None:
    if not has_scheduled_plan_change(subscription):
        return None
    by_id = {
        plan.id: plan
        for plan in (
            await db.execute(
                select(BillingPlan).where(BillingPlan.id.in_([subscription.pending_plan_id, subscription.plan_id]))
            )
        )
        .scalars()
        .all()
    }
    pinned = by_id.get(subscription.pending_plan_id)
    current = by_id.get(subscription.plan_id)
    if pinned is None or current is None:
        logger.error(f"Subscription {subscription.id} is scheduled onto plan {subscription.pending_plan_id}, now gone")
        return None
    plan = pinned if pinned.is_current else await current_version_of(db, pinned.slug)
    if plan is None or not scheduled_change_is_servable(plan, current):
        logger.error(
            f"Subscription {subscription.id} is scheduled onto «{pinned.slug}», which we can no longer sell — "
            f"the schedule will be dropped at renewal and the current plan renewed instead"
        )
        return None
    return ScheduledPlanChange(plan, subscription.current_period_end or subscription.current_period_start)


async def current_version_of(db: AsyncSession, slug: str) -> BillingPlan | None:
    return (
        await db.execute(select(BillingPlan).where(BillingPlan.slug == slug, BillingPlan.is_current.is_(True)))
    ).scalar_one_or_none()


async def renewal_plan_is_available(db: AsyncSession, subscription: Subscription, plan_id: UUID | None) -> bool:
    if plan_id is None:
        return False
    if subscription.plan_id == plan_id:
        return True
    scheduled = await load_scheduled_plan_change(db, subscription)
    return scheduled is not None and scheduled.plan.id == plan_id


async def payment_renews_this_subscription(db: AsyncSession, subscription: Subscription, plan_id: UUID | None) -> bool:
    if plan_id is None:
        return False
    if plan_id == subscription.plan_id:
        return True
    if subscription.pending_plan_id is None:
        return False
    intended_slug = select(BillingPlan.slug).where(BillingPlan.id == subscription.pending_plan_id).scalar_subquery()
    return (
        await db.execute(select(BillingPlan.id).where(BillingPlan.id == plan_id, BillingPlan.slug == intended_slug))
    ).scalar_one_or_none() is not None
