import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher, _mcp_prefix
from src.services.mcp_client import McpClientError, McpToolResult

DISPATCH_MODULE = "src.handlers.call_helpers.tool_dispatch"


@dataclass
class _FakeConn:
    id: UUID
    server_url: str = "https://mcp.example.com/mcp"
    transport: McpTransportEnum = McpTransportEnum.STREAMABLE_HTTP
    encrypted_credentials: bytes = b"ct"
    encryption_key_version: int = 1
    auth_type: McpAuthTypeEnum = McpAuthTypeEnum.NONE


def _make_dispatcher(assistant_config_factory, **config_over) -> ToolDispatcher:
    config = assistant_config_factory(**config_over)
    ctx = ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="test")
    d = ToolDispatcher(ctx=ctx, transcript=[])
    d.knowledge_checked = True  # skip the KB lookup (separate concern, hits the DB)
    d.has_knowledge = False
    return d


@contextmanager
def _patched_client(discover=None, call=None):
    client = MagicMock()
    client.discover_tools = discover or AsyncMock(return_value=[])
    client.call_tool = call or AsyncMock(return_value=McpToolResult("", False))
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

    call = AsyncMock(return_value=McpToolResult("OUTPUT", False))
    with _patched_client(call=call):
        out = await d.execute_mcp_tool(f"{_mcp_prefix(conn.id)}echo", {"x": 1})

    assert out.text == "OUTPUT"
    call.assert_awaited_once_with(conn.server_url, conn.transport, {}, "echo", {"x": 1})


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

    assert out is not None and "не удалось" in out.text.lower()


async def test_mcp_disabled_allowlist_yields_no_tools(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory, enabled_mcp_connection_ids=[])
    assert await d._mcp_tool_definitions() == []


def _write_dispatcher(assistant_config_factory, tool_name: str, test_mode: bool = False) -> ToolDispatcher:
    config = assistant_config_factory()
    ctx = ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="test", test_mode=test_mode)
    d = ToolDispatcher(ctx=ctx, transcript=[])
    d.knowledge_checked = True
    d.has_knowledge = False
    d.write_tools = frozenset({tool_name})  # unannotated MCP tools land here by default
    return d


async def test_an_unmatched_prefix_does_not_strand_the_write_reservation(assistant_config_factory):
    name = f"{_mcp_prefix(uuid4())}book"
    d = _write_dispatcher(assistant_config_factory, name)
    d._load_mcp_connections = AsyncMock(return_value=[])

    with _patched_client():
        assert await d.execute_mcp_tool(name, {"a": 1}) is None
        assert await asyncio.wait_for(d.execute_mcp_tool(name, {"a": 1}), timeout=2.0) is None

    assert d.ledger.writes == 0
    assert d.ledger.pending == {}


async def test_a_connection_lookup_failure_does_not_strand_the_write_reservation(assistant_config_factory):
    name = f"{_mcp_prefix(uuid4())}book"
    d = _write_dispatcher(assistant_config_factory, name)
    d._load_mcp_connections = AsyncMock(side_effect=RuntimeError("db unreachable"))

    with _patched_client():
        assert await d.execute_mcp_tool(name, {"a": 1}) is None
        assert await asyncio.wait_for(d.execute_mcp_tool(name, {"a": 1}), timeout=2.0) is None

    assert d.ledger.writes == 0
    assert d.ledger.pending == {}


async def test_a_playground_call_does_not_fire_an_mcp_write(assistant_config_factory):
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}create_deal"
    d = _write_dispatcher(assistant_config_factory, name, test_mode=True)
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client() as client:
        out = await d.execute_mcp_tool(name, {"title": "Сделка"})

    client.call_tool.assert_not_awaited()
    assert out is not None and "тестовый" in out.text.lower()
    assert out.action_blocked is True
    assert d.ledger.writes == 0


async def test_a_playground_mcp_read_still_runs(assistant_config_factory):
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}search"
    d = _write_dispatcher(assistant_config_factory, name, test_mode=True)
    d.write_tools = frozenset()  # an annotated read-only tool
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client(call=AsyncMock(return_value=McpToolResult("нашёл", False))) as client:
        out = await d.execute_mcp_tool(name, {"q": "x"})

    client.call_tool.assert_awaited_once()
    assert out.text == "нашёл"


async def test_a_failed_mcp_write_is_not_offered_for_retry(assistant_config_factory):
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}book"
    d = _write_dispatcher(assistant_config_factory, name)
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client(call=AsyncMock(side_effect=McpClientError("timed out"))) as client:
        first = await d.execute_mcp_tool(name, {"a": 1})
        second = await d.execute_mcp_tool(name, {"a": 1})

    assert client.call_tool.await_count == 1, "asked the vendor twice for a write that may have landed"
    assert first.text == second.text
    assert first.action_blocked and second.action_blocked, (
        "a repeat of a write whose outcome is unknown was replayed as a success — the turn after it is "
        "unconstrained and the assistant can tell the caller it landed"
    )
    assert d.ledger.writes == 1  # the budget is NOT refunded — we do not know that nothing happened


