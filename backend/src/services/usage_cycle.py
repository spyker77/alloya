import logging
from datetime import datetime

from src.models.billing import Subscription
from src.utils.billing_dates import add_months

logger = logging.getLogger(__name__)


def service_until_for(subscription: Subscription) -> datetime | None:
    service_until = subscription.current_period_end
    for promised_until in (subscription.next_retry_at, subscription.entitlement_hold_until):
        if promised_until is not None and (service_until is None or promised_until > service_until):
            service_until = promised_until
    return service_until


def cycle_start_for(subscription: Subscription, now: datetime) -> datetime:
    anchor = subscription.usage_cycle_start
    service_until = service_until_for(subscription)
    months = (now.year - anchor.year) * 12 + now.month - anchor.month
    while months > 0:
        candidate = add_months(subscription.billing_anchor_day, anchor, months)
        if candidate <= now and (service_until is None or candidate < service_until):
            return candidate
        months -= 1
    return anchor


def cycle_end_for(subscription: Subscription, now: datetime) -> datetime:
    start = cycle_start_for(subscription, now)
    return add_months(subscription.billing_anchor_day, start, 1)


def is_stale(subscription: Subscription, now: datetime) -> bool:
    if subscription.current_period_end is None:
        return False
    return subscription.usage_cycle_start < cycle_start_for(subscription, now)


def bundle_seconds_used(subscription: Subscription, now: datetime) -> int:
    return 0 if is_stale(subscription, now) else subscription.cycle_bundle_seconds_used


def debit_minor(subscription: Subscription, now: datetime) -> int:
    return 0 if is_stale(subscription, now) else subscription.cycle_debit_minor


def restart_bundle_cycle(subscription: Subscription, at: datetime) -> None:
    subscription.usage_cycle_start = at
    subscription.cycle_bundle_seconds_used = 0


def start_usage_cycle(subscription: Subscription, at: datetime) -> None:
    restart_bundle_cycle(subscription, at)
    subscription.cycle_debit_minor = 0


def roll_usage_cycle(subscription: Subscription, now: datetime) -> bool:
    if not is_stale(subscription, now):
        return False
    start_usage_cycle(subscription, cycle_start_for(subscription, now))
    logger.info(f"Subscription {subscription.id} usage cycle rolled to {subscription.usage_cycle_start.isoformat()}")
    return True
