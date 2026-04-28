from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from fastapi import HTTPException

from src.security.auth import (
    TOKEN_SUBPROTOCOL_PREFIX,
    accept_websocket_with_protocol,
    authenticate_demo_websocket,
    authenticate_websocket,
    get_current_user,
    get_current_user_from_token,
)
from src.security.jwt import create_access_token, create_demo_token, create_refresh_token
from src.services.api_key import APIKeyService
from src.services.user import UserService


async def test_get_current_user_valid(db_session, test_user, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    user = await get_current_user(api_key=None, user_id=test_user.id, db=db_session, api_key_service=api_key_service)

    assert user.id == test_user.id
    assert user.email == test_user.email


async def test_get_current_user_not_found(db_session, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    with pytest.raises(HTTPException) as exc_info:
        await get_current_user(api_key=None, user_id=uuid4(), db=db_session, api_key_service=api_key_service)

    assert exc_info.value.status_code == 401
    assert "Требуется авторизация" in exc_info.value.detail


async def test_get_current_user_inactive(db_session, test_user, redis_client):
    user_service = UserService(db_session)
    api_key_service = APIKeyService(db_session, redis_client)
    await user_service.deactivate_user(test_user.id)

    with pytest.raises(HTTPException) as exc_info:
        await get_current_user(api_key=None, user_id=test_user.id, db=db_session, api_key_service=api_key_service)

    assert exc_info.value.status_code == 403
    assert "неактивен" in exc_info.value.detail


async def test_get_current_user_with_api_key(db_session, test_user, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    # Create an API key for the workspace.
    _, plain_key = await api_key_service.create_api_key(test_user.workspace_id, "Test Key")

    user = await get_current_user(api_key=plain_key, user_id=None, db=db_session, api_key_service=api_key_service)

    assert user.id == test_user.id
    assert user.email == test_user.email


async def test_get_current_user_invalid_api_key(db_session, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    with pytest.raises(HTTPException) as exc_info:
        await get_current_user(api_key="invalid_key", user_id=None, db=db_session, api_key_service=api_key_service)

    assert exc_info.value.status_code == 401
    assert "Недействительный API-ключ" in exc_info.value.detail


async def test_get_current_user_from_token_valid(test_user):
    token = create_access_token(test_user.id)

    user = await get_current_user_from_token(token)

    assert user is not None
    assert user.id == test_user.id


async def test_get_current_user_from_token_invalid():
    user = await get_current_user_from_token("invalid_token")

    assert user is None


async def test_get_current_user_from_token_user_not_found():
    token = create_access_token(uuid4())

    user = await get_current_user_from_token(token)

    assert user is None


async def test_get_current_user_from_token_inactive_user(test_user, db_session):
    user_service = UserService(db_session)
    await user_service.deactivate_user(test_user.id)
    token = create_access_token(test_user.id)

    user = await get_current_user_from_token(token)

    assert user is None


async def test_get_current_user_from_token_propagates_db_error(test_user, monkeypatch):
    token = create_access_token(test_user.id)

    @asynccontextmanager
    async def mock_session_maker():
        raise RuntimeError("Database connection failed")
        yield

    monkeypatch.setattr("src.security.auth.db_context", mock_session_maker)

    with pytest.raises(RuntimeError, match="Database connection failed"):
        await get_current_user_from_token(token)


async def test_get_current_user_from_token_rejects_refresh(test_user):
    token = create_refresh_token(test_user.id, test_user.token_version)

    user = await get_current_user_from_token(token)

    assert user is None


async def test_authenticate_websocket_valid_token(test_user, mock_websocket):
    token = create_access_token(test_user.id)
    mock_websocket.scope = {"subprotocols": [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", "alloya.v1"]}

    user = await authenticate_websocket(mock_websocket)

    assert user is not None
    assert user.id == test_user.id


async def test_authenticate_websocket_no_token_subprotocol(mock_websocket):
    mock_websocket.scope = {"subprotocols": ["alloya.v1"]}

    user = await authenticate_websocket(mock_websocket)

    assert user is None


async def test_authenticate_websocket_invalid_token(mock_websocket):
    mock_websocket.scope = {"subprotocols": [f"{TOKEN_SUBPROTOCOL_PREFIX}invalid_jwt", "alloya.v1"]}

    user = await authenticate_websocket(mock_websocket)

    assert user is None


async def test_authenticate_websocket_empty_subprotocols(mock_websocket):
    mock_websocket.scope = {"subprotocols": []}

    user = await authenticate_websocket(mock_websocket)

    assert user is None


async def test_accept_websocket_echoes_non_token_protocol(mock_websocket):
    mock_websocket.scope = {"subprotocols": [f"{TOKEN_SUBPROTOCOL_PREFIX}some_jwt", "alloya.v1"]}

    await accept_websocket_with_protocol(mock_websocket)

    mock_websocket.accept.assert_awaited_once_with(subprotocol="alloya.v1")


async def test_accept_websocket_defaults_to_app_protocol(mock_websocket):
    mock_websocket.scope = {"subprotocols": [f"{TOKEN_SUBPROTOCOL_PREFIX}some_jwt"]}

    await accept_websocket_with_protocol(mock_websocket)

    mock_websocket.accept.assert_awaited_once_with(subprotocol="alloya.v1")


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
