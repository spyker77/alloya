import logging
import secrets
from datetime import datetime, timedelta
from uuid import UUID

from fastapi import Depends, HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.notification import (
    NotificationChannelKindEnum,
    NotificationChannelStatusEnum,
    NotificationEnrollmentEnum,
)
from src.infrastructure.db import get_db
from src.models.push_subscription import PushSubscription
from src.models.user_notification_channel import UserNotificationChannel
from src.notifications.base import VerificationStartResult
from src.notifications.registry import CHANNELS
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

ENROLLMENT_TOKEN_TTL = timedelta(minutes=15)
ENROLLMENT_TOKEN_BYTES = 24
MAX_PUSH_DEVICES_PER_USER = 10

DEEP_LINK_TEMPLATES: dict[NotificationChannelKindEnum, str] = {
    NotificationChannelKindEnum.TELEGRAM: "https://t.me/{username}?start={token}",
    NotificationChannelKindEnum.MAX: "https://max.ru/{username}?start={token}",
}


def _bot_username_for(kind: NotificationChannelKindEnum) -> str:
    if kind is NotificationChannelKindEnum.TELEGRAM:
        return CONFIG.TELEGRAM_BOT_USERNAME.lstrip("@")
    if kind is NotificationChannelKindEnum.MAX:
        return CONFIG.MAX_BOT_USERNAME.lstrip("@")
    raise ValueError(f"No bot username configured for {kind.value}")


