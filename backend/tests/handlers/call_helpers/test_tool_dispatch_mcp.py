import asyncio
from contextlib import contextmanager
from dataclasses import dataclass, field
from unittest.mock import ANY, AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.handlers.call_helpers.readback import ReadbackEvidence, ReadbackSpeech
from src.handlers.call_helpers.tool_dispatch import (
    MCP_UNREACHABLE_MESSAGE,
    ToolContext,
    ToolDispatcher,
    _mcp_prefix,
)
from src.services.mcp_client import McpClientError, McpToolExecutionError, McpToolResult

DISPATCH_MODULE = "src.handlers.call_helpers.tool_dispatch"


@dataclass
class _FakeConn:
    id: UUID
    workspace_id: UUID = field(default_factory=uuid4)
    display_name: str = "Test MCP"
    server_url: str = "https://mcp.example.com/mcp"
    transport: McpTransportEnum = McpTransportEnum.STREAMABLE_HTTP
    encrypted_credentials: bytes = b"ct"
    encryption_key_version: int = 1
    auth_type: McpAuthTypeEnum = McpAuthTypeEnum.NONE


def _make_dispatcher(assistant_config_factory, **config_over) -> ToolDispatcher:
    config = assistant_config_factory(**config_over)
    ctx = ToolContext(caller_direction=None, assistant_config=config, assistant_id=uuid4(), session_id="test")
    d = ToolDispatcher(ctx=ctx)
    d.knowledge_checked = True
    d.has_knowledge = False
    d._integration_tool_definitions = AsyncMock(return_value=[])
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
    arguments = {
        "echo": {"x": {"type": "integer"}},
        "lookup": {},
        "book": {"a": {"type": "integer"}},
        "create_deal": {"title": {"type": "string"}},
        "search": {"q": {"type": "string"}},
    }
    return [
        {
            "name": name,
            "description": f"desc {name}",
            "parameters": {
                "type": "object",
                "properties": arguments[name],
                "required": [] if name == "echo" else list(arguments[name]),
                "additionalProperties": False,
            },
            "annotations": {"read_only": name in {"echo", "lookup", "search"}},
        }
        for name in names
    ]


async def _offer(d, client, *names):
    client.discover_tools.return_value = _tools(*names)
    with (
        patch.object(d, "check_knowledge", AsyncMock(return_value=False)),
        patch.object(d, "_integration_tool_definitions", AsyncMock(return_value=[])),
    ):
        return await d.build_tools()


async def test_build_tools_live_fetches_and_prefixes(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory)
    conn = _FakeConn(id=uuid4())
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client(discover=AsyncMock(return_value=_tools("echo", "lookup"))):
        tools = await d.build_tools()

    names = [t.get("name") for t in tools]
    prefix = _mcp_prefix(conn.id)
    assert f"{prefix}echo" in names
    assert f"{prefix}lookup" in names


async def test_build_tools_skips_unreachable_server(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory)
    conn = _FakeConn(id=uuid4())
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client(discover=AsyncMock(side_effect=McpClientError("down"))):
        tools = await d.build_tools()

    assert not any((t.get("name") or "").startswith(_mcp_prefix(conn.id)) for t in tools)


async def test_execute_mcp_tool_routes_and_strips_prefix(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory)
    conn = _FakeConn(id=uuid4())
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    call = AsyncMock(return_value=McpToolResult("OUTPUT", False))
    with _patched_client(call=call) as client:
        await _offer(d, client, "echo")
        out = await d.execute_mcp_tool(
            f"{_mcp_prefix(conn.id)}echo",
            {"x": 1},
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )

    assert out.text == "OUTPUT"
    call.assert_awaited_once_with(conn.server_url, conn.transport, {}, "echo", {"x": 1}, ANY, False)
    assert call.await_args.args[5]() is True


