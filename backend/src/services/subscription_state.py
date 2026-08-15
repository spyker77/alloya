import logging

from src.enums.billing import SubscriptionStatusEnum
from src.models.billing import Subscription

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
    logger.info(f"Subscription {subscription.id} {current.value} → {to_status.value} ({reason})")
    return True
