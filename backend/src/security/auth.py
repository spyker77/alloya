import hmac
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends, Header, HTTPException, WebSocket, status
from fastapi.security import APIKeyHeader
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from starlette.websockets import WebSocketState

from src.config import CONFIG
from src.enums.common import WorkspaceRoleEnum
from src.enums.websocket import WebSocketCloseEnum
from src.infrastructure.db import db_context, get_db
from src.infrastructure.redis import redis_context
from src.infrastructure.tenancy import bind_workspace, release_workspace
from src.models.api_key import APIKey
from src.models.user import User
from src.models.workspace_membership import WorkspaceMembership
from src.security.jwt import AccessTokenClaims, decode_demo_token, decode_token, verify_token
from src.services.api_key import APIKeyService, get_api_key_service

logger = logging.getLogger(__name__)

TOKEN_SUBPROTOCOL_PREFIX = "access_token."
APP_SUBPROTOCOL = "alloya.v1"

# auto_error=False allows JWT fallback when no API key is provided.
API_KEY_HEADER = APIKeyHeader(name="X-API-Key", auto_error=False)


@dataclass(frozen=True)
class ActiveWorkspace:
    workspace_id: UUID
    role: WorkspaceRoleEnum


@dataclass(frozen=True)
class AuthContext:
    user: User
    workspace: ActiveWorkspace


def _resolve_role(user: User, workspace_id: UUID) -> WorkspaceRoleEnum:
    for m in user.memberships:
        if m.workspace_id == workspace_id:
            return m.role
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="У вас нет доступа к этому рабочему пространству",
    )


def _principal_loaders() -> tuple:
    return (selectinload(User.memberships).selectinload(WorkspaceMembership.workspace),)


async def _active_workspace_user(db: AsyncSession, workspace_id, predicate) -> User | None:
    row = await db.execute(
        select(User)
        .options(*_principal_loaders())
        .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
        .where(WorkspaceMembership.workspace_id == workspace_id, User.is_active, predicate)
        .order_by(User.id)
        .limit(1)
    )
    return row.scalars().first()


async def _api_key_principal(db: AsyncSession, api_key_obj: APIKey) -> tuple[User, WorkspaceRoleEnum] | None:
    if api_key_obj.created_by_user_id is not None:
        creator = await _active_workspace_user(db, api_key_obj.workspace_id, User.id == api_key_obj.created_by_user_id)
        if creator is not None:
            return creator, api_key_obj.role
    owner = await _active_workspace_user(
        db,
        api_key_obj.workspace_id,
        WorkspaceMembership.role == WorkspaceRoleEnum.OWNER,
    )
    if owner is None:
        return None
    return owner, api_key_obj.role


async def _authenticate(
    api_key: str | None,
    claims: AccessTokenClaims | None,
    db: AsyncSession,
    api_key_service: APIKeyService,
) -> AuthContext:
    # Priority: X-API-Key header → Bearer token.
    if api_key:
        api_key_obj = await api_key_service.validate_api_key(api_key)
        principal = await _api_key_principal(db, api_key_obj) if api_key_obj else None
        if api_key_obj is None or principal is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Недействительный API-ключ")
        user, role = principal
        return AuthContext(user=user, workspace=ActiveWorkspace(api_key_obj.workspace_id, role))

    if not claims:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Требуется авторизация")

    result = await db.execute(
        select(User)
        .options(selectinload(User.memberships).selectinload(WorkspaceMembership.workspace))
        .where(User.id == claims.user_id)
        .execution_options(populate_existing=True)
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Требуется авторизация")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Пользователь неактивен")
    if claims.active_workspace_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Сначала присоединитесь к рабочему пространству или создайте новое",
        )
    role = _resolve_role(user, claims.active_workspace_id)
    return AuthContext(user=user, workspace=ActiveWorkspace(claims.active_workspace_id, role))