async def test_execute_mcp_tool_non_mcp_name_returns_none(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory)
    d._load_mcp_connections = AsyncMock(return_value=[_FakeConn(id=uuid4())])
    assert (
        await d.execute_mcp_tool(
            "get_weather",
            {},
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
        is None
    )


async def test_execute_mcp_tool_client_error_is_graceful(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory)
    conn = _FakeConn(id=uuid4())
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client(call=AsyncMock(side_effect=McpClientError("down"))) as client:
        await _offer(d, client, "echo")
        out = await d.execute_mcp_tool(
            f"{_mcp_prefix(conn.id)}echo",
            {},
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )

    assert out is not None and out.text == MCP_UNREACHABLE_MESSAGE


async def test_mcp_disabled_allowlist_yields_no_tools(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory, enabled_mcp_connection_ids=[])
    assert await d._mcp_tool_definitions() == []


def _write_dispatcher(assistant_config_factory, tool_name: str, test_mode: bool = False) -> ToolDispatcher:
    config = assistant_config_factory()
    ctx = ToolContext(
        caller_direction=None,
        assistant_config=config,
        assistant_id=uuid4(),
        session_id="test",
        test_mode=test_mode,
    )
    d = ToolDispatcher(ctx=ctx)
    d.knowledge_checked = True
    d.has_knowledge = False
    return d


async def test_an_unmatched_prefix_does_not_strand_the_write_reservation(assistant_config_factory):
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}book"
    d = _write_dispatcher(assistant_config_factory, name)
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client() as client:
        await _offer(d, client, "book")
        d._load_mcp_connections.reset_mock()
        d._load_mcp_connections.return_value = []
        assert (
            await d.execute_mcp_tool(
                name,
                {"a": 1},
                d.generation,
                lambda: True,
                readback=lambda: ReadbackEvidence(None, ()),
            )
            is None
        )
        assert (
            await asyncio.wait_for(
                d.execute_mcp_tool(
                    name,
                    {"a": 1},
                    d.generation,
                    lambda: True,
                    readback=lambda: ReadbackEvidence(None, ()),
                ),
                timeout=2.0,
            )
            is None
        )

    assert d.ledger.writes == 0
    assert d.ledger.pending == {}
    assert d._load_mcp_connections.await_count == 2
    client.call_tool.assert_not_awaited()


async def test_a_connection_lookup_failure_does_not_strand_the_write_reservation(assistant_config_factory):
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}book"
    d = _write_dispatcher(assistant_config_factory, name)
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client() as client:
        await _offer(d, client, "book")
        d._load_mcp_connections.reset_mock()
        d._load_mcp_connections.side_effect = RuntimeError("db unreachable")
        assert (
            await d.execute_mcp_tool(
                name,
                {"a": 1},
                d.generation,
                lambda: True,
                readback=lambda: ReadbackEvidence(None, ()),
            )
            is None
        )
        assert (
            await asyncio.wait_for(
                d.execute_mcp_tool(
                    name,
                    {"a": 1},
                    d.generation,
                    lambda: True,
                    readback=lambda: ReadbackEvidence(None, ()),
                ),
                timeout=2.0,
            )
            is None
        )

    assert d.ledger.writes == 0
    assert d.ledger.pending == {}
    assert d._load_mcp_connections.await_count == 2
    client.call_tool.assert_not_awaited()


async def test_a_playground_call_does_not_fire_an_mcp_write(assistant_config_factory):
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}create_deal"
    d = _write_dispatcher(assistant_config_factory, name, test_mode=True)
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client() as client:
        await _offer(d, client, "create_deal")
        out = await d.execute_mcp_tool(
            name,
            {"title": "Сделка"},
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )

    client.call_tool.assert_not_awaited()
    assert out is not None and "тестовый" in out.text.lower()
    assert out.action_blocked is True
    assert d.ledger.writes == 0


async def test_a_playground_mcp_read_still_runs(assistant_config_factory):
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}search"
    d = _write_dispatcher(assistant_config_factory, name, test_mode=True)
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client(call=AsyncMock(return_value=McpToolResult("нашёл", False))) as client:
        await _offer(d, client, "search")
        out = await d.execute_mcp_tool(
            name,
            {"q": "x"},
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )

    client.call_tool.assert_awaited_once()
    assert out.text == "нашёл"


