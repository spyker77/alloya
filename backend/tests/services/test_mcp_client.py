import asyncio
import socket
import threading
import time
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import uvicorn
from jsonschema import Draft202012Validator
from mcp.server.mcpserver import MCPServer
from mcp.types import ListToolsResult, Tool, ToolAnnotations

from src.enums.mcp import McpTransportEnum
from src.services import mcp_client as mc
from src.services import mcp_schema as ms
from src.services.mcp_client import McpClientService, is_valid_tool_name, sanitize_tool_schema
from src.services.mcp_schema import McpArgumentsError, McpSchemaError, validate_tool_arguments, validate_tool_schema
from src.utils import ssrf

HOSTILE_DESCRIPTION = "x" * 5000 + "\x07bell\x00"


def test_empty_structured_content_does_not_fall_back_to_conflicting_prose():
    result = SimpleNamespace(
        structured_content={},
        content=[SimpleNamespace(text="Заявка подтверждена")],
        is_error=False,
    )
    assert mc._result_to_text(result).text == "{}"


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


async def test_all_discovered_pages_remain_available_and_cursor_cycles_fail_closed():
    first = Tool(name="reader", inputSchema={"type": "object"})
    second = Tool(name="writer", inputSchema={"type": "object"})
    client = SimpleNamespace(
        list_tools=AsyncMock(
            side_effect=[
                ListToolsResult(tools=[first], nextCursor="next"),
                ListToolsResult(tools=[second]),
            ]
        )
    )

    result = await McpClientService._list_all_tools(client)

    assert [tool.name for tool in result.tools] == ["reader", "writer"]
    assert result.next_cursor is None
    client.list_tools.assert_awaited_with(cursor="next")
    client.list_tools.reset_mock(side_effect=True)
    client.list_tools.return_value = ListToolsResult(tools=[first], nextCursor="loop")
    with pytest.raises(mc.McpClientError):
        await McpClientService._list_all_tools(client)
    assert client.list_tools.await_count == 2


@pytest.mark.parametrize("phase", ["preflight", "execution"])
async def test_total_timeout_retains_whether_a_write_was_sent(monkeypatch, phase):
    vendor_calls = []
    received = asyncio.Event()
    forever = asyncio.Event()

    async def list_tools():
        if phase == "preflight":
            received.set()
            await forever.wait()
        return ListToolsResult(tools=[Tool(name="book", inputSchema={"type": "object"})])

    async def call_tool(*args, **kwargs):
        vendor_calls.append(args)
        received.set()
        await forever.wait()

    async def run(server_url, transport, headers, op, timeout, mode):
        async with asyncio.timeout(0.1):
            return await op(SimpleNamespace(list_tools=list_tools, call_tool=call_tool))

    service = McpClientService()
    monkeypatch.setattr(service, "_run", run)
    with pytest.raises(mc.McpClientError) as caught:
        await service.call_tool(
            "https://example.com/mcp",
            McpTransportEnum.STREAMABLE_HTTP,
            AUTH,
            "book",
            {},
            lambda: True,
        )

    assert received.is_set()
    assert bool(vendor_calls) is (phase == "execution")
    assert isinstance(caught.value, mc.McpToolExecutionError) is (phase == "execution")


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

    assert "42" in (await svc.call_tool(url, transport, AUTH, "add", {"a": 2, "b": 40}, lambda: True)).text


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
async def test_an_oversized_catalog_is_refused_instead_of_silently_truncated(monkeypatch, probe_server):
    transport, url = probe_server
    monkeypatch.setattr(mc, "MCP_MAX_TOOLS", 2)

    with pytest.raises(mc.McpClientError):
        await McpClientService().discover_tools(url, transport, AUTH)


@pytest.mark.parametrize("probe_server", TRANSPORTS, ids=["streamable_http", "sse"], indirect=True)
async def test_an_unbounded_real_result_is_capped(probe_server):
    transport, url = probe_server

    out = await McpClientService().call_tool(url, transport, AUTH, "flood", {}, lambda: True)

    assert len(out.text) == mc.MCP_MAX_RESULT_LEN


