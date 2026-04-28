import logging

from fastapi import APIRouter, HTTPException, status

from src.dependencies import CurrentUser, NotificationSvc
from src.enums.notification import NotificationChannelKindEnum
from src.notifications.registry import CHANNELS
from src.schemas.notification import (
    EnrollmentStartResponse,
    NotificationBindingListResponse,
    NotificationChannelCatalogEntry,
    NotificationChannelCatalogResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("/channels")
async def list_channel_catalog() -> NotificationChannelCatalogResponse:
    """Возвращает каталог поддерживаемых каналов уведомлений (email, Telegram, MAX) с ключами локализации и флагом необходимости подключения."""
    return NotificationChannelCatalogResponse(
        items=[
            NotificationChannelCatalogEntry(
                kind=spec.kind,
                name_i18n_key=spec.name_i18n_key,
                description_i18n_key=spec.description_i18n_key,
                requires_enrollment=spec.requires_enrollment,
            )
            for spec in CHANNELS.values()
        ]
    )


@router.get("/channels/bindings")
async def list_my_bindings(
    user: CurrentUser,
    notification_service: NotificationSvc,
) -> NotificationBindingListResponse:
    """Возвращает активные привязки каналов уведомлений для текущего пользователя (куда уходят уведомления)."""
    bindings = await notification_service.list_for_user(user.id)
    return NotificationBindingListResponse(items=bindings)


@router.post(
    "/channels/{kind}/enroll",
    status_code=status.HTTP_201_CREATED,
)
async def start_enrollment(
    kind: NotificationChannelKindEnum,
    user: CurrentUser,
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


@router.delete(
    "/channels/{kind}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def disable_channel(
    kind: NotificationChannelKindEnum,
    user: CurrentUser,
    notification_service: NotificationSvc,
) -> None:
    """Отключает канал уведомлений текущего пользователя. Email отключить нельзя — он привязан к аккаунту автоматически."""
    deleted = await notification_service.disable_channel(user.id, kind)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Канал уведомлений не найден",
        )