async def test_a_failed_mcp_write_is_not_offered_for_retry(assistant_config_factory):
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}book"
    d = _write_dispatcher(assistant_config_factory, name)
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client(call=AsyncMock(side_effect=McpToolExecutionError("timed out after call_tool"))) as client:
        await _offer(d, client, "book")
        first = await d.execute_mcp_tool(
            name,
            {"a": 1},
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
        second = await d.execute_mcp_tool(
            name,
            {"a": 1},
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )

    assert client.call_tool.await_count == 1
    assert first.text == second.text
    assert first.status is second.status is IntegrationOutcomeStatusEnum.UNKNOWN
    assert d.ledger.writes == 1


async def test_mcp_write_retries_wait_for_readback_without_spending_or_resending(assistant_config_factory):
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}book"
    d = _write_dispatcher(assistant_config_factory, name)
    d._load_mcp_connections = AsyncMock(return_value=[conn])
    [tool] = _tools("book")
    tool["parameters"] = {
        "type": "object",
        "properties": {"phone": {"type": "string"}},
        "required": ["phone"],
        "additionalProperties": False,
    }
    arguments = {"phone": "+70001234567"}
    with _patched_client(discover=AsyncMock(return_value=[tool])) as client:
        await d.build_tools()
        for _ in range(3):
            refused = await d.execute_mcp_tool(
                name,
                arguments,
                d.generation,
                lambda: True,
                readback=lambda: ReadbackEvidence(None, ()),
            )
            assert refused.status is IntegrationOutcomeStatusEnum.READBACK_REQUIRED
            client.call_tool.assert_not_awaited()
            assert d.ledger.writes == 0
        completed = await d.execute_mcp_tool(
            name,
            arguments,
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(2.0, (ReadbackSpeech("Номер +70001234567, всё верно?", 1.0),)),
        )
        replayed = await d.execute_mcp_tool(
            name,
            arguments,
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
    assert completed == replayed
    assert completed.status is IntegrationOutcomeStatusEnum.ACCEPTED
    assert d.ledger.writes == 1
    client.call_tool.assert_awaited_once()


async def test_a_failed_mcp_read_may_still_be_retried(assistant_config_factory):
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}search"
    d = _write_dispatcher(assistant_config_factory, name)
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client(call=AsyncMock(side_effect=McpClientError("down"))) as client:
        await _offer(d, client, "search")
        await d.execute_mcp_tool(
            name,
            {"q": "x"},
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
        await d.execute_mcp_tool(
            name,
            {"q": "x"},
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )

    assert client.call_tool.await_count == 2


async def test_an_mcp_write_error_does_not_prove_rollback_or_authorize_a_duplicate(assistant_config_factory):
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}create_deal"
    d = _write_dispatcher(assistant_config_factory, name)
    d._load_mcp_connections = AsyncMock(return_value=[conn])
    failed = McpToolResult("Инструмент вернул ошибку: slot taken", True)

    with _patched_client(call=AsyncMock(return_value=failed)) as client:
        await _offer(d, client, "create_deal")
        first = await d.execute_mcp_tool(
            name,
            {"title": "Сделка"},
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
        await d.execute_mcp_tool(
            name,
            {"title": "Сделка"},
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )

    assert "ошибку" in first.text
    assert first.status is IntegrationOutcomeStatusEnum.UNKNOWN
    assert d.ledger.writes == 1
    assert client.call_tool.await_count == 1


async def test_build_tools_revokes_a_tool_absent_from_the_current_catalogue(assistant_config_factory):
    d = _make_dispatcher(assistant_config_factory)
    conn = _FakeConn(id=uuid4())
    name = f"{_mcp_prefix(conn.id)}book"
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client() as client:
        await _offer(d, client, "book")
        assert name in d.offered_tools and name in d.write_tools
        d._load_mcp_connections.return_value = []
        await d.build_tools()
        outcome = await d.execute_mcp_tool(
            name,
            {"a": 1},
            d.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )

    assert outcome is None
    assert name not in d.offered_tools
    client.call_tool.assert_not_awaited()


async def test_discovery_runs_once_per_call_not_once_per_session_update(assistant_config_factory):
    ctx = ToolContext(
        caller_direction=None,
        assistant_config=assistant_config_factory(),
        assistant_id=uuid4(),
        session_id="s",
    )
    d = ToolDispatcher(ctx=ctx)
    conn = _FakeConn(id=uuid4(), server_url="https://mcp.example/sse", transport=McpTransportEnum.SSE)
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
    ctx = ToolContext(
        caller_direction=None,
        assistant_config=assistant_config_factory(),
        assistant_id=uuid4(),
        session_id="s",
    )
    d = ToolDispatcher(ctx=ctx)
    conn = _FakeConn(id=uuid4(), server_url="https://mcp.example/sse", transport=McpTransportEnum.SSE)
    tools = [{"name": "search", "annotations": {"read_only": True}}]

    with (
        patch(f"{DISPATCH_MODULE}.get_mcp_client_service") as svc,
        patch(f"{DISPATCH_MODULE}.connection_auth_headers", return_value={}),
    ):
        svc.return_value.discover_tools = AsyncMock(return_value=tools)
        await d._discover_mcp_tools(conn)
        svc.return_value.discover_tools = AsyncMock(side_effect=TimeoutError("server hiccup"))
        after_blip = await d._discover_mcp_tools(conn)

    assert after_blip == tools


async def test_a_server_that_never_answered_is_retried_on_the_next_update(assistant_config_factory):
    ctx = ToolContext(
        caller_direction=None,
        assistant_config=assistant_config_factory(),
        assistant_id=uuid4(),
        session_id="s",
    )
    d = ToolDispatcher(ctx=ctx)
    conn = _FakeConn(id=uuid4(), server_url="https://mcp.example/sse", transport=McpTransportEnum.SSE)
    tools = [{"name": "search", "annotations": {"read_only": True}}]

    with (
        patch(f"{DISPATCH_MODULE}.get_mcp_client_service") as svc,
        patch(f"{DISPATCH_MODULE}.connection_auth_headers", return_value={}),
    ):
        svc.return_value.discover_tools = AsyncMock(side_effect=TimeoutError("cold start"))
        assert await d._discover_mcp_tools(conn) is None
        svc.return_value.discover_tools = AsyncMock(return_value=tools)
        assert await d._discover_mcp_tools(conn) == tools


async def test_a_decrypt_failure_does_not_wedge_the_rest_of_the_call(assistant_config_factory):
    ctx = ToolContext(
        caller_direction=None,
        assistant_config=assistant_config_factory(),
        assistant_id=uuid4(),
        session_id="s",
    )
    d = ToolDispatcher(ctx=ctx)
    conn = _FakeConn(id=uuid4(), server_url="https://mcp.example/sse", transport=McpTransportEnum.SSE)
    tool = f"{_mcp_prefix(conn.id)}book"
    d._load_mcp_connections = AsyncMock(return_value=[conn])

    with _patched_client() as client:
        with patch(f"{DISPATCH_MODULE}.connection_auth_headers", return_value={}):
            await _offer(d, client, "book")
        with patch(f"{DISPATCH_MODULE}.connection_auth_headers", side_effect=RuntimeError("key rotated")) as auth:
            first = await d.execute_mcp_tool(
                tool,
                {"a": 1},
                d.generation,
                lambda: True,
                readback=lambda: ReadbackEvidence(None, ()),
            )
            second = await asyncio.wait_for(
                d.execute_mcp_tool(
                    tool,
                    {"a": 1},
                    d.generation,
                    lambda: True,
                    readback=lambda: ReadbackEvidence(None, ()),
                ),
                timeout=2,
            )

    assert MCP_UNREACHABLE_MESSAGE in first.text
    assert second is not None
    assert auth.call_count == 2
    client.call_tool.assert_not_awaited()
    assert d.ledger.pending == {}
    assert d.ledger.writes == 0