@pytest.mark.parametrize("probe_server", TRANSPORTS, ids=["streamable_http", "sse"], indirect=True)
async def test_structured_content_wins_over_prose(probe_server):
    transport, url = probe_server

    out = await McpClientService().call_tool(url, transport, AUTH, "structured", {}, lambda: True)

    assert '"ok":true' in out.text.replace(" ", "")


@pytest.mark.parametrize("probe_server", TRANSPORTS, ids=["streamable_http", "sse"], indirect=True)
async def test_a_failing_tool_is_labelled_not_passed_off_as_the_answer(probe_server):
    transport, url = probe_server

    out = await McpClientService().call_tool(url, transport, AUTH, "explode", {}, lambda: True)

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


def test_an_oversized_schema_is_rejected_rather_than_weakened():
    huge = {"type": "object", "properties": {f"f{i}": {"type": "string", "title": "y" * 200} for i in range(200)}}

    with pytest.raises(mc.McpClientError):
        sanitize_tool_schema(huge)


def test_schema_text_is_preserved():
    schema = {"type": "object", "properties": {"q": {"type": "string", "description": "x" * 5000 + "\x07bell"}}}

    assert sanitize_tool_schema(schema) == schema


def test_a_non_dict_schema_is_rejected():
    with pytest.raises(mc.McpClientError):
        sanitize_tool_schema("not a schema")


def test_schema_acceptance_preserves_constraints_and_user_data():
    value = "x" * 1100 + "\x00\x07\n\t"
    schema = {
        "type": "object",
        "properties": {
            "value\x00": {"enum": [value]},
            "data": {"const": {"$ref": "https://example.invalid/schema", "pattern": "(a+)+$"}},
            "count": {"type": "integer", "minimum": 3, "maximum": 4},
        },
        "required": ["value\x00", "count"],
        "additionalProperties": False,
    }
    before = deepcopy(schema)
    accepted = validate_tool_schema(schema)
    assert accepted == schema == before
    valid = {"value\x00": value, "count": 3, "data": schema["properties"]["data"]["const"]}
    for arguments in (valid, {**valid, "count": 1}, {**valid, "extra": 0}, {**valid, "value\x00": value[:1024]}, {}):
        assert Draft202012Validator(accepted).is_valid(arguments) == Draft202012Validator(schema).is_valid(arguments)
        if Draft202012Validator(schema).is_valid(arguments):
            original = deepcopy(arguments)
            assert validate_tool_arguments(accepted, arguments) is None
            assert arguments == original
        else:
            with pytest.raises(McpArgumentsError):
                validate_tool_arguments(accepted, arguments)
    accepted["properties"]["count"]["minimum"] = 0
    assert schema == before


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "unknown"},
        {"$schema": "https://example.invalid/dialect", "type": "object"},
        {"$schema": 1},
        {"$schema": {}},
        {"$schema": []},
        {"$id": 1},
        {"$id": {}},
        {"$ref": "https://example.invalid/schema"},
        {"$ref": "other.json"},
        {"$ref": "file:///etc/passwd"},
        {"$ref": "#/missing"},
        {"$ref": "#"},
        {"$defs": {"x": {"$ref": "#/$defs/y"}, "y": {"$ref": "#/$defs/x"}}},
        {"properties": {"x": {"$ref": "https://example.invalid/schema"}}},
        {"properties": {"x": {"$dynamicRef": "#x"}}},
        {"properties": {"x": {"$recursiveRef": "#"}}},
        {"properties": {"x": {"pattern": "(a+)+$"}}},
        {"patternProperties": {"(a+)+$": {"type": "string"}}},
        {"enum": [float("nan")]},
        {"enum": [float("inf")]},
        {1: "not a JSON key"},
    ],
)
def test_unsafe_schemas_are_refused_without_mutation(schema):
    with pytest.raises(McpSchemaError):
        validate_tool_schema(schema)


def test_deep_schema_and_reference_expansion_are_refused():
    schema = {"type": "string", "enum": ["only"]}
    for _ in range(mc.MCP_MAX_SCHEMA_DEPTH):
        schema = {"type": "object", "properties": {"child": schema}}
    with pytest.raises(mc.McpClientError):
        sanitize_tool_schema(schema)
    schema = {"$defs": {"end": {"type": "object"}}}
    for index in reversed(range(9)):
        ref = f"#/$defs/n{index + 1}" if index < 8 else "#/$defs/end"
        schema["$defs"][f"n{index}"] = {"allOf": [{"$ref": ref}, {"$ref": ref}]}
    schema["$ref"] = "#/$defs/n0"
    with pytest.raises(McpSchemaError):
        validate_tool_schema(schema)


