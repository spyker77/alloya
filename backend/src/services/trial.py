import logging

from src.enums.billing import SubscriptionStatusEnum
from src.models.billing import Subscription
from src.services.usage_cycle import bundle_seconds_used
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


def get_trial_summary(sub: Subscription | None) -> dict | None:
    if sub is None or sub.status != SubscriptionStatusEnum.TRIALING:
        return None

    plan = sub.plan
    if plan is None:
        logger.warning(f"get_trial_summary: trialing sub {sub.id} has no plan row")
        return {
            "plan_name": "Trial",
            "included_minutes": 0,
            "used_minutes": 0,
            "remaining_minutes": 0,
            "at_cap": True,
        }

    if not sub.trial_granted:
        return {
            "plan_name": plan.name,
            "included_minutes": 0,
            "used_minutes": 0,
            "remaining_minutes": 0,
            "at_cap": True,
        }

    used_seconds = bundle_seconds_used(sub, utcnow())
    included_seconds = plan.included_minutes * 60
    used_minutes = (used_seconds + 59) // 60
    remaining_minutes = max(0, plan.included_minutes - used_minutes)
    at_cap = used_seconds >= included_seconds

    return {
        "plan_name": plan.name,
        "included_minutes": plan.included_minutes,
        "used_minutes": used_minutes,
        "remaining_minutes": remaining_minutes,
        "at_cap": at_cap,
    }
