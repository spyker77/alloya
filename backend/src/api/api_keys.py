import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from src.dependencies import ApiKeySvc, CurrentUser, WorkspaceAdmin
from src.enums.common import WorkspaceRoleEnum
from src.schemas.api_key import APIKeyCreate, APIKeyCreatedResponse, APIKeyListResponse, APIKeyResponse
from src.security.auth import reject_api_key

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api-keys", tags=["api-keys"], dependencies=[Depends(reject_api_key)])

API_KEY_GRANTABLE_ROLES = (WorkspaceRoleEnum.MEMBER, WorkspaceRoleEnum.ADMIN)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_api_key(
    data: APIKeyCreate,
    ws: WorkspaceAdmin,
    user: CurrentUser,
    api_key_service: ApiKeySvc,
) -> APIKeyCreatedResponse:
    """
    Создаёт новый API-ключ рабочего пространства. Полный секрет возвращается
    в ответе только один раз — сохраните его сразу. Ключ передаётся в заголовке
    `X-API-Key`. Права ключа задаются полем `role` и не зависят от того, кто его
    создал: ключ продолжает работать после ухода сотрудника и не наследует его права.
    """
    if data.role not in API_KEY_GRANTABLE_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ключу можно выдать только права «Звонки и данные» или «Полный доступ»",
        )
    api_key, plain_key = await api_key_service.create_api_key(
        workspace_id=ws.workspace_id,
        name=data.name,
        created_by_user_id=user.id,
        expires_in_days=data.expires_in_days,
        role=data.role,
    )

    return APIKeyCreatedResponse(
        id=api_key.id,
        key=plain_key,
        key_prefix=api_key.key_prefix,
        name=api_key.name,
        role=api_key.role,
        is_active=api_key.is_active,
        expires_at=api_key.expires_at,
        last_used_at=api_key.last_used_at,
        rotated_at=api_key.rotated_at,
        created_at=api_key.created_at,
    )


@router.get("")
async def list_api_keys(
    ws: WorkspaceAdmin,
    api_key_service: ApiKeySvc,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
) -> APIKeyListResponse:
    """Возвращает постраничный список API-ключей рабочего пространства. Секреты ключей не возвращаются — только префиксы."""
    items, total = await api_key_service.list_api_keys(ws.workspace_id, page, page_size)

    return APIKeyListResponse(items=items, total=total, page=page, page_size=page_size)


@router.get("/{key_id}")
async def get_api_key(key_id: UUID, ws: WorkspaceAdmin, api_key_service: ApiKeySvc) -> APIKeyResponse:
    """Возвращает метаданные API-ключа (имя, префикс, сроки, статус). Секрет не возвращается."""
    api_key = await api_key_service.get_api_key_by_id(key_id, ws.workspace_id)

    if not api_key:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API-ключ не найден")

    return api_key


@router.post("/{key_id}/rotate")
async def rotate_api_key(key_id: UUID, ws: WorkspaceAdmin, api_key_service: ApiKeySvc) -> APIKeyCreatedResponse:
    """
    Обновляет секрет API-ключа. Старый секрет сразу перестаёт работать, новый
    возвращается один раз. Идентификатор и имя ключа сохраняются, чтобы не
    пересоздавать клиентские конфигурации.
    """
    result = await api_key_service.rotate_api_key(key_id, ws.workspace_id)

    if not result:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API-ключ не найден")

    api_key, plain_key = result

    return APIKeyCreatedResponse(
        id=api_key.id,
        key=plain_key,
        key_prefix=api_key.key_prefix,
        name=api_key.name,
        role=api_key.role,
        is_active=api_key.is_active,
        expires_at=api_key.expires_at,
        last_used_at=api_key.last_used_at,
        rotated_at=api_key.rotated_at,
        created_at=api_key.created_at,
    )


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def deactivate_api_key(key_id: UUID, ws: WorkspaceAdmin, api_key_service: ApiKeySvc) -> None:
    """Деактивирует API-ключ. Запросы с этим ключом сразу перестают проходить аутентификацию. Действие необратимо."""
    success = await api_key_service.deactivate_api_key(key_id, ws.workspace_id)

    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API-ключ не найден")
