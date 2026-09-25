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

    async def discover_tools(self, server_url, transport, headers, timeout=None):
        self.seen_headers = headers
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
    assert svc.auth_headers(conn) == {"Authorization": "Bearer secret-token"}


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
    assert await svc.list_connections(test_user.workspace_id) == []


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


async def test_custom_headers_are_sent_and_round_trip(db_session, test_user):
    client = _FakeClient()
    svc = McpService(db_session, client=client)

    conn = await svc.create_connection(
        test_user.workspace_id,
        _payload(
            bearer_token=None,
            auth_type=McpAuthTypeEnum.CUSTOM_HEADERS,
            headers={"X-Auth-Token": "amo-token", "X-Account-Name": "acme"},
        ),
    )

    assert conn.auth_type == McpAuthTypeEnum.CUSTOM_HEADERS
    assert client.seen_headers == {"X-Auth-Token": "amo-token", "X-Account-Name": "acme"}
    assert svc.auth_headers(conn) == {"X-Auth-Token": "amo-token", "X-Account-Name": "acme"}
    assert b"amo-token" not in conn.encrypted_credentials


async def test_auth_type_none_sends_no_credential(db_session, test_user):
    client = _FakeClient()
    svc = McpService(db_session, client=client)

    conn = await svc.create_connection(
        test_user.workspace_id,
        _payload(bearer_token=None, auth_type=McpAuthTypeEnum.NONE),
    )

    assert client.seen_headers == {}
    assert svc.auth_headers(conn) == {}


async def test_bearer_without_a_token_is_rejected(db_session, test_user):
    svc = McpService(db_session, client=_FakeClient())
    with pytest.raises(HTTPException) as exc:
        await svc.create_connection(test_user.workspace_id, _payload(bearer_token=None))
    assert exc.value.detail == "mcp_bearer_token_required"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Host": "evil.example.com"},
        {"Content-Length": "0"},
        {"X Bad Name": "v"},
        {"X-Auth": "line-one\r\nX-Injected: 1"},
        {"X-Auth": ""},
    ],
    ids=[
        "no-headers",
        "host-is-transport-owned",
        "content-length-is-transport-owned",
        "invalid-header-name",
        "header-splitting",
        "empty-value",
    ],
)
async def test_custom_headers_are_validated(db_session, test_user, headers):
    svc = McpService(db_session, client=_FakeClient())
    with pytest.raises(HTTPException) as exc:
        await svc.create_connection(
            test_user.workspace_id,
            _payload(bearer_token=None, auth_type=McpAuthTypeEnum.CUSTOM_HEADERS, headers=headers),
        )
    assert exc.value.status_code == 400
    assert str(exc.value.detail).startswith("mcp_invalid_header")


async def test_oauth2_is_refused_until_it_is_built(db_session, test_user):
    svc = McpService(db_session, client=_FakeClient())
    with pytest.raises(HTTPException) as exc:
        await svc.create_connection(
            test_user.workspace_id,
            _payload(bearer_token=None, auth_type=McpAuthTypeEnum.OAUTH2),
        )
    assert exc.value.detail == "mcp_auth_type_unsupported"
