from contextlib import contextmanager
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from src.enums.mcp import McpTransportEnum
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher, _mcp_prefix
from src.services.mcp_client import McpClientError


@dataclass
class _FakeConn:
    id: UUID
    server_url: str = "https://mcp.example.com/mcp"
    transport: McpTransportEnum = McpTransportEnum.STREAMABLE_HTTP
    encrypted_credentials: bytes = b"ct"
    encryption_key_version: int = 1


def _make_dispatcher(assistant_config_factory, **config_over) -> ToolDispatcher:
    config = assistant_config_factory(**config_over)
    ctx = ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="test")
    with patch("src.handlers.call_helpers.tool_dispatch.get_custom_tool_service") as mock_get:
        mock_get.return_value = MagicMock()
        d = ToolDispatcher(ctx=ctx)
    d.knowledge_checked = True  # skip the KB lookup (separate concern, hits the DB)
    d.has_knowledge = False
    return d


@contextmanager
def _patched_client(discover=None, call=None):
    client = MagicMock()
    client.discover_tools = discover or AsyncMock(return_value=[])
    client.call_tool = call or AsyncMock(return_value="")
    with (
        patch("src.handlers.call_helpers.tool_dispatch.get_mcp_client_service", return_value=client),
        patch("src.handlers.call_helpers.tool_dispatch.get_default_crypto") as crypto,
    ):
        crypto.return_value.decrypt_string.return_value = "tok"
        yield client


def _tools(*names):
    return [{"name": n, "description": f"desc {n}", "parameters": {}} for n in names]


async def test_build_tools_live_fetches_and_prefixes(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory)
    conn = _FakeConn(id=uuid4())
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client(discover=AsyncMock(return_value=_tools("echo", "lookup"))):
        tools = await d.build_tools("realtime")

    names = [t.get("name") for t in tools]
    prefix = _mcp_prefix(conn.id)
    assert f"{prefix}echo" in names
    assert f"{prefix}lookup" in names


async def test_build_tools_skips_unreachable_server(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory)
    conn = _FakeConn(id=uuid4())
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    # A dead/slow server must not block setup — its tools are simply absent.
    with _patched_client(discover=AsyncMock(side_effect=McpClientError("down"))):
        tools = await d.build_tools("realtime")

    assert not any((t.get("name") or "").startswith(_mcp_prefix(conn.id)) for t in tools)


async def test_execute_mcp_tool_routes_and_strips_prefix(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory)
    conn = _FakeConn(id=uuid4())
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    call = AsyncMock(return_value="OUTPUT")
    with _patched_client(call=call):
        out = await d.execute_mcp_tool(f"{_mcp_prefix(conn.id)}echo", {"x": 1})

    assert out == "OUTPUT"
    call.assert_awaited_once_with(conn.server_url, conn.transport, "tok", "echo", {"x": 1})


async def test_execute_mcp_tool_non_mcp_name_returns_none(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory)
    d._load_mcp_connections = AsyncMock(return_value=[_FakeConn(id=uuid4())])
    assert await d.execute_mcp_tool("get_weather", {}) is None  # falls through to custom tools


async def test_execute_mcp_tool_client_error_is_graceful(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory)
    conn = _FakeConn(id=uuid4())
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client(call=AsyncMock(side_effect=McpClientError("down"))):
        out = await d.execute_mcp_tool(f"{_mcp_prefix(conn.id)}echo", {})

    assert out is not None and "не удалось" in out.lower()


async def test_mcp_disabled_allowlist_yields_no_tools(assistant_config_factory):
    # enabled_mcp_connection_ids=[] means "deny all" — no fetch, no tools.
    d = _make_dispatcher(assistant_config_factory, enabled_mcp_connection_ids=[])
    assert await d._mcp_tool_definitions() == []