class NotificationService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def list_for_user(self, user_id: UUID) -> list[UserNotificationChannel]:
        result = await self.db.execute(
            select(UserNotificationChannel)
            .where(UserNotificationChannel.user_id == user_id)
            .order_by(UserNotificationChannel.kind)
        )
        return list(result.scalars().all())

    async def start_enrollment(self, user_id: UUID, kind: NotificationChannelKindEnum) -> VerificationStartResult:
        spec = CHANNELS.get(kind)
        if spec is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="notification_channel_unsupported",
            )
        if spec.enrollment is not NotificationEnrollmentEnum.BOT_DEEP_LINK:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="notification_channel_no_enrollment_required",
            )

        bot_username = _bot_username_for(kind)
        if not bot_username:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="notification_bot_not_configured",
            )

        existing = await self._get_binding(user_id, kind)
        token = secrets.token_urlsafe(ENROLLMENT_TOKEN_BYTES)
        expires_at = utcnow() + ENROLLMENT_TOKEN_TTL

        if existing is None:
            existing = UserNotificationChannel(
                user_id=user_id,
                kind=kind,
                status=NotificationChannelStatusEnum.PENDING,
                destination="",
                enrollment_token=token,
                enrollment_token_expires_at=expires_at,
            )
            self.db.add(existing)
        else:
            existing.status = NotificationChannelStatusEnum.PENDING
            existing.enrollment_token = token
            existing.enrollment_token_expires_at = expires_at
            existing.last_error = None

        await self.db.commit()

        deep_link = DEEP_LINK_TEMPLATES[kind].format(username=bot_username, token=token)
        return VerificationStartResult(
            deep_link=deep_link,
            bot_username=bot_username,
            expires_in_seconds=int(ENROLLMENT_TOKEN_TTL.total_seconds()),
        )

    async def complete_enrollment(
        self,
        kind: NotificationChannelKindEnum,
        token: str,
        destination: str,
    ) -> UserNotificationChannel | None:
        if not token or not destination:
            return None

        result = await self.db.execute(
            select(UserNotificationChannel).where(
                UserNotificationChannel.kind == kind,
                UserNotificationChannel.enrollment_token == token,
            )
        )
        binding = result.scalar_one_or_none()
        if binding is None:
            return None

        if binding.enrollment_token_expires_at is None or binding.enrollment_token_expires_at < utcnow():
            return None

        binding.destination = destination
        binding.status = NotificationChannelStatusEnum.ACTIVE
        binding.verified_at = utcnow()
        binding.enrollment_token = None
        binding.enrollment_token_expires_at = None
        binding.last_error = None
        await self.db.commit()

        logger.info(
            f"notification_enrollment_complete: user={binding.user_id} kind={kind.value}",
        )
        return binding

    async def disable_channel(self, user_id: UUID, kind: NotificationChannelKindEnum) -> bool:
        if kind is NotificationChannelKindEnum.EMAIL:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="notification_channel_cannot_be_disabled",
            )
        if kind is NotificationChannelKindEnum.PUSH:
            await self.db.execute(delete(PushSubscription).where(PushSubscription.user_id == user_id))
        result = await self.db.execute(
            delete(UserNotificationChannel).where(
                UserNotificationChannel.user_id == user_id,
                UserNotificationChannel.kind == kind,
            )
        )
        await self.db.commit()
        return (result.rowcount or 0) > 0

    async def list_push_subscriptions(self, user_id: UUID) -> list[PushSubscription]:
        result = await self.db.execute(
            select(PushSubscription).where(PushSubscription.user_id == user_id).order_by(PushSubscription.created_at)
        )
        return list(result.scalars().all())

    async def save_push_subscription(
        self,
        user_id: UUID,
        endpoint: str,
        p256dh: str,
        auth: str,
        user_agent: str | None,
        expires_at: datetime | None,
    ) -> PushSubscription:
        subscription = (
            await self.db.execute(select(PushSubscription).where(PushSubscription.endpoint == endpoint))
        ).scalar_one_or_none()
        if subscription is None:
            subscription = PushSubscription(user_id=user_id, endpoint=endpoint, p256dh=p256dh, auth=auth)
            self.db.add(subscription)
        subscription.user_id = user_id
        subscription.p256dh = p256dh
        subscription.auth = auth
        subscription.user_agent = user_agent
        subscription.expires_at = expires_at
        binding = await self._get_binding(user_id, NotificationChannelKindEnum.PUSH)
        if binding is None:
            binding = UserNotificationChannel(user_id=user_id, kind=NotificationChannelKindEnum.PUSH)
            self.db.add(binding)
        binding.status = NotificationChannelStatusEnum.ACTIVE
        binding.destination = str(user_id)
        binding.verified_at = utcnow()
        binding.last_error = None
        await self.db.flush()
        await self._drop_oldest_devices_over_cap(user_id)
        await self.db.commit()
        return subscription

    async def _drop_oldest_devices_over_cap(self, user_id: UUID) -> None:
        rows = (
            (
                await self.db.execute(
                    select(PushSubscription.id)
                    .where(PushSubscription.user_id == user_id)
                    .order_by(PushSubscription.created_at.desc())
                    .offset(MAX_PUSH_DEVICES_PER_USER)
                )
            )
            .scalars()
            .all()
        )
        if rows:
            logger.info(f"Dropping {len(rows)} push device(s) over the cap for user {user_id}")
            await self.db.execute(delete(PushSubscription).where(PushSubscription.id.in_(rows)))

    async def remove_push_subscription(self, user_id: UUID, endpoint: str) -> bool:
        result = await self.db.execute(
            delete(PushSubscription).where(
                PushSubscription.user_id == user_id,
                PushSubscription.endpoint == endpoint,
            )
        )
        removed = (result.rowcount or 0) > 0
        if removed and not await self.list_push_subscriptions(user_id):
            await self.db.execute(
                delete(UserNotificationChannel).where(
                    UserNotificationChannel.user_id == user_id,
                    UserNotificationChannel.kind == NotificationChannelKindEnum.PUSH,
                )
            )
        await self.db.commit()
        return removed

    async def _get_binding(self, user_id: UUID, kind: NotificationChannelKindEnum) -> UserNotificationChannel | None:
        result = await self.db.execute(
            select(UserNotificationChannel).where(
                UserNotificationChannel.user_id == user_id,
                UserNotificationChannel.kind == kind,
            )
        )
        return result.scalar_one_or_none()


async def get_notification_service(db: AsyncSession = Depends(get_db)) -> NotificationService:
    return NotificationService(db)
