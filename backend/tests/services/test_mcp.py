from uuid import uuid4

import pytest
from fastapi import HTTPException

from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.schemas.mcp import McpConnectionCreateRequest
from src.services.mcp import McpService
from src.services.mcp_client import McpClientError, McpUrlNotAllowedError


class _FakeClient:
    def __init__(self, tools=None, error=None):
        self.tools = tools if tools is not None else [{"name": "t1", "description": "d", "parameters": {}}]
        self.error = error

    async def discover_tools(self, server_url, transport, token, timeout=None):
        if self.error:
            raise self.error
        return self.tools


def _payload(**over) -> McpConnectionCreateRequest:
    data = {
        "display_name": "My server",
        "server_url": "https://mcp.example.com/mcp",
        "bearer_token": "secret-token",
    }
    data.update(over)
    return McpConnectionCreateRequest(**data)


async def test_create_validates_and_stores_encrypted_token(db_session, test_user):
    svc = McpService(db_session, client=_FakeClient())

    conn = await svc.create_connection(test_user.workspace_id, _payload())

    assert conn.id is not None
    assert conn.auth_type == McpAuthTypeEnum.BEARER
    assert conn.encrypted_credentials != b"secret-token"
    assert svc.decrypt_token(conn) == "secret-token"  # round-trips


async def test_create_sse_transport(db_session, test_user):
    svc = McpService(db_session, client=_FakeClient())
    conn = await svc.create_connection(
        test_user.workspace_id,
        _payload(transport=McpTransportEnum.SSE, server_url="https://legacy.example.com/sse"),
    )
    assert conn.transport == McpTransportEnum.SSE


async def test_create_client_error_502_no_row(db_session, test_user):
    svc = McpService(db_session, client=_FakeClient(error=McpClientError("boom")))
    with pytest.raises(HTTPException) as exc:
        await svc.create_connection(test_user.workspace_id, _payload())
    assert exc.value.status_code == 502
    assert await svc.list_connections(test_user.workspace_id) == []  # validation failed → nothing stored


async def test_create_url_not_allowed_400(db_session, test_user):
    svc = McpService(db_session, client=_FakeClient(error=McpUrlNotAllowedError("private")))
    with pytest.raises(HTTPException) as exc:
        await svc.create_connection(test_user.workspace_id, _payload())
    assert exc.value.status_code == 400


async def test_duplicate_connection_409(db_session, test_user):
    svc = McpService(db_session, client=_FakeClient())
    await svc.create_connection(test_user.workspace_id, _payload())
    with pytest.raises(HTTPException) as exc:
        await svc.create_connection(test_user.workspace_id, _payload())
    assert exc.value.status_code == 409


async def test_get_connection_404(db_session, test_user):
    svc = McpService(db_session, client=_FakeClient())
    with pytest.raises(HTTPException) as exc:
        await svc.get_connection(test_user.workspace_id, uuid4())
    assert exc.value.status_code == 404


async def test_delete_connection(db_session, test_user):
    svc = McpService(db_session, client=_FakeClient())
    conn = await svc.create_connection(test_user.workspace_id, _payload())

    await svc.delete_connection(test_user.workspace_id, conn.id)

    assert await svc.list_connections(test_user.workspace_id) == []
