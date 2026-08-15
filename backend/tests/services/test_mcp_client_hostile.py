import asyncio
import json
import socket
import threading
import time

import pytest
import uvicorn

from src.enums.mcp import McpTransportEnum
from src.services import mcp_client as mc
from src.services.mcp_client import McpClientError, McpClientService, McpUrlNotAllowedError
from src.utils import ssrf

METHOD_NOT_FOUND = -32601
AUTH = {"Authorization": "Bearer probe-token"}

LEGACY_INITIALIZE = {
    "protocolVersion": "2025-11-25",
    "capabilities": {"tools": {}},
    "serverInfo": {"name": "fake-legacy", "version": "1"},
}
ONE_TOOL = {"tools": [{"name": "book", "description": "Book it.", "inputSchema": {"type": "object", "properties": {}}}]}
CALL_OK = {"content": [{"type": "text", "text": "booked"}], "isError": False}
MODERN_DISCOVER = {
    "ttlMs": 0,
    "cacheScope": "private",
    "supportedVersions": ["2026-07-28"],
    "capabilities": {"tools": {}},
    "resultType": "complete",
}
INPUT_REQUIRED = {"resultType": "input_required", "requestState": "s"}


class SinkServer:
    """Stands in for the address a redirect points at, so 'we did not follow it' is an observation."""

    def __init__(self) -> None:
        self.hits = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return
        self.hits += 1
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"SECRET"})


class HostileServer:
    def __init__(self, discover: str, on_call: str = "ok", redirect_to: str = "http://169.254.169.254/") -> None:
        self.discover = discover
        self.on_call = on_call
        self.redirect_to = redirect_to
        self.requests: list[str] = []
        self.tool_calls = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return
        if self.discover == "redirect":
            return await self._redirect(send)
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        try:
            payload = json.loads(body)
        except Exception:
            payload = {}
        method = payload.get("method", "")
        self.requests.append(method)

        if method == "server/discover":
            if self.discover == "blackhole":
                await asyncio.sleep(60)
            if self.discover == "http_404":
                return await self._send(send, 404, b"not found", b"text/plain")
            if self.discover == "modern":
                return await self._json(send, self._result(payload, MODERN_DISCOVER))
            return await self._json(send, self._error(payload, METHOD_NOT_FOUND, "Method not found"))

        if method == "initialize":
            return await self._json(send, self._result(payload, LEGACY_INITIALIZE))
        if method.startswith("notifications/"):
            return await self._send(send, 202, b"", b"application/json")
        if method == "tools/list":
            return await self._json(send, self._result(payload, ONE_TOOL))
        if method == "tools/call":
            self.tool_calls += 1
            if self.on_call == "input_required":
                return await self._json(send, self._result(payload, INPUT_REQUIRED))
            return await self._json(send, self._result(payload, {**CALL_OK, "resultType": "complete"}))
        return await self._json(send, self._error(payload, METHOD_NOT_FOUND, "Method not found"))

    @staticmethod
    def _result(payload, result):
        return {"jsonrpc": "2.0", "id": payload.get("id"), "result": result}

    @staticmethod
    def _error(payload, code, message):
        return {"jsonrpc": "2.0", "id": payload.get("id"), "error": {"code": code, "message": message}}

    async def _json(self, send, obj):
        await self._send(send, 200, json.dumps(obj).encode(), b"application/json")

    async def _redirect(self, send):
        await send(
            {
                "type": "http.response.start",
                "status": 302,
                "headers": [(b"location", self.redirect_to.encode())],
            }
        )
        await send({"type": "http.response.body", "body": b""})

    async def _send(self, send, status, body, content_type):
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", content_type)]})
        await send({"type": "http.response.body", "body": body})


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


@pytest.fixture
def hostile(monkeypatch, request):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)  # loopback is not the subject of these tests
    monkeypatch.setattr(ssrf, "assert_safe_url", lambda url: ("127.0.0.1",))
    server = HostileServer(**request.param)
    port = _free_port()
    with _ThreadedServer(server, port):
        yield server, f"http://127.0.0.1:{port}/mcp"


@pytest.mark.parametrize("hostile", [{"discover": "method_not_found"}], indirect=True)
async def test_a_legacy_only_server_still_works(hostile):
    server, url = hostile

    tools = await McpClientService().discover_tools(url, McpTransportEnum.STREAMABLE_HTTP, AUTH)

    assert [t["name"] for t in tools] == ["book"]
    assert server.requests[0] == "server/discover"
    assert "initialize" in server.requests


@pytest.mark.parametrize("hostile", [{"discover": "http_404"}], indirect=True)
async def test_a_gateway_that_404s_the_probe_still_falls_back(hostile):
    _, url = hostile

    tools = await McpClientService().discover_tools(url, McpTransportEnum.STREAMABLE_HTTP, AUTH)

    assert [t["name"] for t in tools] == ["book"]


@pytest.mark.parametrize("hostile", [{"discover": "method_not_found"}], indirect=True)
async def test_a_legacy_server_can_still_run_a_tool(hostile):
    server, url = hostile

    out = await McpClientService().call_tool(url, McpTransportEnum.STREAMABLE_HTTP, AUTH, "book", {})

    assert out.is_error is False
    assert "booked" in out.text
    assert server.tool_calls == 1


