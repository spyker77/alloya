import logging

from fastapi import APIRouter, HTTPException, status

from src.api.auth import RESEND_VERIFICATION_BURST, RESEND_VERIFICATION_RATE
from src.dependencies import ConsentSvc, IdentityUser, UserSvc
from src.enums.consent import ConsentSourceEnum, ConsentTypeEnum
from src.infrastructure.rate_limiter import RateLimiter
from src.schemas.consent import ConsentStateResponse, ConsentUpdate
from src.schemas.user import (
    AccountExportResponse,
    AccountProfile,
    MembershipResponse,
    NotificationChannelExport,
    UserResponse,
    UserUpdate,
)
from src.security.disposable_email import is_disposable_email
from src.services.compliance import (
    ActiveCallsPreventDeletion,
    RentalInFlightPreventsDeletion,
    build_account_processing_info,
)
from src.services.workspace import LastOwnerError
from src.taskiq.tasks.email import send_verification_email_task
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me")
async def get_my_profile(current_user: IdentityUser) -> UserResponse:
    """Возвращает профиль текущего пользователя (почта, имя, роль в рабочем пространстве)."""
    return current_user


@router.get("/me/export")
async def export_my_data(current_user: IdentityUser, user_service: UserSvc) -> AccountExportResponse:
    """Самостоятельный экспорт персональных данных учётной записи (152-ФЗ ст. 14)."""
    user = await user_service.get_user_by_id_with_memberships(current_user.id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден")
    channels = await user_service.list_notification_channels(current_user.id)
    return AccountExportResponse(
        exported_at=utcnow(),
        profile=AccountProfile.model_validate(user),
        memberships=[MembershipResponse.model_validate(m) for m in user.memberships],
        notification_channels=[NotificationChannelExport.model_validate(c) for c in channels],
        processing_info=build_account_processing_info(),
    )


@router.get("/me/consents")
async def get_my_consents(current_user: IdentityUser, consent_service: ConsentSvc) -> ConsentStateResponse:
    """Текущее состояние согласий пользователя (152-ФЗ ст. 14)."""
    state = await consent_service.list_current_for_user(current_user.id)
    return ConsentStateResponse(marketing_email=state.get(ConsentTypeEnum.MARKETING_EMAIL, False))


@router.patch("/me/consents")
async def update_my_consents(
    data: ConsentUpdate,
    current_user: IdentityUser,
    consent_service: ConsentSvc,
) -> ConsentStateResponse:
    """Изменить согласие на маркетинговую рассылку (152-ФЗ ст. 9 — отзыв в любой момент)."""
    await consent_service.record(
        consent_type=ConsentTypeEnum.MARKETING_EMAIL,
        granted=data.marketing_email,
        source=ConsentSourceEnum.PREFERENCE_CENTER,
        user_id=current_user.id,
    )
    state = await consent_service.list_current_for_user(current_user.id)
    return ConsentStateResponse(marketing_email=state.get(ConsentTypeEnum.MARKETING_EMAIL, False))


@router.patch("/me")
async def update_my_profile(
    data: UserUpdate,
    current_user: IdentityUser,
    user_service: UserSvc,
) -> UserResponse:
    """
    Обновляет профиль текущего пользователя. Активацию/деактивацию аккаунта
    нельзя менять через профиль — для удаления аккаунта используйте отдельный эндпоинт.
    """
    email_changed = bool(data.email) and data.email != current_user.email
    if email_changed and is_disposable_email(data.email):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Обновить профиль не удалось")
    if email_changed and await user_service.check_email_exists(data.email, exclude_user_id=current_user.id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Почта уже используется")

    user = await user_service.update_user(current_user.id, data)

    if email_changed:
        allowed, _ = await RateLimiter.acquire(
            f"resend_verification:{user.email.lower()}",
            RESEND_VERIFICATION_RATE,
            RESEND_VERIFICATION_BURST,
        )
        if allowed:
            try:
                await send_verification_email_task.kiq(
                    to_email=user.email,
                    verify_token=user_service.create_verification_token(user),
                )
            except Exception:
                logger.warning(f"Could not enqueue verification email for user {user.id}", exc_info=True)

    return user


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_my_account(current_user: IdentityUser, user_service: UserSvc) -> None:
    """
    Удаляет аккаунт пользователя (152-ФЗ ст. 21). Если пользователь —
    единственный владелец рабочего пространства с другими участниками, сначала
    нужно передать владение другому участнику.
    """
    logger.info(f"User {current_user.id} deleting their account")
    try:
        result = await user_service.delete_user(current_user.id)
    except ActiveCallsPreventDeletion as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Дождитесь завершения активных звонков и повторите удаление аккаунта",
        ) from exc
    except RentalInFlightPreventsDeletion as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Дождитесь подключения номера и повторите удаление аккаунта",
        ) from exc
    except LastOwnerError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Нельзя удалить аккаунт, пока вы единственный владелец рабочего пространства с другими "
            "участниками. Сначала назначьте другого владельца",
        ) from exc

    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Пользователь не найден")
