import hmac
import logging
from uuid import UUID

from fastapi import Depends, Header, HTTPException, WebSocket, status
from fastapi.security import APIKeyHeader
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.common import WorkspaceRoleEnum
from src.infrastructure.db import db_context, get_db
from src.models.user import User
from src.security.jwt import decode_demo_token, decode_token, verify_token
from src.services.api_key import APIKeyService, get_api_key_service

logger = logging.getLogger(__name__)
TOKEN_SUBPROTOCOL_PREFIX = "access_token."
APP_SUBPROTOCOL = "alloya.v1"

# auto_error=False allows JWT fallback when no API key is provided.
API_KEY_HEADER = APIKeyHeader(name="X-API-Key", auto_error=False)


async def get_current_user_from_token(token: str) -> User | None:
    # Only JWT decode failures yield None. DB/infra errors propagate (500 beats silent auth-fail).
    user_id = decode_token(token)
    if not user_id:
        return None

    async with db_context() as db:
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()

        if not user or not user.is_active:
            return None

        return user


async def authenticate_websocket(websocket: WebSocket) -> User | None:
    # Frontend sends ["access_token.<jwt>", "alloya.v1"] as subprotocols.
    for protocol in websocket.scope["subprotocols"]:
        if protocol.startswith(TOKEN_SUBPROTOCOL_PREFIX):
            token = protocol.removeprefix(TOKEN_SUBPROTOCOL_PREFIX)
            return await get_current_user_from_token(token)

    logger.warning("WebSocket auth failed: no token in subprotocols")
    return None


async def accept_websocket_with_protocol(websocket: WebSocket) -> None:
    # Echo back only the non-token subprotocol.
    selected = APP_SUBPROTOCOL
    for protocol in websocket.scope["subprotocols"]:
        if not protocol.startswith(TOKEN_SUBPROTOCOL_PREFIX):
            selected = protocol
            break

    await websocket.accept(subprotocol=selected)


async def get_user_from_api_key(api_key: str, api_key_service: APIKeyService, db: AsyncSession) -> User | None:
    api_key_obj = await api_key_service.validate_api_key(api_key)
    if not api_key_obj:
        return None

    # API keys are workspace-scoped; pick any active user from the workspace.
    result = await db.execute(
        select(User)
        .where(
            User.workspace_id == api_key_obj.workspace_id,
            User.is_active == True,
        )
        .limit(1)
    )
    return result.scalar_one_or_none()


async def get_current_user(
    api_key: str | None = Depends(API_KEY_HEADER),
    user_id: UUID | None = Depends(verify_token),
    db: AsyncSession = Depends(get_db),
    api_key_service: APIKeyService = Depends(get_api_key_service),
) -> User:
    # Priority: X-API-Key header → Bearer token.
    user = None

    if api_key:
        user = await get_user_from_api_key(api_key, api_key_service, db)
        if not user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Недействительный API-ключ")

    elif user_id:
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Требуется авторизация")

    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Пользователь неактивен")

    return user


async def require_workspace(current_user: User = Depends(get_current_user)) -> User:
    if not current_user.workspace_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Для доступа к этому ресурсу требуется рабочее пространство",
        )
    return current_user


def require_workspace_role(*allowed_roles: WorkspaceRoleEnum):
    async def checker(current_user: User = Depends(require_workspace)) -> User:
        if current_user.workspace_role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Требуется одна из ролей: {', '.join(r.value for r in allowed_roles)}",
            )
        return current_user

    return checker


require_workspace_owner = require_workspace_role(WorkspaceRoleEnum.OWNER)
require_workspace_admin = require_workspace_role(WorkspaceRoleEnum.OWNER, WorkspaceRoleEnum.ADMIN)
require_workspace_member = require_workspace_role(
    WorkspaceRoleEnum.OWNER,
    WorkspaceRoleEnum.ADMIN,
    WorkspaceRoleEnum.MEMBER,
)


async def require_jwt_user(
    api_key: str | None = Depends(API_KEY_HEADER),
    user: User = Depends(require_workspace_member),
) -> User:
    # JWT-only: rejects API key auth (e.g. test calls using the platform phone number).
    if api_key:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Этот эндпоинт недоступен через API-ключ")
    return user


async def require_internal(x_internal_key: str | None = Header(None)) -> None:
    # Server-to-server only (SvelteKit backend, not browsers). Shared secret in INTERNAL_API_KEY env.
    if not x_internal_key or not hmac.compare_digest(x_internal_key, CONFIG.INTERNAL_API_KEY):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Недействительный внутренний API-ключ")


def authenticate_demo_websocket(websocket: WebSocket) -> UUID | None:
    # Demo token carries DEMO type with call_id (not user_id) in `sub`.
    for protocol in websocket.scope["subprotocols"]:
        if protocol.startswith(TOKEN_SUBPROTOCOL_PREFIX):
            token = protocol.removeprefix(TOKEN_SUBPROTOCOL_PREFIX)
            return decode_demo_token(token)
    return None
