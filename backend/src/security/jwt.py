from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Any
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
RESET_TOKEN_TTL = timedelta(minutes=30)
VERIFY_TOKEN_TTL = timedelta(hours=48)
DEMO_TOKEN_TTL = timedelta(minutes=20)
STREAM_TOKEN_TTL = timedelta(minutes=10)

REFRESH_COOKIE_NAME = "refresh_token"
REFRESH_COOKIE_MAX_AGE = int(REFRESH_TOKEN_TTL.total_seconds())

# auto_error=False allows API key fallback when no Bearer token is provided.
security = HTTPBearer(auto_error=False)


class WrongTokenType(jwt.InvalidTokenError):
    pass


class SessionScope(StrEnum):
    WORKSPACE = "workspace"
    IDENTITY = "identity"


def issue(token_type: TokenTypeEnum, subject: UUID, ttl: timedelta, claims: dict[str, Any]) -> str:
    now = utcnow()
    payload = {"sub": str(subject), "type": token_type, "exp": now + ttl, "iat": now, **claims}
    return jwt.encode(payload, CONFIG.SECRET_KEY, algorithm="HS256")


def read_or_raise(token: str, token_type: TokenTypeEnum) -> dict[str, Any]:
    claims = jwt.decode(token, CONFIG.SECRET_KEY, algorithms=["HS256"])
    if claims.get("type") != token_type:
        raise WrongTokenType(f"expected {token_type}")
    return claims


def read(token: str, token_type: TokenTypeEnum) -> dict[str, Any] | None:
    try:
        return read_or_raise(token, token_type)
    except jwt.InvalidTokenError:
        return None


def as_uuid(value: Any) -> UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def subject_of(claims: dict[str, Any]) -> UUID | None:
    return as_uuid(claims.get("sub"))


@dataclass(frozen=True)
class AccessTokenClaims:
    user_id: UUID
    active_workspace_id: UUID | None
    scope: SessionScope

    @property
    def is_identity_only(self) -> bool:
        return self.scope is SessionScope.IDENTITY


@dataclass(frozen=True)
class VersionedTokenClaims:
    user_id: UUID
    token_version: int


@dataclass(frozen=True)
class RefreshTokenClaims:
    user_id: UUID
    token_version: int
    active_workspace_id: UUID | None
    scope: SessionScope | None


@dataclass(frozen=True)
class VerifyTokenClaims:
    user_id: UUID
    email: str


def access_claims(claims: dict[str, Any]) -> AccessTokenClaims | None:
    user_id = subject_of(claims)
    raw_active_workspace_id = claims.get("active_workspace_id")
    active_workspace_id = as_uuid(raw_active_workspace_id)
    if raw_active_workspace_id is not None and active_workspace_id is None:
        return None
    raw_scope = claims.get("scope")
    if raw_scope is None and active_workspace_id is not None:
        scope = SessionScope.WORKSPACE  # access tokens issued before scoped sessions
    else:
        try:
            scope = SessionScope(raw_scope)
        except TypeError, ValueError:
            return None
    if user_id is None:
        return None
    if scope is SessionScope.WORKSPACE and active_workspace_id is None:
        return None
    if scope is SessionScope.IDENTITY and active_workspace_id is not None:
        return None
    return AccessTokenClaims(user_id=user_id, active_workspace_id=active_workspace_id, scope=scope)


def versioned_claims(claims: dict[str, Any]) -> VersionedTokenClaims | None:
    user_id = subject_of(claims)
    version = claims.get("version")
    if user_id is None or not isinstance(version, int):
        return None
    return VersionedTokenClaims(user_id=user_id, token_version=version)


