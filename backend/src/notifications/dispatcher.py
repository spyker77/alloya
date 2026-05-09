import logging
from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.notification import NotificationChannelKindEnum, NotificationChannelStatusEnum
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
            logger.warning(f"notification_dispatch_unknown_channel: kind={row.kind.value}")
            results[row.kind] = False
            continue
        try:
            ok = await spec.sender(row.destination, payload)
        except NotificationError as e:
            logger.warning(
                f"notification_dispatch_failed: kind={row.kind.value} user={user_id} err={e}",
            )
            results[row.kind] = False
            continue
        except Exception as e:
            logger.exception(
                f"notification_dispatch_unexpected_error: kind={row.kind.value} user={user_id} err={e}",
            )
            results[row.kind] = False
            continue
        results[row.kind] = ok
    return results
