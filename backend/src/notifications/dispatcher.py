import logging
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.notification import NotificationChannelKindEnum, NotificationChannelStatusEnum
from src.models.user_notification_channel import UserNotificationChannel
from src.notifications.base import NotificationError, NotificationPayload
from src.notifications.registry import CHANNELS

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResolvedChannel:
    user_id: UUID
    kind: NotificationChannelKindEnum
    destination: str


async def resolve_active_channels(
    db: AsyncSession,
    user_ids: Iterable[UUID],
    only_kinds: Iterable[NotificationChannelKindEnum] | None = None,
) -> list[ResolvedChannel]:
    ids = list(user_ids)
    if not ids:
        return []
    stmt = select(UserNotificationChannel).where(
        UserNotificationChannel.user_id.in_(ids),
        UserNotificationChannel.status == NotificationChannelStatusEnum.ACTIVE,
    )
    if only_kinds is not None:
        stmt = stmt.where(UserNotificationChannel.kind.in_(list(only_kinds)))
    rows = (await db.execute(stmt)).scalars().all()
    return [ResolvedChannel(user_id=r.user_id, kind=r.kind, destination=r.destination) for r in rows]


async def deliver_to_channels(
    channels: Iterable[ResolvedChannel],
    payload: NotificationPayload,
) -> dict[UUID, dict[NotificationChannelKindEnum, bool]]:
    results: dict[UUID, dict[NotificationChannelKindEnum, bool]] = {}
    for ch in channels:
        spec = CHANNELS.get(ch.kind)
        if spec is None:
            logger.warning(f"notification_dispatch_unknown_channel: kind={ch.kind.value}")
            results.setdefault(ch.user_id, {})[ch.kind] = False
            continue
        try:
            ok = await spec.sender(ch.destination, payload)
        except NotificationError as e:
            logger.warning(f"notification_dispatch_failed: kind={ch.kind.value} user={ch.user_id} err={e}")
            ok = False
        except Exception as e:
            logger.exception(f"notification_dispatch_unexpected_error: kind={ch.kind.value} user={ch.user_id} err={e}")
            ok = False
        results.setdefault(ch.user_id, {})[ch.kind] = ok
    return results


async def dispatch_to_user(
    db: AsyncSession,
    user_id: UUID,
    payload: NotificationPayload,
    only_kinds: Iterable[NotificationChannelKindEnum] | None = None,
) -> dict[NotificationChannelKindEnum, bool]:
    channels = await resolve_active_channels(db, [user_id], only_kinds)
    return (await deliver_to_channels(channels, payload)).get(user_id, {})
