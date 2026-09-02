from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from starlette.websockets import WebSocketState

from src.enums.common import WorkspaceRoleEnum
from src.enums.websocket import WebSocketCloseEnum
from src.models.workspace_membership import WorkspaceMembership
from src.security.auth import (
    TOKEN_SUBPROTOCOL_PREFIX,
    WORKSPACE_MEMBER_ROLES,
    _authenticate,
    accept_websocket_with_protocol,
    authenticate_demo_websocket,
    authenticate_websocket,
    get_current_user_from_token,
    reject_websocket,
    resolve_workspace_from_api_key,
    still_authorized,
)
from src.security.jwt import (
    AccessTokenClaims,
    SessionScope,
    create_access_token,
    create_demo_token,
    create_refresh_token,
)
from src.services.api_key import APIKeyService
from src.services.user import UserService


def _make_claims(user_id, workspace_id) -> AccessTokenClaims:
    return AccessTokenClaims(user_id=user_id, active_workspace_id=workspace_id, scope=SessionScope.WORKSPACE)


async def test_get_current_user_valid(db_session, test_user, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    auth = await _authenticate(
        api_key=None,
        claims=_make_claims(test_user.user.id, test_user.workspace_id),
        db=db_session,
        api_key_service=api_key_service,
    )

    assert auth.user.id == test_user.user.id
    assert auth.user.email == test_user.user.email


async def test_get_current_user_not_found(db_session, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    with pytest.raises(HTTPException) as exc_info:
        await _authenticate(
            api_key=None,
            claims=_make_claims(uuid4(), uuid4()),
            db=db_session,
            api_key_service=api_key_service,
        )

    assert exc_info.value.status_code == 401
    assert "Требуется авторизация" in exc_info.value.detail


async def test_get_current_user_inactive(db_session, test_user, redis_client):
    user_service = UserService(db_session)
    api_key_service = APIKeyService(db_session, redis_client)
    await user_service.deactivate_user(test_user.user.id)

    with pytest.raises(HTTPException) as exc_info:
        await _authenticate(
            api_key=None,
            claims=_make_claims(test_user.user.id, test_user.workspace_id),
            db=db_session,
            api_key_service=api_key_service,
        )

    assert exc_info.value.status_code == 403
    assert "неактивен" in exc_info.value.detail


async def test_get_current_user_with_api_key(db_session, test_user, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    _, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id, "Test Key", created_by_user_id=test_user.user.id
    )

    auth = await _authenticate(api_key=plain_key, claims=None, db=db_session, api_key_service=api_key_service)

    assert auth.user.id == test_user.user.id
    assert auth.user.email == test_user.user.email


async def test_api_key_grants_the_keys_role_over_its_creators(db_session, test_user, member_in_workspace, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    member = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)
    _, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Deploy Key",
        created_by_user_id=member.user.id,
        role=WorkspaceRoleEnum.OWNER,
    )

    auth = await _authenticate(api_key=plain_key, claims=None, db=db_session, api_key_service=api_key_service)

    assert auth.user.id == member.user.id
    assert auth.workspace.role == WorkspaceRoleEnum.OWNER


async def test_api_key_outlives_the_person_who_created_it(db_session, test_user, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Legacy Key",
        created_by_user_id=test_user.user.id,
    )
    api_key.created_by_user_id = None
    await db_session.commit()

    auth = await _authenticate(api_key=plain_key, claims=None, db=db_session, api_key_service=api_key_service)

    assert auth.workspace.workspace_id == test_user.workspace_id


async def test_an_orphaned_key_does_not_inherit_the_owner_it_falls_back_to(db_session, test_user, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Legacy Key",
        created_by_user_id=test_user.user.id,
    )
    api_key.created_by_user_id = None
    await db_session.commit()
    assert test_user.role == WorkspaceRoleEnum.OWNER

    auth = await _authenticate(api_key=plain_key, claims=None, db=db_session, api_key_service=api_key_service)

    assert auth.workspace.role == WorkspaceRoleEnum.MEMBER


async def test_a_key_carries_its_own_role_not_its_creators(db_session, test_user, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    _, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Read-only integration",
        created_by_user_id=test_user.user.id,
    )

    auth = await _authenticate(api_key=plain_key, claims=None, db=db_session, api_key_service=api_key_service)

    assert test_user.role == WorkspaceRoleEnum.OWNER
    assert auth.user.id == test_user.user.id
    assert auth.workspace.role == WorkspaceRoleEnum.MEMBER


async def test_get_current_user_invalid_api_key(db_session, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    with pytest.raises(HTTPException) as exc_info:
        await _authenticate(api_key="invalid_key", claims=None, db=db_session, api_key_service=api_key_service)

    assert exc_info.value.status_code == 401
    assert "Недействительный API-ключ" in exc_info.value.detail


async def test_resolve_workspace_from_api_key(db_session, test_user, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    _, plain = await api_key_service.create_api_key(test_user.workspace_id, "mcp", test_user.user.id)
    resolved = await resolve_workspace_from_api_key(plain)
    assert (resolved.workspace_id, resolved.role) == (test_user.workspace_id, WorkspaceRoleEnum.MEMBER)
    assert resolved.email_verified is True
    assert await resolve_workspace_from_api_key("not-a-real-key") is None
    assert await resolve_workspace_from_api_key(None) is None


async def test_resolve_workspace_rejects_deactivated_user(db_session, test_user, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    _, plain = await api_key_service.create_api_key(test_user.workspace_id, "mcp", test_user.user.id)
    await UserService(db_session).deactivate_user(test_user.user.id)

    assert await resolve_workspace_from_api_key(plain) is None  # MCP path
    with pytest.raises(HTTPException) as exc_info:  # REST path agrees
        await _authenticate(api_key=plain, claims=None, db=db_session, api_key_service=api_key_service)
    assert exc_info.value.status_code == 401


async def test_get_current_user_from_token_valid(test_user):
    token = create_access_token(test_user.user.id, test_user.workspace_id)

    auth = await get_current_user_from_token(token)

    assert auth is not None
    assert auth.user.id == test_user.user.id


async def test_get_current_user_from_token_invalid():
    user = await get_current_user_from_token("invalid_token")

    assert user is None


async def test_get_current_user_from_token_user_not_found():
    token = create_access_token(uuid4(), uuid4())

    user = await get_current_user_from_token(token)

    assert user is None


async def test_get_current_user_from_token_inactive_user(test_user, db_session):
    user_service = UserService(db_session)
    await user_service.deactivate_user(test_user.user.id)
    token = create_access_token(test_user.user.id, test_user.workspace_id)

    user = await get_current_user_from_token(token)

    assert user is None


async def test_get_current_user_from_token_propagates_db_error(test_user, monkeypatch):
    token = create_access_token(test_user.user.id, test_user.workspace_id)

    @asynccontextmanager
    async def mock_session_maker():
        raise RuntimeError("Database connection failed")
        yield

    monkeypatch.setattr("src.security.auth.db_context", mock_session_maker)

    with pytest.raises(RuntimeError, match="Database connection failed"):
        await get_current_user_from_token(token)


async def test_get_current_user_from_token_rejects_refresh(test_user):
    token = create_refresh_token(test_user.user.id, test_user.user.token_version, test_user.workspace_id)

    user = await get_current_user_from_token(token)

    assert user is None


async def test_authenticate_websocket_valid_token(test_user, mock_websocket):
    token = create_access_token(test_user.user.id, test_user.workspace_id)
    mock_websocket.scope = {"subprotocols": [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", "alloya.v1"]}

    auth = await authenticate_websocket(mock_websocket, WORKSPACE_MEMBER_ROLES)

    assert auth is not None
    assert auth.user.id == test_user.user.id


async def test_authenticate_websocket_no_token_subprotocol(mock_websocket):
    mock_websocket.scope = {"subprotocols": ["alloya.v1"]}

    user = await authenticate_websocket(mock_websocket, WORKSPACE_MEMBER_ROLES)

    assert user is None


async def test_authenticate_websocket_invalid_token(mock_websocket):
    mock_websocket.scope = {"subprotocols": [f"{TOKEN_SUBPROTOCOL_PREFIX}invalid_jwt", "alloya.v1"]}

    user = await authenticate_websocket(mock_websocket, WORKSPACE_MEMBER_ROLES)

    assert user is None


async def test_authenticate_websocket_empty_subprotocols(mock_websocket):
    mock_websocket.scope = {"subprotocols": []}

    user = await authenticate_websocket(mock_websocket, WORKSPACE_MEMBER_ROLES)

    assert user is None


async def test_accept_websocket_echoes_non_token_protocol(mock_websocket):
    mock_websocket.scope = {"subprotocols": [f"{TOKEN_SUBPROTOCOL_PREFIX}some_jwt", "custom.proto"]}

    await accept_websocket_with_protocol(mock_websocket)

    mock_websocket.accept.assert_awaited_once_with(subprotocol="custom.proto")


async def test_accept_websocket_echoes_only_an_offered_protocol(mock_websocket):
    mock_websocket.scope = {"subprotocols": [f"{TOKEN_SUBPROTOCOL_PREFIX}some_jwt", "alloya.v1"]}

    await accept_websocket_with_protocol(mock_websocket)

    mock_websocket.accept.assert_awaited_once_with(subprotocol="alloya.v1")


async def test_accept_websocket_selects_nothing_when_client_offered_nothing(mock_websocket):
    mock_websocket.scope = {"subprotocols": []}

    await accept_websocket_with_protocol(mock_websocket)

    mock_websocket.accept.assert_awaited_once_with(subprotocol=None)


async def test_accept_websocket_never_selects_the_token_protocol(mock_websocket):
    mock_websocket.scope = {"subprotocols": [f"{TOKEN_SUBPROTOCOL_PREFIX}some_jwt"]}

    await accept_websocket_with_protocol(mock_websocket)

    mock_websocket.accept.assert_awaited_once_with(subprotocol=None)


def test_authenticate_demo_websocket_valid_token(mock_websocket):
    call_id = uuid4()
    token = create_demo_token(call_id)
    mock_websocket.scope = {"subprotocols": [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", "alloya.v1"]}

    result = authenticate_demo_websocket(mock_websocket)

    assert result == call_id


def test_authenticate_demo_websocket_no_token(mock_websocket):
    mock_websocket.scope = {"subprotocols": ["alloya.v1"]}

    result = authenticate_demo_websocket(mock_websocket)

    assert result is None


def test_authenticate_demo_websocket_invalid_token(mock_websocket):
    mock_websocket.scope = {"subprotocols": [f"{TOKEN_SUBPROTOCOL_PREFIX}invalid_jwt", "alloya.v1"]}

    result = authenticate_demo_websocket(mock_websocket)

    assert result is None


def test_authenticate_demo_websocket_empty_subprotocols(mock_websocket):
    mock_websocket.scope = {"subprotocols": []}

    result = authenticate_demo_websocket(mock_websocket)

    assert result is None


async def test_reject_websocket_accepts_a_connecting_socket_before_closing(mock_websocket):
    mock_websocket.scope = {"subprotocols": []}
    mock_websocket.client_state = WebSocketState.CONNECTING

    await reject_websocket(mock_websocket, WebSocketCloseEnum.AUTH_FAILED)

    mock_websocket.accept.assert_awaited_once()
    mock_websocket.close.assert_awaited_once_with(
        code=WebSocketCloseEnum.AUTH_FAILED, reason=WebSocketCloseEnum.AUTH_FAILED.reason
    )


async def test_reject_websocket_does_not_re_accept_an_open_socket(mock_websocket):
    mock_websocket.client_state = WebSocketState.CONNECTED

    await reject_websocket(mock_websocket, WebSocketCloseEnum.NOT_FOUND)

    mock_websocket.accept.assert_not_awaited()
    mock_websocket.close.assert_awaited_once_with(
        code=WebSocketCloseEnum.NOT_FOUND, reason=WebSocketCloseEnum.NOT_FOUND.reason
    )


async def test_authenticate_websocket_rejects_a_role_outside_the_allowlist(test_user, mock_websocket, db_session):
    membership = (
        await db_session.execute(select(WorkspaceMembership).where(WorkspaceMembership.user_id == test_user.user.id))
    ).scalar_one()
    membership.role = WorkspaceRoleEnum.VIEWER
    await db_session.commit()
    token = create_access_token(test_user.user.id, test_user.workspace_id)
    mock_websocket.scope = {"subprotocols": [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", "alloya.v1"]}

    assert await authenticate_websocket(mock_websocket, WORKSPACE_MEMBER_ROLES) is None


async def test_authenticate_websocket_admits_a_role_inside_the_allowlist(test_user, mock_websocket):
    token = create_access_token(test_user.user.id, test_user.workspace_id)
    mock_websocket.scope = {"subprotocols": [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", "alloya.v1"]}

    auth = await authenticate_websocket(mock_websocket, WORKSPACE_MEMBER_ROLES)

    assert auth is not None
    assert auth.user.id == test_user.user.id


async def test_still_authorized_true_for_a_live_member(test_user):
    auth = test_user.as_auth_context()

    assert await still_authorized(auth, WORKSPACE_MEMBER_ROLES) is True


async def test_still_authorized_false_once_the_user_is_deactivated(test_user, db_session):
    auth = test_user.as_auth_context()
    await UserService(db_session).deactivate_user(test_user.user.id)

    assert await still_authorized(auth, WORKSPACE_MEMBER_ROLES) is False


async def test_still_authorized_false_once_the_role_is_demoted(test_user, db_session):
    auth = test_user.as_auth_context()
    membership = (
        await db_session.execute(select(WorkspaceMembership).where(WorkspaceMembership.user_id == test_user.user.id))
    ).scalar_one()
    membership.role = WorkspaceRoleEnum.VIEWER
    await db_session.commit()

    assert await still_authorized(auth, WORKSPACE_MEMBER_ROLES) is False


async def test_still_authorized_holds_the_session_when_the_database_is_unreachable(test_user, monkeypatch):
    auth = test_user.as_auth_context()

    @asynccontextmanager
    async def unreachable():
        raise RuntimeError("Database connection failed")
        yield

    monkeypatch.setattr("src.security.auth.db_context", unreachable)

    assert await still_authorized(auth, WORKSPACE_MEMBER_ROLES) is True


async def test_removing_the_creator_from_the_workspace_does_not_kill_the_key(
    db_session,
    test_user,
    member_in_workspace,
    redis_client,
):
    api_key_service = APIKeyService(db_session, redis_client)
    member = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)
    _, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "CRM Key",
        created_by_user_id=member.user.id,
    )
    await db_session.execute(
        WorkspaceMembership.__table__.delete().where(WorkspaceMembership.user_id == member.user.id)
    )
    await db_session.commit()

    auth = await _authenticate(api_key=plain_key, claims=None, db=db_session, api_key_service=api_key_service)

    assert auth.user.id == test_user.user.id  # the active owner stands in as the audit principal
    assert auth.workspace.role == WorkspaceRoleEnum.MEMBER  # the role still comes from the key


async def test_the_key_dies_only_with_the_last_active_owner(db_session, test_user, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    _, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Orphan Key",
        created_by_user_id=test_user.user.id,
    )
    await UserService(db_session).deactivate_user(test_user.user.id)

    with pytest.raises(HTTPException) as exc_info:
        await _authenticate(api_key=plain_key, claims=None, db=db_session, api_key_service=api_key_service)

    assert exc_info.value.status_code == 401
