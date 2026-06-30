from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.responses import Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.config import CONFIG
from src.enums.common import EnvironmentEnum, TokenTypeEnum
from src.utils.time_utils import utcnow

ACCESS_TOKEN_TTL = timedelta(minutes=15)
REFRESH_TOKEN_TTL = timedelta(days=7)

REFRESH_COOKIE_NAME = "refresh_token"
REFRESH_COOKIE_MAX_AGE = int(REFRESH_TOKEN_TTL.total_seconds())

# auto_error=False allows API key fallback when no Bearer token is provided.
security = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AccessTokenClaims:
    user_id: UUID
    active_workspace_id: UUID


def create_access_token(
    user_id: UUID,
    active_workspace_id: UUID,
    expires_delta: timedelta | None = None,
) -> str:
    expire = utcnow() + (expires_delta or ACCESS_TOKEN_TTL)
    to_encode = {
        "sub": str(user_id),
        "type": TokenTypeEnum.ACCESS,
        "active_workspace_id": str(active_workspace_id),
        "exp": expire,
        "iat": utcnow(),
    }
    return jwt.encode(to_encode, CONFIG.SECRET_KEY, algorithm="HS256")


def create_refresh_token(user_id: UUID, token_version: int) -> str:
    expire = utcnow() + REFRESH_TOKEN_TTL
    to_encode = {
        "sub": str(user_id),
        "type": TokenTypeEnum.REFRESH,
        "version": token_version,
        "exp": expire,
        "iat": utcnow(),
    }
    return jwt.encode(to_encode, CONFIG.SECRET_KEY, algorithm="HS256")


def create_demo_token(call_id: UUID) -> str:
    # Short-lived (5 min) read-only token for demo-call WebSocket. DEMO type is rejected
    # by decode_token/verify_token so it can never be used as a regular auth token.
    expire = utcnow() + timedelta(minutes=5)
    to_encode = {
        "sub": str(call_id),
        "type": TokenTypeEnum.DEMO,
        "exp": expire,
        "iat": utcnow(),
    }
    return jwt.encode(to_encode, CONFIG.SECRET_KEY, algorithm="HS256")


def decode_demo_token(token: str) -> UUID | None:
    try:
        payload = jwt.decode(token, CONFIG.SECRET_KEY, algorithms=["HS256"])
        if payload.get("type") != TokenTypeEnum.DEMO:
            return None
        call_id = payload.get("sub")
        if call_id is None:
            return None
        return UUID(call_id)
    except jwt.ExpiredSignatureError, jwt.InvalidTokenError:
        return None


def create_stream_token(call_id: UUID) -> str:
    # Short-lived per-call token for media-stream WebSocket auth. Embedded in the wss://
    # URL we hand to the telephony provider; verified on connect to bind the WS to one call.
    expire = utcnow() + timedelta(minutes=10)
    to_encode = {
        "sub": str(call_id),
        "type": TokenTypeEnum.STREAM,
        "exp": expire,
        "iat": utcnow(),
    }
    return jwt.encode(to_encode, CONFIG.SECRET_KEY, algorithm="HS256")


def decode_stream_token(token: str) -> UUID | None:
    try:
        payload = jwt.decode(token, CONFIG.SECRET_KEY, algorithms=["HS256"])
        if payload.get("type") != TokenTypeEnum.STREAM:
            return None
        call_id = payload.get("sub")
        if call_id is None:
            return None
        return UUID(call_id)
    except jwt.ExpiredSignatureError, jwt.InvalidTokenError:
        return None


def decode_refresh_token(token: str) -> tuple[UUID, int] | None:
    try:
        payload = jwt.decode(token, CONFIG.SECRET_KEY, algorithms=["HS256"])
        if payload.get("type") != TokenTypeEnum.REFRESH:
            return None
        user_id = payload.get("sub")
        version = payload.get("version")
        if user_id is None or version is None:
            return None
        return UUID(user_id), int(version)
    except jwt.ExpiredSignatureError, jwt.InvalidTokenError:
        return None


def decode_token(token: str) -> AccessTokenClaims | None:
    try:
        payload = jwt.decode(token, CONFIG.SECRET_KEY, algorithms=["HS256"])
        if payload.get("type") != TokenTypeEnum.ACCESS:
            return None
        user_id = payload.get("sub")
        active_workspace_id = payload.get("active_workspace_id")
        if user_id is None or active_workspace_id is None:
            return None
        return AccessTokenClaims(
            user_id=UUID(user_id),
            active_workspace_id=UUID(active_workspace_id),
        )
    except jwt.ExpiredSignatureError, jwt.InvalidTokenError, ValueError:
        return None


def verify_token(credentials: HTTPAuthorizationCredentials | None = Depends(security)) -> AccessTokenClaims | None:
    # Returns None if no token (allows API key fallback). Raises on invalid/expired.
    if credentials is None:
        return None

    try:
        payload = jwt.decode(credentials.credentials, CONFIG.SECRET_KEY, algorithms=["HS256"])

        if payload.get("type") != TokenTypeEnum.ACCESS:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Недействительный тип токена",
                headers={"WWW-Authenticate": "Bearer"},
            )

        user_id = payload.get("sub")
        active_workspace_id = payload.get("active_workspace_id")
        if user_id is None or active_workspace_id is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Недействительное содержимое токена",
            )

        return AccessTokenClaims(
            user_id=UUID(user_id),
            active_workspace_id=UUID(active_workspace_id),
        )

    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Срок действия токена истёк",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Не удалось проверить учётные данные",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None


def set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=CONFIG.ENVIRONMENT != EnvironmentEnum.DEV,
        samesite="lax",
        path="/api/auth",
        max_age=REFRESH_COOKIE_MAX_AGE,
    )


def clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        httponly=True,
        secure=CONFIG.ENVIRONMENT != EnvironmentEnum.DEV,
        samesite="lax",
        path="/api/auth",
    )
