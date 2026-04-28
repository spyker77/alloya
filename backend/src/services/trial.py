import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.enums.billing import SubscriptionStatusEnum
from src.infrastructure.db import db_context
from src.models.billing import Subscription
from src.services.billing import get_period_usage_seconds

logger = logging.getLogger(__name__)


async def get_trial_summary(workspace_id: UUID) -> dict | None:
    # used_minutes rounds up so the UI and admit check never disagree at the boundary.
    async with db_context() as db:
        result = await db.execute(
            select(Subscription)
            .options(selectinload(Subscription.plan))
            .where(
                Subscription.workspace_id == workspace_id,
                Subscription.status == SubscriptionStatusEnum.TRIALING,
            )
        )
        sub = result.scalar_one_or_none()
        if not sub:
            return None

    plan = sub.plan
    if plan is None:
        logger.warning("get_trial_summary: trialing sub %s has no plan row", sub.id)
        return {
            "plan_name": "Trial",
            "included_minutes": 0,
            "used_minutes": 0,
            "remaining_minutes": 0,
            "at_cap": True,
        }

    used_seconds = await get_period_usage_seconds(sub)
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
