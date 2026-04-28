import logging
from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.notification import (
    NotificationChannelKindEnum,
    NotificationChannelStatusEnum,
)
from src.models.user_notification_channel import UserNotificationChannel
from src.notifications.base import NotificationError, NotificationPayload
from src.notifications.registry import CHANNELS

logger = logging.getLogger(__name__)


async def dispatch_to_user(
    db: AsyncSession,
    user_id: UUID,
    payload: NotificationPayload,
    only_kinds: Iterable[NotificationChannelKindEnum] | None = None,
) -> dict[NotificationChannelKindEnum, bool]:
    # Each channel runs independently; a Telegram outage mustn't block the email delivery.
    # Exceptions are logged, not propagated.
    stmt = select(UserNotificationChannel).where(
        UserNotificationChannel.user_id == user_id,
        UserNotificationChannel.status == NotificationChannelStatusEnum.ACTIVE,
    )
    if only_kinds is not None:
        stmt = stmt.where(UserNotificationChannel.kind.in_(list(only_kinds)))

    rows = (await db.execute(stmt)).scalars().all()
    if not rows:
        return {}

    results: dict[NotificationChannelKindEnum, bool] = {}
    for row in rows:
        spec = CHANNELS.get(row.kind)
        if spec is None:
            logger.warning("notification_dispatch_unknown_channel: kind=%s", row.kind.value)
            results[row.kind] = False
            continue
        try:
            ok = await spec.sender(row.destination, payload)
        except NotificationError as exc:
            logger.warning(
                "notification_dispatch_failed: kind=%s user=%s err=%s",
                row.kind.value,
                user_id,
                exc,
            )
            results[row.kind] = False
            continue
        except Exception as exc:
            logger.exception(
                "notification_dispatch_unexpected_error: kind=%s user=%s err=%s",
                row.kind.value,
                user_id,
                exc,
            )
            results[row.kind] = False
            continue
        results[row.kind] = ok
    return results