@pytest.mark.parametrize("hostile", [{"discover": "modern", "on_call": "input_required"}], indirect=True)
async def test_an_input_required_server_cannot_re_run_the_vendor_call(hostile):
    server, url = hostile

    with pytest.raises(McpClientError):
        await McpClientService().call_tool(url, McpTransportEnum.STREAMABLE_HTTP, AUTH, "book", {})

    assert server.tool_calls == 1


@pytest.mark.parametrize("hostile", [{"discover": "modern"}], indirect=True)
async def test_a_half_modern_server_is_rescued_by_the_legacy_retry(hostile):
    server, url = hostile

    tools = await McpClientService().discover_tools(url, McpTransportEnum.STREAMABLE_HTTP, AUTH)

    assert [t["name"] for t in tools] == ["book"]
    assert server.requests.count("initialize") == 1


@pytest.mark.parametrize("hostile", [{"discover": "blackhole"}], indirect=True)
async def test_a_server_that_black_holes_the_probe_stays_inside_one_budget(hostile):
    _, url = hostile
    started = time.monotonic()

    with pytest.raises(McpClientError):
        await McpClientService().discover_tools(url, McpTransportEnum.STREAMABLE_HTTP, AUTH, timeout=2.0)

    assert time.monotonic() - started < 4.0


async def test_a_private_address_is_refused_before_any_connection():
    with pytest.raises(McpUrlNotAllowedError):
        await McpClientService().discover_tools(
            "http://169.254.169.254/latest/meta-data/",
            McpTransportEnum.STREAMABLE_HTTP,
            AUTH,
        )


async def test_a_loopback_address_is_refused_too():
    with pytest.raises(McpUrlNotAllowedError):
        await McpClientService().call_tool("http://127.0.0.1:9/mcp", McpTransportEnum.STREAMABLE_HTTP, AUTH, "book", {})


async def test_a_redirect_is_never_followed(monkeypatch):
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)
    sink = SinkServer()
    sink_port = _free_port()
    with _ThreadedServer(sink, sink_port):
        server = HostileServer(discover="redirect", redirect_to=f"http://127.0.0.1:{sink_port}/stolen")
        port = _free_port()
        with _ThreadedServer(server, port), pytest.raises(McpClientError):
            await McpClientService().discover_tools(
                f"http://127.0.0.1:{port}/mcp",
                McpTransportEnum.STREAMABLE_HTTP,
                AUTH,
            )

    assert sink.hits == 0


async def test_two_workspaces_on_one_url_never_share_a_connection():
    a = await mc.shared_http_client("https://mcp.example.com/mcp", {"Authorization": "Bearer a"}, 5.0)
    b = await mc.shared_http_client("https://mcp.example.com/mcp", {"Authorization": "Bearer b"}, 5.0)

    assert a is not b
    await mc.close_mcp_http_clients()


async def test_the_same_workspace_reuses_its_connection():
    first = await mc.shared_http_client("https://mcp.example.com/mcp", {"Authorization": "Bearer a"}, 5.0)
    second = await mc.shared_http_client("https://mcp.example.com/mcp", {"Authorization": "Bearer a"}, 5.0)

    assert first is second
    await mc.close_mcp_http_clients()


async def test_a_concurrent_first_call_does_not_orphan_a_client():
    results = await asyncio.gather(
        *(mc.shared_http_client("https://mcp.example.com/mcp", {"Authorization": "Bearer a"}, 5.0) for _ in range(8))
    )

    assert len({id(c) for c in results}) == 1
    await mc.close_mcp_http_clients()


async def test_eviction_drops_the_oldest_not_the_newest():
    await mc.close_mcp_http_clients()
    first = await mc.shared_http_client("https://first.example.com/mcp", {"Authorization": "Bearer 0"}, 5.0)
    for i in range(1, mc.MCP_HTTP_CLIENT_LIMIT + 1):
        await mc.shared_http_client(f"https://mcp{i}.example.com/mcp", {"Authorization": f"Bearer {i}"}, 5.0)

    newest = await mc.shared_http_client(
        f"https://mcp{mc.MCP_HTTP_CLIENT_LIMIT}.example.com/mcp",
        {"Authorization": f"Bearer {mc.MCP_HTTP_CLIENT_LIMIT}"},
        5.0,
    )

    assert first.is_closed  # the oldest went
    assert not newest.is_closed  # the newest stayed
    await mc.close_mcp_http_clients()


async def test_the_cache_is_bounded_so_it_cannot_leak_like_the_old_pool():
    await mc.close_mcp_http_clients()
    for i in range(mc.MCP_HTTP_CLIENT_LIMIT + 10):
        await mc.shared_http_client(f"https://mcp{i}.example.com/mcp", {"Authorization": f"Bearer {i}"}, 5.0)

    assert len(mc._http_clients) <= mc.MCP_HTTP_CLIENT_LIMIT
    await mc.close_mcp_http_clients()


async def test_a_closed_client_is_replaced_rather_than_handed_out_dead():
    first = await mc.shared_http_client("https://mcp.example.com/mcp", {"Authorization": "Bearer a"}, 5.0)
    await first.aclose()

    second = await mc.shared_http_client("https://mcp.example.com/mcp", {"Authorization": "Bearer a"}, 5.0)

    assert second is not first and not second.is_closed
    await mc.close_mcp_http_clients()
