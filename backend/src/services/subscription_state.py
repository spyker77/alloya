import logging
from datetime import datetime, timedelta

from src.enums.billing import EntitlementHoldReasonEnum, SubscriptionStatusEnum
from src.models.billing import Subscription
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

ACTIVE = SubscriptionStatusEnum.ACTIVE
TRIALING = SubscriptionStatusEnum.TRIALING
PAST_DUE = SubscriptionStatusEnum.PAST_DUE
CANCELLED = SubscriptionStatusEnum.CANCELLED

ALLOWED_TRANSITIONS = {
    TRIALING: {ACTIVE, CANCELLED},
    ACTIVE: {PAST_DUE, CANCELLED},
    PAST_DUE: {ACTIVE, CANCELLED},
    CANCELLED: {ACTIVE},
}

RECOVERY_ROUTES = {
    PAST_DUE: ("POST", "/api/billing/subscribe"),
    CANCELLED: ("POST", "/api/billing/subscribe"),
}


class IllegalTransition(Exception):
    pass


def recovery_route_for(status: SubscriptionStatusEnum) -> tuple[str, str] | None:
    return RECOVERY_ROUTES.get(status)


def transition(subscription: Subscription, to_status: SubscriptionStatusEnum, reason: str) -> bool:
    current = subscription.status
    if current == to_status:
        return False
    if to_status not in ALLOWED_TRANSITIONS[current]:
        raise IllegalTransition(f"{current.value} → {to_status.value} ({reason})")

    subscription.status = to_status
    subscription.status_changed_at = utcnow()
    subscription.status_reason = reason[:255]
    logger.info(f"Subscription {subscription.id} {current.value} → {to_status.value} ({reason})")
    return True


RETRY_DELAYS_DAYS = [1, 3, 5, 7]
UNRESOLVED_CHARGE_HOLD = timedelta(days=7)


def hold_until(subscription: Subscription, when: datetime | None) -> None:
    subscription.next_retry_at = when


def hold_entitlement(subscription: Subscription, until: datetime, reason: EntitlementHoldReasonEnum) -> None:
    subscription.entitlement_hold_until = until
    subscription.entitlement_hold_reason = reason


def clear_entitlement_hold(subscription: Subscription) -> None:
    subscription.entitlement_hold_until = None
    subscription.entitlement_hold_reason = None


def schedule_dunning_retry(subscription: Subscription) -> bool:
    subscription.dunning_attempts += 1
    if subscription.dunning_attempts > len(RETRY_DELAYS_DAYS):
        return False
    hold_until(subscription, utcnow() + timedelta(days=RETRY_DELAYS_DAYS[subscription.dunning_attempts - 1]))
    return True


def note_unpaid_invoice(subscription: Subscription, grace: timedelta) -> None:
    subscription.dunning_attempts += 1
    subscription.retry_count = 0
    hold_until(subscription, utcnow() + grace)


def schedule_wire_invoice_retry(subscription: Subscription) -> bool:
    # Legacy invoices may not have incremented dunning_attempts.
    attempt = max(1, subscription.dunning_attempts)
    if attempt >= len(RETRY_DELAYS_DAYS):
        return False
    hold_until(subscription, utcnow() + timedelta(days=RETRY_DELAYS_DAYS[attempt - 1]))
    return True


def schedule_provider_retry(subscription: Subscription) -> bool:
    subscription.retry_count += 1
    if subscription.retry_count > len(RETRY_DELAYS_DAYS):
        return False
    hold_until(subscription, utcnow() + timedelta(days=RETRY_DELAYS_DAYS[subscription.retry_count - 1]))
    return True


def dunning_exhausted(subscription: Subscription) -> bool:
    return subscription.dunning_attempts >= len(RETRY_DELAYS_DAYS)
