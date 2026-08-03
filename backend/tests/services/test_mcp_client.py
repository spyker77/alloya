import socket
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass

import pytest
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations

from src.enums.mcp import McpTransportEnum
from src.services import mcp_client as mc
from src.services.mcp_client import McpClientService


def _FakeAnnotations(**kwargs) -> ToolAnnotations:
    return ToolAnnotations(**kwargs)


def _FakeTool(name: str, description: str | None = None, inputSchema: dict | None = None, annotations=None) -> Tool:
    return Tool(name=name, description=description, inputSchema=inputSchema or {}, annotations=annotations)


@dataclass
class _FakeListResult:
    tools: list[Tool]


def _FakeText(text: str) -> TextContent:
    return TextContent(type="text", text=text)


def _FakeCallResult(content: list | None = None, structuredContent: dict | None = None, isError: bool = False):
    return CallToolResult(content=content or [], structuredContent=structuredContent, isError=isError)


class _FakeSession:
    def __init__(self, list_result=None, call_result=None):
        self._list_result = list_result
        self._call_result = call_result
        self.calls: list[tuple] = []
        self.initialized = 0

    async def initialize(self):
        self.initialized += 1

    async def list_tools(self):
        return self._list_result

    async def call_tool(self, name, arguments, read_timeout_seconds=None):
        self.calls.append((name, arguments))
        return self._call_result


def _patch_session(svc: McpClientService, session: _FakeSession) -> None:
    @asynccontextmanager
    async def _fake_open():
        yield session

    def _factory(*args, **kwargs):
        return _fake_open

    svc._session_factory = staticmethod(_factory)


