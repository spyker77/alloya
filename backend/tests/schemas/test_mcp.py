from datetime import datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.schemas.mcp import McpConnectionCreateRequest, McpConnectionResponse


def test_create_request_requires_https():
    with pytest.raises(ValidationError):
        McpConnectionCreateRequest(
            display_name="My server",
            server_url="http://insecure.example.com/mcp",
            bearer_token="tok",
        )


def test_create_request_accepts_https_and_defaults_transport():
    req = McpConnectionCreateRequest(
        display_name="My server",
        server_url="https://mcp.example.com/mcp",
        bearer_token="tok",
    )
    assert req.server_url.startswith("https://")
    assert req.transport == McpTransportEnum.STREAMABLE_HTTP


def test_response_does_not_leak_secrets():
    resp = McpConnectionResponse(
        id=uuid4(),
        workspace_id=uuid4(),
        display_name="My server",
        server_url="https://mcp.example.com/mcp",
        transport=McpTransportEnum.STREAMABLE_HTTP,
        auth_type=McpAuthTypeEnum.BEARER,
        created_at=datetime.now().astimezone(),
        updated_at=datetime.now().astimezone(),
    )
    dumped = resp.model_dump()
    assert "bearer_token" not in dumped
    assert "encrypted_credentials" not in dumped