async def _get_auth_context(
    api_key: str | None = Depends(API_KEY_HEADER),
    claims: AccessTokenClaims | None = Depends(verify_token),
    db: AsyncSession = Depends(get_db),
    api_key_service: APIKeyService = Depends(get_api_key_service),
) -> AuthContext:
    return await _authenticate(api_key, claims, db, api_key_service)


async def get_current_user(auth: AuthContext = Depends(_get_auth_context)) -> User:
    return auth.user


async def reject_api_key(api_key: str | None = Depends(API_KEY_HEADER)) -> None:
    if api_key:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Этот эндпоинт недоступен через API-ключ")


async def _get_jwt_identity_user(
    _human: None = Depends(reject_api_key),
    claims: AccessTokenClaims | None = Depends(verify_token),
    db: AsyncSession = Depends(get_db),
) -> User:
    if claims is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Требуется авторизация")
    result = await db.execute(
        select(User)
        .options(*_principal_loaders())
        .where(User.id == claims.user_id)
        .execution_options(populate_existing=True)
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Требуется авторизация")
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Пользователь неактивен")
    return user


async def get_active_workspace(auth: AuthContext = Depends(_get_auth_context)) -> AsyncGenerator[ActiveWorkspace]:
    token = bind_workspace(auth.workspace.workspace_id)
    try:
        yield auth.workspace
    finally:
        release_workspace(token)


def bearer_token(headers: Mapping[str, str]) -> str:
    scheme, _, token = headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


async def get_current_user_from_token(token: str) -> AuthContext | None:
    # WebSocket entry point — same validation as the HTTP path but using a token string directly.
    claims = decode_token(token)
    if not claims:
        return None

    async with db_context() as db:
        result = await db.execute(select(User).options(*_principal_loaders()).where(User.id == claims.user_id))
        user = result.scalar_one_or_none()
        if not user or not user.is_active:
            return None
        if claims.active_workspace_id is None:
            return None
        try:
            role = _resolve_role(user, claims.active_workspace_id)
        except HTTPException:
            return None
        return AuthContext(user=user, workspace=ActiveWorkspace(claims.active_workspace_id, role))


@dataclass(frozen=True)
class ApiKeyPrincipal:
    workspace_id: UUID
    role: WorkspaceRoleEnum
    email_verified: bool


async def resolve_workspace_from_api_key(api_key: str | None) -> ApiKeyPrincipal | None:
    if not api_key:
        return None

    async with db_context() as db, redis_context() as redis:
        api_key_obj = await APIKeyService(db, redis).validate_api_key(api_key)
        if not api_key_obj:
            return None
        workspace_id = api_key_obj.workspace_id
        principal = await _api_key_principal(db, api_key_obj)

    if principal is None:
        return None
    user, role = principal
    return ApiKeyPrincipal(workspace_id, role, user.email_verified_at is not None)


async def authenticate_websocket(
    websocket: WebSocket,
    allowed_roles: tuple[WorkspaceRoleEnum, ...],
) -> AuthContext | None:
    # Frontend sends ["access_token.<jwt>", "alloya.v1"] as subprotocols.
    for protocol in websocket.scope["subprotocols"]:
        if protocol.startswith(TOKEN_SUBPROTOCOL_PREFIX):
            token = protocol.removeprefix(TOKEN_SUBPROTOCOL_PREFIX)
            auth = await get_current_user_from_token(token)
            if auth is None:
                return None
            if auth.workspace.role not in allowed_roles:
                logger.warning(f"WebSocket auth failed: role {auth.workspace.role} not in {allowed_roles}")
                return None
            return auth

    logger.warning("WebSocket auth failed: no token in subprotocols")
    return None


async def accept_websocket_with_protocol(websocket: WebSocket) -> None:
    # Echo back only the non-token subprotocol.
    selected = None
    for protocol in websocket.scope["subprotocols"]:
        if not protocol.startswith(TOKEN_SUBPROTOCOL_PREFIX):
            selected = protocol
            break

    await websocket.accept(subprotocol=selected)


async def still_authorized(auth: AuthContext, allowed_roles: tuple[WorkspaceRoleEnum, ...]) -> bool:
    try:
        async with db_context() as db:
            result = await db.execute(select(User).options(*_principal_loaders()).where(User.id == auth.user.id))
            user = result.scalar_one_or_none()
    except Exception:
        logger.exception(f"Re-authorization unavailable for user {auth.user.id}, holding the session open")
        return True
    if not user or not user.is_active:
        return False
    try:
        role = _resolve_role(user, auth.workspace.workspace_id)
    except HTTPException:
        return False
    return role in allowed_roles


async def reject_websocket(websocket: WebSocket, code: WebSocketCloseEnum) -> None:
    if websocket.client_state == WebSocketState.CONNECTING:
        await accept_websocket_with_protocol(websocket)
    await websocket.close(code=code, reason=code.reason)


async def reject_handshake(websocket: WebSocket) -> None:
    await websocket.close()


def require_workspace_role(*allowed_roles: WorkspaceRoleEnum) -> Callable[..., Awaitable[ActiveWorkspace]]:
    async def checker(ws: ActiveWorkspace = Depends(get_active_workspace)) -> ActiveWorkspace:
        if ws.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Недостаточно прав для этого действия",
            )
        return ws

    return checker


