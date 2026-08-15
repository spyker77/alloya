from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import select

from src.models.mcp import McpConnection
from src.services.mcp import McpService

VALIDATE = "src.services.mcp.McpService._validate"


async def test_a_connection_can_be_switched_to_no_authorization(test_client, auth_headers):
    with patch(VALIDATE, new_callable=AsyncMock):
        created = await test_client.post(
            "/mcp/connections",
            json={
                "display_name": "Публичный сервер",
                "server_url": f"https://mcp.example.com/{uuid4()}",
                "transport": "streamable_http",
                "auth_type": "bearer",
                "bearer_token": "secret-token",
            },
            headers=auth_headers,
        )
        assert created.status_code == 201
        connection_id = created.json()["id"]

        switched = await test_client.patch(
            f"/mcp/connections/{connection_id}",
            json={"auth_type": "none"},
            headers=auth_headers,
        )

    assert switched.status_code == 200
    assert switched.json()["auth_type"] == "none"


async def test_switching_to_no_authorization_forgets_the_old_token(test_client, auth_headers, db_session):
    with patch(VALIDATE, new_callable=AsyncMock):
        created = await test_client.post(
            "/mcp/connections",
            json={
                "display_name": "Был с токеном",
                "server_url": f"https://mcp.example.com/{uuid4()}",
                "transport": "streamable_http",
                "auth_type": "bearer",
                "bearer_token": "secret-token",
            },
            headers=auth_headers,
        )
        connection_id = created.json()["id"]

        await test_client.patch(f"/mcp/connections/{connection_id}", json={"auth_type": "none"}, headers=auth_headers)

    row = (await db_session.execute(select(McpConnection).where(McpConnection.id == connection_id))).scalar_one()
    await db_session.refresh(row)
    stored = McpService(db_session).auth_headers(row)

    assert stored == {}


async def test_switching_to_bearer_still_demands_a_token(test_client, auth_headers):
    with patch(VALIDATE, new_callable=AsyncMock):
        created = await test_client.post(
            "/mcp/connections",
            json={
                "display_name": "Публичный",
                "server_url": f"https://mcp.example.com/{uuid4()}",
                "transport": "streamable_http",
                "auth_type": "none",
            },
            headers=auth_headers,
        )
        connection_id = created.json()["id"]

        response = await test_client.patch(
            f"/mcp/connections/{connection_id}",
            json={"auth_type": "bearer"},
            headers=auth_headers,
        )

    assert response.status_code == 400
    assert response.json()["error"]["message"] == "mcp_credentials_required"
