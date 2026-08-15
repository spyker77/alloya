from sqlalchemy import select

import src.services.mcp as mcp_service_module
from src.infrastructure import db as db_module
from src.integrations.crypto import get_default_crypto
from src.models.mcp import McpConnection


class _FakeClient:
    def __init__(self, tools=None):
        self.tools = tools if tools is not None else [{"name": "t1", "description": "d", "parameters": {}}]

    async def discover_tools(self, server_url, transport, token, timeout=None):
        return self.tools


async def test_list_connections_requires_auth(test_client):
    resp = await test_client.get("/mcp/connections")
    assert resp.status_code == 401


async def test_create_and_list_and_delete(test_client, auth_headers, monkeypatch):
    monkeypatch.setattr(mcp_service_module, "get_mcp_client_service", lambda: _FakeClient())
    payload = {
        "display_name": "My server",
        "server_url": "https://mcp.example.com/mcp",
        "bearer_token": "secret",
    }
    created = await test_client.post("/mcp/connections", json=payload, headers=auth_headers)
    assert created.status_code == 201
    body = created.json()
    assert body["transport"] == "streamable_http"  # default
    assert "bearer_token" not in body and "encrypted_credentials" not in body
    conn_id = body["id"]

    listed = await test_client.get("/mcp/connections", headers=auth_headers)
    assert listed.status_code == 200
    assert any(c["id"] == conn_id for c in listed.json()["items"])

    deleted = await test_client.delete(f"/mcp/connections/{conn_id}", headers=auth_headers)
    assert deleted.status_code == 204


async def test_create_rejects_http_url_422(test_client, auth_headers):
    payload = {
        "display_name": "x",
        "server_url": "http://insecure.example.com/mcp",
        "bearer_token": "secret",
    }
    resp = await test_client.post("/mcp/connections", json=payload, headers=auth_headers)
    assert resp.status_code == 422  # schema validator rejects non-https


class _CountingClient(_FakeClient):
    def __init__(self):
        super().__init__()
        self.calls = 0

    async def discover_tools(self, server_url, transport, token, timeout=None):
        self.calls += 1
        return self.tools


async def _create(test_client, auth_headers, url="https://mcp.example.com/mcp"):
    resp = await test_client.post(
        "/mcp/connections",
        json={"display_name": "Server", "server_url": url, "bearer_token": "secret"},
        headers=auth_headers,
    )
    assert resp.status_code == 201
    return resp.json()["id"]


async def test_rename_alone_skips_revalidation_so_a_down_server_can_still_be_renamed(
    test_client,
    auth_headers,
    monkeypatch,
):
    client = _CountingClient()
    monkeypatch.setattr(mcp_service_module, "get_mcp_client_service", lambda: client)
    conn_id = await _create(test_client, auth_headers)
    before = client.calls

    resp = await test_client.patch(
        f"/mcp/connections/{conn_id}",
        json={"display_name": "Renamed"},
        headers=auth_headers,
    )

    assert resp.status_code == 200
    assert resp.json()["display_name"] == "Renamed"
    assert client.calls == before


async def test_changing_the_url_revalidates_and_persists(test_client, auth_headers, monkeypatch):
    client = _CountingClient()
    monkeypatch.setattr(mcp_service_module, "get_mcp_client_service", lambda: client)
    conn_id = await _create(test_client, auth_headers)
    before = client.calls

    resp = await test_client.patch(
        f"/mcp/connections/{conn_id}",
        json={"server_url": "https://mcp.example.com/other"},
        headers=auth_headers,
    )

    assert resp.status_code == 200
    assert resp.json()["server_url"] == "https://mcp.example.com/other"
    assert client.calls == before + 1


async def test_an_empty_token_keeps_the_stored_credentials(test_client, auth_headers, monkeypatch):
    monkeypatch.setattr(mcp_service_module, "get_mcp_client_service", lambda: _FakeClient())
    conn_id = await _create(test_client, auth_headers)

    resp = await test_client.patch(
        f"/mcp/connections/{conn_id}",
        json={"display_name": "Still secret"},
        headers=auth_headers,
    )
    assert resp.status_code == 200

    async with db_module.async_session_maker() as db:
        row = (await db.execute(select(McpConnection).where(McpConnection.id == conn_id))).scalar_one()
        headers = get_default_crypto().decrypt(row.encrypted_credentials, row.encryption_key_version)["headers"]
    assert headers["Authorization"] == "Bearer secret"


async def test_switching_auth_type_without_credentials_is_refused(test_client, auth_headers, monkeypatch):
    monkeypatch.setattr(mcp_service_module, "get_mcp_client_service", lambda: _FakeClient())
    conn_id = await _create(test_client, auth_headers)

    resp = await test_client.patch(
        f"/mcp/connections/{conn_id}",
        json={"auth_type": "custom_headers"},
        headers=auth_headers,
    )

    assert resp.status_code == 400


async def test_updating_to_a_sibling_url_conflicts(test_client, auth_headers, monkeypatch):
    monkeypatch.setattr(mcp_service_module, "get_mcp_client_service", lambda: _FakeClient())
    first = await _create(test_client, auth_headers, url="https://mcp.example.com/a")
    await _create(test_client, auth_headers, url="https://mcp.example.com/b")

    resp = await test_client.patch(
        f"/mcp/connections/{first}",
        json={"server_url": "https://mcp.example.com/b"},
        headers=auth_headers,
    )

    assert resp.status_code == 409
