import logging
from datetime import datetime

from src.models.billing import RENEWAL_DUE_LEAD, BillingPlan, Subscription
from src.services.subscription_state import clear_entitlement_hold, hold_until, restore_access
from src.services.usage_cycle import roll_usage_cycle, start_usage_cycle
from src.utils.billing_dates import next_billing_date
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


def period_is_prepaid(subscription: Subscription, at: datetime) -> bool:
    return at < subscription.current_period_start


def effective_plan(subscription: Subscription, at: datetime) -> BillingPlan:
    if subscription.previous_plan_id is not None and period_is_prepaid(subscription, at):
        return subscription.previous_plan
    return subscription.plan


def preserve_prepaid_terms(subscription: Subscription, plan: BillingPlan, starts_at: datetime) -> None:
    now = utcnow()
    current = effective_plan(subscription, now)
    subscription.previous_plan = current if starts_at > now and current.id != plan.id else None


def clear_prepaid_terms(subscription: Subscription) -> None:
    subscription.previous_plan = None
    subscription.previous_plan_id = None


def retime_period(subscription: Subscription, starts_at: datetime) -> tuple[datetime, datetime]:
    period_end = next_billing_date(subscription.billing_anchor_day, starts_at)
    now = utcnow()
    if starts_at <= now:
        clear_prepaid_terms(subscription)
    while period_end <= now:
        period_end = next_billing_date(subscription.billing_anchor_day, period_end)

    subscription.current_period_start = starts_at
    subscription.current_period_end = period_end
    subscription.retry_count = 0
    subscription.dunning_attempts = 0
    hold_until(subscription, None)
    clear_entitlement_hold(subscription)
    restore_access(subscription)
    logger.info(f"Subscription {subscription.id} period {starts_at.isoformat()} -> {period_end.isoformat()}")
    return starts_at, period_end


def grant_period(subscription: Subscription, starts_at: datetime) -> tuple[datetime, datetime]:
    bounds = retime_period(subscription, starts_at)
    start_usage_cycle(subscription, starts_at, starts_at.day)
    return bounds


def renew_period(subscription: Subscription) -> tuple[datetime, datetime]:
    starts_at = subscription.current_period_end or subscription.current_period_start
    bounds = retime_period(subscription, starts_at)
    roll_usage_cycle(subscription, utcnow())
    return bounds


def renewal_window_opens_at(subscription: Subscription) -> datetime:
    if subscription.current_period_end is None:
        return subscription.current_period_start
    return subscription.current_period_end - RENEWAL_DUE_LEAD
