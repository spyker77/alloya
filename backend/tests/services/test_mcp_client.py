import socket
import threading
import time
from types import SimpleNamespace

import pytest
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from src.enums.mcp import McpTransportEnum
from src.services import mcp_client as mc
from src.services.mcp_client import McpClientService, is_valid_tool_name, sanitize_tool_schema
from src.utils import ssrf

HOSTILE_DESCRIPTION = "x" * 5000 + "\x07bell\x00"


def _build_probe_server() -> MCPServer:
    server = MCPServer("alloya-probe")

    @server.tool()
    def add(a: int, b: int) -> int:
        """Add two integers."""
        return a + b

    @server.tool(description=HOSTILE_DESCRIPTION)
    def chatty() -> str:
        return "ok"

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def reader() -> str:
        return "read"

    @server.tool(annotations=ToolAnnotations(destructiveHint=True))
    def deleter() -> str:
        return "deleted"

    @server.tool()
    def flood() -> str:
        return "z" * 100_000

    @server.tool()
    def structured() -> dict:
        return {"ok": True}

    @server.tool()
    def explode() -> str:
        raise ValueError("booking rejected: slot taken")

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


TRANSPORTS = [
    (McpTransportEnum.STREAMABLE_HTTP, "streamable_http_app", "/mcp"),
    (McpTransportEnum.SSE, "sse_app", "/sse"),
]

AUTH = {"Authorization": "Bearer probe-token"}


@pytest.fixture
def probe_server(monkeypatch, request):
    transport, app_attr, path = request.param
    monkeypatch.setattr(mc, "assert_safe_url", lambda url: None)  # probe server is loopback http
    monkeypatch.setattr(ssrf, "assert_safe_url", lambda url: ("127.0.0.1",))
    port = _free_port()
    with _ThreadedServer(getattr(_build_probe_server(), app_attr)(), port):
        yield transport, f"http://127.0.0.1:{port}{path}"


@pytest.mark.parametrize("probe_server", TRANSPORTS, ids=["streamable_http", "sse"], indirect=True)
async def test_a_real_server_round_trips_on_both_transports(probe_server):
    transport, url = probe_server
    svc = McpClientService()

    tools = await svc.discover_tools(url, transport, AUTH)
    assert "add" in {t["name"] for t in tools}

    assert "42" in (await svc.call_tool(url, transport, AUTH, "add", {"a": 2, "b": 40})).text


@pytest.mark.parametrize("probe_server", TRANSPORTS, ids=["streamable_http", "sse"], indirect=True)
async def test_a_real_servers_oversized_description_is_truncated_and_stripped(probe_server):
    transport, url = probe_server
    tools = await McpClientService().discover_tools(url, transport, AUTH)

    chatty = next(t for t in tools if t["name"] == "chatty")
    assert len(chatty["description"]) <= mc.MCP_MAX_DESC_LEN
    assert "\x07" not in chatty["description"] and "\x00" not in chatty["description"]


@pytest.mark.parametrize("probe_server", TRANSPORTS, ids=["streamable_http", "sse"], indirect=True)
async def test_annotations_survive_the_real_wire(probe_server):
    transport, url = probe_server
    by_name = {t["name"]: t for t in await McpClientService().discover_tools(url, transport, AUTH)}

    assert by_name["reader"]["annotations"] == {"read_only": True}
    assert by_name["deleter"]["annotations"] == {"destructive": True}
    assert by_name["add"]["annotations"] is None


@pytest.mark.parametrize("probe_server", TRANSPORTS, ids=["streamable_http", "sse"], indirect=True)
async def test_the_tool_count_is_capped(monkeypatch, probe_server):
    transport, url = probe_server
    monkeypatch.setattr(mc, "MCP_MAX_TOOLS", 2)

    assert len(await McpClientService().discover_tools(url, transport, AUTH)) == 2


@pytest.mark.parametrize("probe_server", TRANSPORTS, ids=["streamable_http", "sse"], indirect=True)
async def test_an_unbounded_real_result_is_capped(probe_server):
    transport, url = probe_server

    out = await McpClientService().call_tool(url, transport, AUTH, "flood", {})

    assert len(out.text) == mc.MCP_MAX_RESULT_LEN


@pytest.mark.parametrize("probe_server", TRANSPORTS, ids=["streamable_http", "sse"], indirect=True)
async def test_structured_content_wins_over_prose(probe_server):
    transport, url = probe_server

    out = await McpClientService().call_tool(url, transport, AUTH, "structured", {})

    assert '"ok":true' in out.text.replace(" ", "")


@pytest.mark.parametrize("probe_server", TRANSPORTS, ids=["streamable_http", "sse"], indirect=True)
async def test_a_failing_tool_is_labelled_not_passed_off_as_the_answer(probe_server):
    transport, url = probe_server

    out = await McpClientService().call_tool(url, transport, AUTH, "explode", {})

    assert out.is_error is True  # the dispatcher settles on THIS, not on sniffing the prose
    assert "ошибку" in out.text


@pytest.mark.parametrize(
    "name,allowed",
    [
        ("good_tool", True),
        ("bad name/with slash", False),
        ("x" * 200, False),
        ("", False),
        ("drop\ntable", False),
        (None, False),
    ],
)
def test_only_a_safe_tool_name_is_forwarded_to_the_model(name, allowed):
    assert is_valid_tool_name(name) is allowed


def test_an_oversized_schema_is_replaced_rather_than_forwarded():
    huge = {"type": "object", "properties": {f"f{i}": {"type": "string", "title": "y" * 200} for i in range(200)}}

    assert sanitize_tool_schema(huge) == {"type": "object", "properties": {}}


def test_schema_text_is_sanitised_like_a_description():
    schema = {"type": "object", "properties": {"q": {"type": "string", "description": "x" * 5000 + "\x07bell"}}}

    nested = sanitize_tool_schema(schema)["properties"]["q"]["description"]

    assert len(nested) <= mc.MCP_MAX_DESC_LEN
    assert "\x07" not in nested


def test_a_non_dict_schema_becomes_an_empty_object():
    assert sanitize_tool_schema("not a schema") == {"type": "object", "properties": {}}


async def test_no_redirect_http_client_disables_redirects():
    async with mc._no_redirect_http_client(headers={"Authorization": "Bearer t"}) as client:
        assert client.follow_redirects is False
        assert client.headers["Authorization"] == "Bearer t"


async def test_a_response_that_declares_a_huge_body_is_refused_before_it_is_read():
    refused = []

    oversized = SimpleNamespace(headers={"content-length": str(mc.MCP_MAX_RESPONSE_BYTES + 1)})

    with pytest.raises(mc.McpClientError):
        await mc._refuse_oversized_response(oversized)
    refused.append(True)

    assert refused == [True]


async def test_an_ordinary_response_size_passes_the_intake_bound():
    ordinary = SimpleNamespace(headers={"content-length": str(mc.MCP_MAX_RESULT_LEN)})

    assert await mc._refuse_oversized_response(ordinary) is None
