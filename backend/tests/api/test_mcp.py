import src.services.mcp as mcp_service_module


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