WORKSPACE_OWNER_ROLES = (WorkspaceRoleEnum.OWNER,)
WORKSPACE_ADMIN_ROLES = (WorkspaceRoleEnum.OWNER, WorkspaceRoleEnum.ADMIN)
WORKSPACE_MEMBER_ROLES = (WorkspaceRoleEnum.OWNER, WorkspaceRoleEnum.ADMIN, WorkspaceRoleEnum.MEMBER)

require_workspace_owner = require_workspace_role(*WORKSPACE_OWNER_ROLES)
require_workspace_admin = require_workspace_role(*WORKSPACE_ADMIN_ROLES)
require_workspace_member = require_workspace_role(*WORKSPACE_MEMBER_ROLES)


EMAIL_NOT_VERIFIED = "email_not_verified"


async def require_verified_email(auth: AuthContext = Depends(_get_auth_context)) -> ActiveWorkspace:
    if auth.user.email_verified_at is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": EMAIL_NOT_VERIFIED,
                "message": "Подтвердите адрес почты, чтобы пользоваться этой возможностью",
            },
        )
    return auth.workspace


async def require_verified_member(
    ws: ActiveWorkspace = Depends(require_workspace_member),
    _verified: ActiveWorkspace = Depends(require_verified_email),
) -> ActiveWorkspace:
    return ws


async def require_verified_admin(
    ws: ActiveWorkspace = Depends(require_workspace_admin),
    _verified: ActiveWorkspace = Depends(require_verified_email),
) -> ActiveWorkspace:
    return ws


async def require_verified_owner(
    ws: ActiveWorkspace = Depends(require_workspace_owner),
    _verified: ActiveWorkspace = Depends(require_verified_email),
) -> ActiveWorkspace:
    return ws


async def get_current_jwt_user(user: User = Depends(get_current_user), _human: None = Depends(reject_api_key)) -> User:
    return user


async def get_current_identity_user(user: User = Depends(_get_jwt_identity_user)) -> User:
    return user


async def get_onboarding_user(
    claims: AccessTokenClaims | None = Depends(verify_token),
    user: User = Depends(get_current_identity_user),
) -> User:
    if claims is None or not claims.is_identity_only:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="У пользователя уже есть активное рабочее пространство",
        )
    return user


async def require_jwt_workspace_member(
    ws: ActiveWorkspace = Depends(require_workspace_member),
    _human: None = Depends(reject_api_key),
) -> ActiveWorkspace:
    return ws


async def require_verified_jwt_member(
    ws: ActiveWorkspace = Depends(require_jwt_workspace_member),
    _verified: ActiveWorkspace = Depends(require_verified_email),
) -> ActiveWorkspace:
    return ws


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