async def test_a_failed_mcp_read_may_still_be_retried(assistant_config_factory):
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}search"
    d = _write_dispatcher(assistant_config_factory, name)
    d.write_tools = frozenset()
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client(call=AsyncMock(side_effect=McpClientError("down"))) as client:
        await d.execute_mcp_tool(name, {"q": "x"})
        await d.execute_mcp_tool(name, {"q": "x"})

    assert client.call_tool.await_count == 2  # nothing was written, so trying again is free


async def test_an_mcp_tool_that_reports_its_own_failure_is_not_settled_as_a_write(assistant_config_factory):
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}create_deal"
    d = _write_dispatcher(assistant_config_factory, name)
    d._load_mcp_connections = AsyncMock(return_value=[conn])
    failed = McpToolResult("Инструмент вернул ошибку: slot taken", True)

    with _patched_client(call=AsyncMock(return_value=failed)) as client:
        first = await d.execute_mcp_tool(name, {"a": 1})
        await d.execute_mcp_tool(name, {"a": 1})

    assert "ошибку" in first.text
    assert d.ledger.writes == 0  # budget refunded — nothing was written
    assert client.call_tool.await_count == 2  # and the model may try again


async def test_build_tools_never_downgrades_a_previous_write_classification(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory)
    d.write_tools = frozenset({"yclients_book_appointment"})
    d._load_mcp_connections = AsyncMock(return_value=[])

    with _patched_client():
        await d.build_tools("realtime")

    assert "yclients_book_appointment" in d.write_tools


async def test_discovery_runs_once_per_call_not_once_per_session_update(assistant_config_factory):
    ctx = ToolContext(assistant_config=assistant_config_factory(), assistant_id=uuid4(), session_id="s")
    d = ToolDispatcher(ctx=ctx, transcript=[])
    conn = SimpleNamespace(id=uuid4(), server_url="https://mcp.example/sse", transport="sse")
    probe = AsyncMock(return_value=[{"name": "search", "annotations": {"read_only": True}}])

    with (
        patch(f"{DISPATCH_MODULE}.get_mcp_client_service") as svc,
        patch(f"{DISPATCH_MODULE}.connection_auth_headers", return_value={}),
    ):
        svc.return_value.discover_tools = probe
        first = await d._discover_mcp_tools(conn)
        second = await d._discover_mcp_tools(conn)

    assert probe.await_count == 1
    assert first == second


async def test_a_discovery_blip_does_not_disarm_mcp_for_the_rest_of_the_call(assistant_config_factory):
    ctx = ToolContext(assistant_config=assistant_config_factory(), assistant_id=uuid4(), session_id="s")
    d = ToolDispatcher(ctx=ctx, transcript=[])
    conn = SimpleNamespace(id=uuid4(), server_url="https://mcp.example/sse", transport="sse")
    tools = [{"name": "search", "annotations": {"read_only": True}}]

    with (
        patch(f"{DISPATCH_MODULE}.get_mcp_client_service") as svc,
        patch(f"{DISPATCH_MODULE}.connection_auth_headers", return_value={}),
    ):
        svc.return_value.discover_tools = AsyncMock(return_value=tools)
        await d._discover_mcp_tools(conn)
        svc.return_value.discover_tools = AsyncMock(side_effect=TimeoutError("server hiccup"))
        after_blip = await d._discover_mcp_tools(conn)

    assert after_blip == tools, "one blip removed the customer's MCP tools for the rest of the call"


async def test_a_server_that_never_answered_is_retried_on_the_next_update(assistant_config_factory):
    ctx = ToolContext(assistant_config=assistant_config_factory(), assistant_id=uuid4(), session_id="s")
    d = ToolDispatcher(ctx=ctx, transcript=[])
    conn = SimpleNamespace(id=uuid4(), server_url="https://mcp.example/sse", transport="sse")
    tools = [{"name": "search", "annotations": {"read_only": True}}]

    with (
        patch(f"{DISPATCH_MODULE}.get_mcp_client_service") as svc,
        patch(f"{DISPATCH_MODULE}.connection_auth_headers", return_value={}),
    ):
        svc.return_value.discover_tools = AsyncMock(side_effect=TimeoutError("cold start"))
        assert await d._discover_mcp_tools(conn) == []
        svc.return_value.discover_tools = AsyncMock(return_value=tools)
        assert await d._discover_mcp_tools(conn) == tools


async def test_a_decrypt_failure_does_not_wedge_the_rest_of_the_call(assistant_config_factory):
    ctx = ToolContext(assistant_config=assistant_config_factory(), assistant_id=uuid4(), session_id="s")
    d = ToolDispatcher(ctx=ctx, transcript=[])
    conn = SimpleNamespace(id=uuid4(), server_url="https://mcp.example/sse", transport="sse")
    tool = f"{_mcp_prefix(conn.id)}book"
    d.write_tools = frozenset({tool})

    with (
        patch.object(ToolDispatcher, "_load_mcp_connections", AsyncMock(return_value=[conn])),
        patch(f"{DISPATCH_MODULE}.connection_auth_headers", side_effect=RuntimeError("key rotated")),
    ):
        first = await d.execute_mcp_tool(tool, {"n": 1})
        second = await asyncio.wait_for(d.execute_mcp_tool(tool, {"n": 1}), timeout=2)

    assert "Не удалось" in first.text
    assert second is not None, "the retry hung on a reservation nobody released"
