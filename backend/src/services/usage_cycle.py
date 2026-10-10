import logging
from datetime import datetime

from src.models.billing import BillingPlan, Subscription
from src.models.usage_cycle import SubscriptionUsageCycle
from src.utils.billing_dates import add_months

logger = logging.getLogger(__name__)


def usage_anchor(subscription: Subscription) -> int:
    return subscription.usage_anchor_day or subscription.billing_anchor_day


def service_until_for(subscription: Subscription) -> datetime | None:
    service_until = subscription.current_period_end
    promised_until = subscription.entitlement_hold_until
    if promised_until is not None and (service_until is None or promised_until > service_until):
        return promised_until
    return service_until


def cycle_start_for(subscription: Subscription, now: datetime) -> datetime:
    anchor = subscription.usage_cycle_start
    service_until = service_until_for(subscription)
    months = (now.year - anchor.year) * 12 + now.month - anchor.month
    while months > 0:
        candidate = add_months(usage_anchor(subscription), anchor, months)
        if candidate <= now and (service_until is None or candidate < service_until):
            return candidate
        months -= 1
    return anchor


def cycle_end_for(subscription: Subscription, now: datetime) -> datetime:
    start = cycle_start_for(subscription, now)
    return add_months(usage_anchor(subscription), start, 1)


def cycle_is_current(subscription: Subscription, now: datetime) -> bool:
    anchor_day = usage_anchor(subscription)
    return subscription.usage_cycle_start <= now < add_months(anchor_day, subscription.usage_cycle_start, 1)


def is_stale(subscription: Subscription, now: datetime) -> bool:
    if subscription.current_period_end is None:
        return False
    return subscription.usage_cycle_start < cycle_start_for(subscription, now)


def bundle_seconds_used(subscription: Subscription, now: datetime) -> int:
    return 0 if is_stale(subscription, now) else subscription.cycle_bundle_seconds_used


def bundle_credit_seconds(subscription: Subscription, now: datetime) -> int:
    return 0 if is_stale(subscription, now) else (subscription.cycle_bundle_credit_seconds or 0)


def boundary_inside_this_cycle(subscription: Subscription, now: datetime) -> bool:
    boundary = subscription.current_period_start
    return (
        subscription.previous_plan_id is not None
        and subscription.usage_cycle_start <= boundary <= now
        and cycle_start_for(subscription, boundary) == cycle_start_for(subscription, now)
    )


def elapsed_share_of_delta(
    subscription: Subscription,
    old_plan: BillingPlan,
    new_plan: BillingPlan,
    at: datetime,
) -> int:
    cycle_start = cycle_start_for(subscription, at)
    cycle = (cycle_end_for(subscription, at) - cycle_start).total_seconds()
    if cycle <= 0:
        return 0
    elapsed = min(max((at - cycle_start).total_seconds(), 0.0), cycle)
    return int((new_plan.included_minutes - old_plan.included_minutes) * 60 * elapsed / cycle)


def prepaid_share_of_cycle(subscription: Subscription, plan: BillingPlan, now: datetime) -> int:
    if not boundary_inside_this_cycle(subscription, now):
        return 0
    return elapsed_share_of_delta(subscription, subscription.previous_plan, plan, subscription.current_period_start)


def cycle_allowance_seconds(subscription: Subscription, plan: BillingPlan, now: datetime) -> int:
    return (
        plan.included_minutes * 60
        - prepaid_share_of_cycle(subscription, plan, now)
        + bundle_credit_seconds(subscription, now)
    )


def settled_bundle_seconds(subscription: Subscription, now: datetime) -> int:
    used = bundle_seconds_used(subscription, now) - bundle_credit_seconds(subscription, now)
    if not boundary_inside_this_cycle(subscription, now):
        return used
    return used + prepaid_share_of_cycle(subscription, subscription.plan, now)


def elapsed_share_of_bundle_delta(
    subscription: Subscription,
    old_plan: BillingPlan,
    new_plan: BillingPlan,
    now: datetime,
) -> int:
    used = settled_bundle_seconds(subscription, now)
    return used + elapsed_share_of_delta(subscription, old_plan, new_plan, now)


def debit_minor(subscription: Subscription, now: datetime) -> int:
    return 0 if is_stale(subscription, now) else subscription.cycle_debit_minor


def start_usage_cycle(subscription: Subscription, at: datetime, anchor_day: int) -> None:
    subscription.usage_anchor_day = anchor_day
    subscription.usage_cycle_start = at
    subscription.cycle_bundle_seconds_used = 0
    subscription.cycle_bundle_credit_seconds = 0
    subscription.cycle_debit_minor = 0


def roll_usage_cycle(subscription: Subscription, now: datetime) -> bool:
    anchor_day = usage_anchor(subscription)
    subscription.usage_anchor_day = anchor_day
    if not is_stale(subscription, now):
        return False
    start_usage_cycle(subscription, cycle_start_for(subscription, now), anchor_day)
    logger.info(f"Subscription {subscription.id} usage cycle rolled to {subscription.usage_cycle_start.isoformat()}")
    return True


def consume_bundle_seconds(subscription: Subscription, cycle: SubscriptionUsageCycle, seconds: int) -> None:
    cycle.bundle_seconds_used += seconds
    if cycle.starts_at == subscription.usage_cycle_start:
        subscription.cycle_bundle_seconds_used += seconds


def rebase_cycle_bundle(subscription: Subscription, cycle: SubscriptionUsageCycle, used_seconds: int) -> None:
    stored = max(0, used_seconds)
    cycle.bundle_adjustment_seconds += stored - subscription.cycle_bundle_seconds_used
    subscription.cycle_bundle_seconds_used = stored
    subscription.cycle_bundle_credit_seconds = max(0, -used_seconds)