def refresh_claims(claims: dict[str, Any]) -> RefreshTokenClaims | None:
    versioned = versioned_claims(claims)
    if versioned is None:
        return None

    raw_active_workspace_id = claims.get("active_workspace_id")
    active_workspace_id = as_uuid(raw_active_workspace_id)
    if raw_active_workspace_id is not None and active_workspace_id is None:
        return None
    raw_scope = claims.get("scope")
    if raw_scope is None:
        scope = None  # legacy refresh token: choose an available workspace at refresh time
    else:
        try:
            scope = SessionScope(raw_scope)
        except TypeError, ValueError:
            return None
        if scope is SessionScope.WORKSPACE and active_workspace_id is None:
            return None
        if scope is SessionScope.IDENTITY and active_workspace_id is not None:
            return None

    return RefreshTokenClaims(
        user_id=versioned.user_id,
        token_version=versioned.token_version,
        active_workspace_id=active_workspace_id,
        scope=scope,
    )


def create_access_token(user_id: UUID, active_workspace_id: UUID | None, expires_delta: timedelta | None = None) -> str:
    ttl = expires_delta if expires_delta is not None else ACCESS_TOKEN_TTL
    scope = SessionScope.WORKSPACE if active_workspace_id is not None else SessionScope.IDENTITY
    claims: dict[str, Any] = {"scope": scope}
    if active_workspace_id is not None:
        claims["active_workspace_id"] = str(active_workspace_id)
    return issue(TokenTypeEnum.ACCESS, user_id, ttl, claims)


def decode_token(token: str) -> AccessTokenClaims | None:
    claims = read(token, TokenTypeEnum.ACCESS)
    return access_claims(claims) if claims is not None else None


def create_refresh_token(user_id: UUID, token_version: int, active_workspace_id: UUID | None) -> str:
    scope = SessionScope.WORKSPACE if active_workspace_id is not None else SessionScope.IDENTITY
    claims: dict[str, Any] = {"version": token_version, "scope": scope}
    if active_workspace_id is not None:
        claims["active_workspace_id"] = str(active_workspace_id)
    return issue(TokenTypeEnum.REFRESH, user_id, REFRESH_TOKEN_TTL, claims)


def decode_refresh_token(token: str) -> RefreshTokenClaims | None:
    claims = read(token, TokenTypeEnum.REFRESH)
    return refresh_claims(claims) if claims is not None else None


def create_reset_token(user_id: UUID, token_version: int) -> str:
    return issue(TokenTypeEnum.RESET, user_id, RESET_TOKEN_TTL, {"version": token_version})


def decode_reset_token(token: str) -> VersionedTokenClaims | None:
    claims = read(token, TokenTypeEnum.RESET)
    return versioned_claims(claims) if claims is not None else None


def create_verify_token(user_id: UUID, email: str) -> str:
    return issue(TokenTypeEnum.VERIFY, user_id, VERIFY_TOKEN_TTL, {"email": email})


def decode_verify_token(token: str) -> VerifyTokenClaims | None:
    claims = read(token, TokenTypeEnum.VERIFY)
    if claims is None:
        return None
    user_id = subject_of(claims)
    email = claims.get("email")
    if user_id is None or not isinstance(email, str):
        return None
    return VerifyTokenClaims(user_id=user_id, email=email)


def create_demo_token(call_id: UUID) -> str:
    return issue(TokenTypeEnum.DEMO, call_id, DEMO_TOKEN_TTL, {})


def decode_demo_token(token: str) -> UUID | None:
    claims = read(token, TokenTypeEnum.DEMO)
    return subject_of(claims) if claims is not None else None


def create_stream_token(call_id: UUID) -> str:
    return issue(TokenTypeEnum.STREAM, call_id, STREAM_TOKEN_TTL, {})


def decode_stream_token(token: str) -> UUID | None:
    claims = read(token, TokenTypeEnum.STREAM)
    return subject_of(claims) if claims is not None else None


def verify_token(credentials: HTTPAuthorizationCredentials | None = Depends(security)) -> AccessTokenClaims | None:
    # Returns None if no token (allows API key fallback). Raises on invalid/expired.
    if credentials is None:
        return None

    try:
        payload = read_or_raise(credentials.credentials, TokenTypeEnum.ACCESS)
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Срок действия токена истёк",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    except WrongTokenType:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Недействительный тип токена",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Не удалось проверить учётные данные",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None

    claims = access_claims(payload)
    if claims is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Недействительное содержимое токена",
        )
    return claims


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