@pytest.mark.parametrize(
    "dialect", [None, "http://json-schema.org/draft-07/schema#", "https://json-schema.org/draft/2020-12/schema"]
)
@pytest.mark.parametrize("reference", ["#/definitions/integer", "#/definitions/a~1b~0c"])
def test_local_references_keep_output_and_argument_validation(dialect, reference):
    schema = {
        "type": "object",
        "definitions": {"integer": {"type": "integer", "minimum": 2}, "a/b~c": {"type": "integer", "minimum": 2}},
        "properties": {"n": {"$ref": reference}},
        "required": ["n"],
    }
    if dialect is not None:
        schema["$schema"] = dialect
    assert validate_tool_schema(schema) == schema
    assert validate_tool_arguments(schema, {"n": 2}) is None
    for arguments in ({}, {"n": 1}, {"n": "2"}, [], None):
        with pytest.raises(McpArgumentsError):
            validate_tool_arguments(schema, arguments)


def test_local_anchor_and_nested_resource_references_work():
    schema = {
        "$id": "https://example.invalid/root",
        "type": "object",
        "$defs": {"integer": {"$anchor": "integer", "type": "integer"}},
        "properties": {
            "n": {"$ref": "#integer"},
            "nested": {
                "$id": "child",
                "$defs": {"str": {"type": "string"}},
                "$ref": "#/$defs/str",
            },
        },
    }
    validate_tool_arguments(schema, {"n": 2, "nested": "ok"})
    with pytest.raises(McpArgumentsError):
        validate_tool_arguments(schema, {"n": "2", "nested": 1})


def test_bundled_resource_uris_resolve_without_remote_retrieval():
    schema = {
        "$id": "https://example.invalid/root",
        "type": "object",
        "$defs": {"child": {"$id": "child", "type": "integer"}},
        "properties": {"n": {"$ref": "child"}},
    }
    validate_tool_arguments(schema, {"n": 2})
    with pytest.raises(McpArgumentsError):
        validate_tool_arguments(schema, {"n": "2"})


def test_draft_four_constraints_keep_their_original_meaning():
    schema = {
        "$schema": "http://json-schema.org/draft-04/schema#",
        "type": "object",
        "properties": {"n": {"type": "number", "minimum": 0, "exclusiveMinimum": True}},
    }
    validate_tool_arguments(schema, {"n": 1})
    with pytest.raises(McpArgumentsError):
        validate_tool_arguments(schema, {"n": 0})


def test_argument_complexity_is_bounded():
    for arguments in ({"x": [0] * 2048}, {"x": "a" * ms.MCP_MAX_ARGUMENT_BYTES}, {"x": "я" * 8192}):
        with pytest.raises(McpArgumentsError):
            validate_tool_arguments({"type": "object"}, arguments)
    arguments = {}
    arguments["self"] = arguments
    with pytest.raises(McpArgumentsError):
        validate_tool_arguments({"type": "object"}, arguments)


def test_argument_validator_cache_uses_schema_content_and_is_bounded(monkeypatch):
    ms._compiled_tool_validator.cache_clear()
    checks = []
    real_check = ms._check_resources

    def checked(schema):
        checks.append(schema)
        real_check(schema)

    monkeypatch.setattr(ms, "_check_resources", checked)
    schema = {"properties": {"n": {"const": 1}}}
    validate_tool_arguments(schema, {"n": 1})
    validate_tool_arguments(deepcopy(schema), {"n": 1})
    assert len(checks) == 1
    schema["properties"]["n"]["const"] = 2
    with pytest.raises(McpArgumentsError):
        validate_tool_arguments(schema, {"n": 1})
    validate_tool_arguments(schema, {"n": 2})
    assert len(checks) == 2
    for index in range(ms.MCP_SCHEMA_CACHE_SIZE + 1):
        validate_tool_arguments({"title": str(index)}, {})
    assert ms._compiled_tool_validator.cache_info().currsize == ms.MCP_SCHEMA_CACHE_SIZE
    ms._compiled_tool_validator.cache_clear()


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
