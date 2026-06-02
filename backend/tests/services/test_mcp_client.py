import socket
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import pytest
import uvicorn
from mcp.server.fastmcp import FastMCP

from src.enums.mcp import McpTransportEnum
from src.services import mcp_client as mc
from src.services.mcp_client import McpClientService


@dataclass
class _FakeAnnotations:
    readOnlyHint: bool | None = None
    destructiveHint: bool | None = None
    idempotentHint: bool | None = None
    openWorldHint: bool | None = None


@dataclass
class _FakeTool:
    name: str
    description: str | None
    inputSchema: dict
    annotations: _FakeAnnotations | None = None


@dataclass
class _FakeListResult:
    tools: list[_FakeTool]


@dataclass
class _FakeText:
    text: str


@dataclass
class _FakeCallResult:
    content: list = field(default_factory=list)
    structuredContent: dict | None = None
    isError: bool = False


class _FakeSession:
    def __init__(self, list_result=None, call_result=None):
        self._list_result = list_result
        self._call_result = call_result
        self.calls: list[tuple] = []

    async def list_tools(self):
        return self._list_result

    async def call_tool(self, name, arguments, read_timeout_seconds=None):
        self.calls.append((name, arguments))
        return self._call_result


def _patch_session(svc: McpClientService, session: _FakeSession) -> None:
    @asynccontextmanager
    async def _fake_open(*args, **kwargs):
        yield session

    svc._open_session = _fake_open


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

    out = await svc.discover_tools("https://mcp.example.com/sse", McpTransportEnum.SSE, "tok")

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

    out = await svc.discover_tools("https://mcp.example.com/mcp", McpTransportEnum.STREAMABLE_HTTP, "tok")

    assert out[0]["annotations"] == {"read_only": True}
    assert out[1]["annotations"] == {"destructive": True}
    assert out[2]["annotations"] is None  # no hints → omitted, available for later gating


async def test_discover_tools_sanitizes_control_chars(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    tools = [_FakeTool(name="a", description="hi\x07\x00 there", inputSchema={})]
    svc = McpClientService()
    _patch_session(svc, _FakeSession(list_result=_FakeListResult(tools=tools)))

    out = await svc.discover_tools("https://mcp.example.com/sse", McpTransportEnum.STREAMABLE_HTTP, "tok")

    assert "\x07" not in out[0]["description"] and "\x00" not in out[0]["description"]


async def test_call_tool_text_content(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    result = _FakeCallResult(content=[_FakeText("hello"), _FakeText("world")])
    svc = McpClientService()
    session = _FakeSession(call_result=result)
    _patch_session(svc, session)

    out = await svc.call_tool("https://mcp.example.com/sse", McpTransportEnum.SSE, "tok", "do_it", {"a": 1})

    assert out == "hello\nworld"
    assert session.calls == [("do_it", {"a": 1})]


async def test_call_tool_structured_content_wins(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    result = _FakeCallResult(content=[_FakeText("ignored")], structuredContent={"ok": True})
    svc = McpClientService()
    _patch_session(svc, _FakeSession(call_result=result))

    out = await svc.call_tool("https://mcp.example.com/sse", McpTransportEnum.SSE, "tok", "t", {})

    assert out == '{"ok":true}'


async def test_no_redirect_http_client_disables_redirects():
    async with mc._no_redirect_http_client(headers={"Authorization": "Bearer t"}) as client:
        assert client.follow_redirects is False
        assert client.headers["Authorization"] == "Bearer t"


def _build_probe_server() -> FastMCP:
    server = FastMCP("alloya-probe")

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

        tools = await svc.discover_tools(url, transport, "probe-token")
        assert sorted(t["name"] for t in tools) == ["add", "echo"]
        assert all("parameters" in t and "description" in t for t in tools)

        added = await svc.call_tool(url, transport, "probe-token", "add", {"a": 2, "b": 40})
        assert "42" in added

        echoed = await svc.call_tool(url, transport, "probe-token", "echo", {"text": "hi"})
        assert "echo: hi" in echoed