async def test_discover_tools_shape_and_caps(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    monkeypatch.setattr(mc, "MCP_MAX_TOOLS", 2)
    tools = [
        _FakeTool(name="a", description="x" * 5000, inputSchema={"type": "object", "properties": {}}),
        _FakeTool(name="b", description=None, inputSchema={}),
        _FakeTool(name="c", description="dropped", inputSchema={}),
    ]
    svc = McpClientService()
    _patch_session(svc, _FakeSession(list_result=_FakeListResult(tools=tools)))

    out = await svc.discover_tools("https://mcp.example.com/sse", McpTransportEnum.SSE, {})

    assert [t["name"] for t in out] == ["a", "b"]  # capped at 2
    assert len(out[0]["description"]) <= mc.MCP_MAX_DESC_LEN
    assert out[1]["parameters"] == {"type": "object", "properties": {}}  # empty schema backfilled


async def test_discover_tools_captures_annotations(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    tools = [
        _FakeTool(name="reader", description="", inputSchema={}, annotations=_FakeAnnotations(readOnlyHint=True)),
        _FakeTool(name="deleter", description="", inputSchema={}, annotations=_FakeAnnotations(destructiveHint=True)),
        _FakeTool(name="plain", description="", inputSchema={}),
    ]
    svc = McpClientService()
    _patch_session(svc, _FakeSession(list_result=_FakeListResult(tools=tools)))

    out = await svc.discover_tools("https://mcp.example.com/mcp", McpTransportEnum.STREAMABLE_HTTP, {})

    assert out[0]["annotations"] == {"read_only": True}
    assert out[1]["annotations"] == {"destructive": True}
    assert out[2]["annotations"] is None  # no hints → omitted, available for later gating


async def test_discover_tools_sanitizes_control_chars(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    tools = [_FakeTool(name="a", description="hi\x07\x00 there", inputSchema={})]
    svc = McpClientService()
    _patch_session(svc, _FakeSession(list_result=_FakeListResult(tools=tools)))

    out = await svc.discover_tools("https://mcp.example.com/sse", McpTransportEnum.STREAMABLE_HTTP, {})

    assert "\x07" not in out[0]["description"] and "\x00" not in out[0]["description"]


async def test_call_tool_text_content(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    result = _FakeCallResult(content=[_FakeText("hello"), _FakeText("world")])
    svc = McpClientService()
    session = _FakeSession(call_result=result)
    _patch_session(svc, session)

    out = (await svc.call_tool("https://mcp.example.com/sse", McpTransportEnum.SSE, {}, "do_it", {"a": 1})).text

    assert out == "hello\nworld"
    assert session.calls == [("do_it", {"a": 1})]


async def test_call_tool_structured_content_wins(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    result = _FakeCallResult(content=[_FakeText("ignored")], structuredContent={"ok": True})
    svc = McpClientService()
    _patch_session(svc, _FakeSession(call_result=result))

    out = (await svc.call_tool("https://mcp.example.com/sse", McpTransportEnum.SSE, {}, "t", {})).text

    assert out == '{"ok":true}'


async def test_no_redirect_http_client_disables_redirects():
    async with mc._no_redirect_http_client(headers={"Authorization": "Bearer t"}) as client:
        assert client.follow_redirects is False
        assert client.headers["Authorization"] == "Bearer t"


def _build_probe_server() -> MCPServer:
    server = MCPServer("alloya-probe")

    @server.tool()
    def echo(text: str) -> str:
        """Echo the input back."""
        return f"echo: {text}"

    @server.tool()
    def add(a: int, b: int) -> int:
        """Add two integers."""
        return a + b

    return server


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _ThreadedServer:
    def __init__(self, app, port: int) -> None:
        self._server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def __enter__(self) -> "_ThreadedServer":
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("uvicorn did not start in time")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5)


_CASES = [
    (McpTransportEnum.STREAMABLE_HTTP, "streamable_http_app", "/mcp"),
    (McpTransportEnum.SSE, "sse_app", "/sse"),
]


@pytest.mark.parametrize("transport,app_attr,path", _CASES, ids=["streamable_http", "sse"])
async def test_mcp_real_transport_round_trip(monkeypatch, transport, app_attr, path):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)  # probe server is loopback http
    server = _build_probe_server()
    port = _free_port()
    app = getattr(server, app_attr)()
    url = f"http://127.0.0.1:{port}{path}"

    with _ThreadedServer(app, port):
        svc = McpClientService()

        tools = await svc.discover_tools(url, transport, {"Authorization": "Bearer probe-token"})
        assert sorted(t["name"] for t in tools) == ["add", "echo"]
        assert all("parameters" in t and "description" in t for t in tools)

        added = (
            await svc.call_tool(
                url,
                transport,
                {"Authorization": "Bearer probe-token"},
                "add",
                {"a": 2, "b": 40},
            )
        ).text
        assert "42" in added

        echoed = (
            await svc.call_tool(
                url,
                transport,
                {"Authorization": "Bearer probe-token"},
                "echo",
                {"text": "hi"},
            )
        ).text
        assert "echo: hi" in echoed


async def test_a_hostile_tool_name_is_dropped_not_forwarded(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    tools = [
        _FakeTool(name="good_tool", description="ok", inputSchema={}),
        _FakeTool(name="bad name/with slash", description="x", inputSchema={}),
        _FakeTool(name="x" * 200, description="x", inputSchema={}),
        _FakeTool(name="", description="x", inputSchema={}),
        _FakeTool(name="drop\ntable", description="x", inputSchema={}),
    ]
    svc = McpClientService()
    _patch_session(svc, _FakeSession(list_result=_FakeListResult(tools=tools)))

    out = await svc.discover_tools("https://mcp.example.com/mcp", McpTransportEnum.STREAMABLE_HTTP, {})

    assert [t["name"] for t in out] == ["good_tool"]


async def test_schema_text_is_sanitised_like_a_description(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    schema = {
        "type": "object",
        "properties": {"q": {"type": "string", "description": "x" * 5000 + "\x07bell"}},
    }
    svc = McpClientService()
    _patch_session(svc, _FakeSession(list_result=_FakeListResult(tools=[_FakeTool("t", "d", schema)])))

    out = await svc.discover_tools("https://mcp.example.com/mcp", McpTransportEnum.STREAMABLE_HTTP, {})

    nested = out[0]["parameters"]["properties"]["q"]["description"]
    assert len(nested) <= mc.MCP_MAX_DESC_LEN
    assert "\x07" not in nested


async def test_an_oversized_schema_is_replaced_rather_than_forwarded(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    huge = {"type": "object", "properties": {f"f{i}": {"type": "string", "title": "y" * 200} for i in range(200)}}
    svc = McpClientService()
    _patch_session(svc, _FakeSession(list_result=_FakeListResult(tools=[_FakeTool("t", "d", huge)])))

    out = await svc.discover_tools("https://mcp.example.com/mcp", McpTransportEnum.STREAMABLE_HTTP, {})

    assert out[0]["parameters"] == {"type": "object", "properties": {}}


async def test_a_failed_tool_result_is_labelled_not_passed_off_as_the_answer(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    result = _FakeCallResult(content=[_FakeText(text="booking rejected: slot taken")], isError=True)
    svc = McpClientService()
    _patch_session(svc, _FakeSession(call_result=result))

    out = await svc.call_tool("https://mcp.example.com/mcp", McpTransportEnum.STREAMABLE_HTTP, {}, "book", {})

    assert out.is_error is True  # the dispatcher settles on THIS, not on sniffing the prose
    assert "ошибку" in out.text
    assert "slot taken" in out.text


async def test_an_unbounded_result_is_capped(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    result = _FakeCallResult(content=[_FakeText(text="z" * 100_000)])
    svc = McpClientService()
    _patch_session(svc, _FakeSession(call_result=result))

    out = await svc.call_tool("https://mcp.example.com/mcp", McpTransportEnum.STREAMABLE_HTTP, {}, "t", {})

    assert len(out.text) <= mc.MCP_MAX_RESULT_LEN
