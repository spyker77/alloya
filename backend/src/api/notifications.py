import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Header, HTTPException, status

from src.config import CONFIG
from src.dependencies import IdentityUser, NotificationSvc
from src.enums.notification import NotificationChannelKindEnum
from src.notifications.push.channel import push_configured
from src.notifications.registry import CHANNELS
from src.schemas.notification import (
    EnrollmentStartResponse,
    NotificationBindingListResponse,
    NotificationChannelCatalogEntry,
    NotificationChannelCatalogResponse,
    PushPublicKeyResponse,
    PushSubscriptionListResponse,
    PushSubscriptionRemoveRequest,
    PushSubscriptionRequest,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("/channels")
async def list_channel_catalog() -> NotificationChannelCatalogResponse:
    """Возвращает каталог каналов уведомлений (почта, Telegram, MAX) и параметры подключения."""
    return NotificationChannelCatalogResponse(
        items=[
            NotificationChannelCatalogEntry(
                kind=spec.kind,
                name_i18n_key=spec.name_i18n_key,
                description_i18n_key=spec.description_i18n_key,
                enrollment=spec.enrollment,
            )
            for spec in CHANNELS.values()
        ]
    )


@router.get("/channels/bindings")
async def list_my_bindings(
    user: IdentityUser,
    notification_service: NotificationSvc,
) -> NotificationBindingListResponse:
    """Возвращает активные привязки каналов уведомлений для текущего пользователя (куда уходят уведомления)."""
    bindings = await notification_service.list_for_user(user.id)
    return NotificationBindingListResponse(items=bindings)


@router.delete("/channels/{kind}", status_code=status.HTTP_204_NO_CONTENT)
async def disable_channel(
    kind: NotificationChannelKindEnum,
    user: IdentityUser,
    notification_service: NotificationSvc,
) -> None:
    """Отключает канал уведомлений. Почту отключить нельзя: она привязана к аккаунту автоматически."""
    deleted = await notification_service.disable_channel(user.id, kind)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Канал уведомлений не найден",
        )


@router.post("/channels/{kind}/enroll", status_code=status.HTTP_201_CREATED)
async def start_enrollment(
    kind: NotificationChannelKindEnum,
    user: IdentityUser,
    notification_service: NotificationSvc,
) -> EnrollmentStartResponse:
    """
    Запускает подключение канала: возвращает deep-link для перехода в бота.
    Привязка завершается на стороне бота по действию пользователя; до этого
    момента канал находится в процессе подключения.
    """
    result = await notification_service.start_enrollment(user.id, kind)
    return EnrollmentStartResponse(
        deep_link=result.deep_link,
        bot_username=result.bot_username,
        expires_in_seconds=result.expires_in_seconds,
    )


@router.get("/push/public-key")
async def push_public_key() -> PushPublicKeyResponse:
    """Публичный VAPID-ключ для подписки браузера на push-уведомления."""
    if not push_configured():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Уведомления на устройство не настроены")
    return PushPublicKeyResponse(public_key=CONFIG.VAPID_PUBLIC_KEY)


@router.get("/push/subscriptions")
async def list_push_subscriptions(
    user: IdentityUser,
    notification_service: NotificationSvc,
) -> PushSubscriptionListResponse:
    """Устройства текущего пользователя, подписанные на push-уведомления."""
    return PushSubscriptionListResponse(items=await notification_service.list_push_subscriptions(user.id))


@router.put("/push/subscriptions", status_code=status.HTTP_204_NO_CONTENT)
async def save_push_subscription(
    payload: PushSubscriptionRequest,
    user: IdentityUser,
    notification_service: NotificationSvc,
    user_agent: str | None = Header(default=None, alias="User-Agent"),
) -> None:
    """Сохраняет подписку этого устройства на push-уведомления и включает канал."""
    if not push_configured():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Уведомления на устройство не настроены")
    expires_at = datetime.fromtimestamp(payload.expiration_time / 1000, tz=UTC) if payload.expiration_time else None
    await notification_service.save_push_subscription(
        user.id,
        payload.endpoint,
        payload.keys.p256dh,
        payload.keys.auth,
        (user_agent or "")[:255] or None,
        expires_at,
    )


@router.delete("/push/subscriptions", status_code=status.HTTP_204_NO_CONTENT)
async def remove_push_subscription(
    payload: PushSubscriptionRemoveRequest,
    user: IdentityUser,
    notification_service: NotificationSvc,
) -> None:
    """Отписывает одно устройство; когда устройств не остаётся, канал выключается."""
    if not await notification_service.remove_push_subscription(user.id, payload.endpoint):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Подписка не найдена")
