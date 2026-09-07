import logging
from datetime import datetime

from src.enums.billing import BillingIntervalEnum
from src.models.billing import RENEWAL_DUE_LEAD, Subscription
from src.services.subscription_state import clear_entitlement_hold, hold_until, restore_access
from src.services.usage_cycle import roll_usage_cycle, start_usage_cycle
from src.utils.billing_dates import next_billing_date
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


def retime_period(
    subscription: Subscription,
    starts_at: datetime,
    interval: BillingIntervalEnum,
) -> tuple[datetime, datetime]:
    period_end = next_billing_date(subscription.billing_anchor_day, starts_at, interval)
    now = utcnow()
    while period_end <= now:
        period_end = next_billing_date(subscription.billing_anchor_day, period_end, interval)

    subscription.current_period_start = starts_at
    subscription.current_period_end = period_end
    subscription.billing_interval = interval
    subscription.retry_count = 0
    subscription.dunning_attempts = 0
    hold_until(subscription, None)
    clear_entitlement_hold(subscription)
    restore_access(subscription)
    logger.info(f"Subscription {subscription.id} period {starts_at.isoformat()} -> {period_end.isoformat()}")
    return starts_at, period_end


def grant_period(
    subscription: Subscription,
    starts_at: datetime,
    interval: BillingIntervalEnum,
) -> tuple[datetime, datetime]:
    bounds = retime_period(subscription, starts_at, interval)
    start_usage_cycle(subscription, starts_at)
    return bounds


def renew_period(subscription: Subscription, interval: BillingIntervalEnum) -> tuple[datetime, datetime]:
    starts_at = subscription.current_period_end or subscription.current_period_start
    bounds = retime_period(subscription, starts_at, interval)
    roll_usage_cycle(subscription, utcnow())
    return bounds


def renewal_window_opens_at(subscription: Subscription) -> datetime:
    if subscription.current_period_end is None:
        return subscription.current_period_start
    return subscription.current_period_end - RENEWAL_DUE_LEAD
