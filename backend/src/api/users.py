import logging

from fastapi import APIRouter, HTTPException, status

from src.dependencies import CurrentUser, UserSvc
from src.schemas.user import UserResponse, UserUpdate

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me")
async def get_my_profile(current_user: CurrentUser) -> UserResponse:
    """Возвращает профиль текущего пользователя (email, имя, роль в рабочем пространстве, тестовый номер для звонков)."""
    return current_user


@router.patch("/me")
async def update_my_profile(
    data: UserUpdate,
    current_user: CurrentUser,
    user_service: UserSvc,
) -> UserResponse:
    """
    Обновляет профиль текущего пользователя. Деактивация собственного аккаунта
    невозможна — для удаления аккаунта используйте отдельный эндпоинт.
    """
    if data.is_active is not None and not data.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Нельзя деактивировать собственную учётную запись"
        )

    if (
        data.email
        and data.email != current_user.email
        and await user_service.check_email_exists(data.email, exclude_user_id=current_user.id)
    ):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email уже используется")

    return await user_service.update_user(current_user.id, data)


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_my_account(
    current_user: CurrentUser,
    user_service: UserSvc,
):
    """
    Удаляет аккаунт пользователя (152-ФЗ ст. 21). Если пользователь —
    единственный владелец рабочего пространства с другими участниками, сначала
    нужно передать владение другому участнику.
    """
    logger.info(f"User {current_user.id} deleting their account")
    result = await user_service.delete_user(current_user.id)

    if not result.success:
        if result.error == "last_owner_with_members":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Нельзя удалить аккаунт: вы единственный владелец рабочего пространства с другими участниками. "
                "Transfer ownership first via POST /workspace/transfer.",
            )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Удаление аккаунта не удалось")
