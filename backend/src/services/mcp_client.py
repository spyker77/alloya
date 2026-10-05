import asyncio
import logging
import re
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx2
import orjson
from mcp import Client
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client

from src.enums.mcp import McpTransportEnum
from src.services.mcp_schema import MCP_MAX_SCHEMA_BYTES as MCP_MAX_SCHEMA_BYTES
from src.services.mcp_schema import MCP_MAX_SCHEMA_DEPTH as MCP_MAX_SCHEMA_DEPTH
from src.services.mcp_schema import (
    LocalToolValidator,
    McpSchemaError,
    validate_tool_schema,
)
from src.utils.ssrf import SafeResolvingTransport, UnsafeUrlError, assert_safe_url

logger = logging.getLogger(__name__)

MCP_CONNECT_TIMEOUT = 15.0
MCP_CALL_TIMEOUT = 12.0
MCP_MAX_TOOLS = 50
MCP_MAX_DESC_LEN = 1024
MCP_MAX_NAME_LEN = 48
MCP_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
MCP_MAX_RESULT_LEN = 8192
MCP_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class McpClientError(Exception):
    pass


class McpUrlNotAllowedError(McpClientError):
    pass


class McpToolExecutionError(McpClientError):
    pass


class BoundedMcpStream(httpx2.AsyncByteStream):
    def __init__(self, stream: httpx2.AsyncByteStream) -> None:
        self.stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        size = 0
        async for chunk in self.stream:
            size += len(chunk)
            if size > MCP_MAX_RESPONSE_BYTES:
                raise McpClientError("Ответ MCP-сервера превышает допустимый размер")
            yield chunk

    async def aclose(self) -> None:
        await self.stream.aclose()


class BoundedMcpResponse(httpx2.Response):
    async def aiter_bytes(self, chunk_size: int | None = None) -> AsyncIterator[bytes]:
        size = 0
        if chunk_size is not None:
            chunk_size = min(chunk_size, MCP_MAX_RESPONSE_BYTES + 1)
        try:
            async for chunk in super().aiter_bytes(chunk_size):
                size += len(chunk)
                if size > MCP_MAX_RESPONSE_BYTES:
                    raise McpClientError("Ответ MCP-сервера превышает допустимый размер")
                yield chunk
        finally:
            await self.aclose()


class BoundedMcpTransport(httpx2.AsyncBaseTransport):
    def __init__(self) -> None:
        self.transport = SafeResolvingTransport()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        response = await self.transport.handle_async_request(request)
        return BoundedMcpResponse(
            response.status_code,
            headers=response.headers,
            stream=BoundedMcpStream(response.stream),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self.transport.aclose()


async def _refuse_oversized_response(response: httpx2.Response) -> None:
    declared = response.headers.get("content-length")
    if declared is None:
        return
    try:
        size = int(declared)
    except ValueError:
        return
    if size > MCP_MAX_RESPONSE_BYTES:
        raise McpClientError(f"MCP-сервер вернул ответ на {size} байт — это больше допустимого предела")


def _no_redirect_http_client(
    headers: dict[str, str] | None = None,
    timeout: httpx2.Timeout | None = None,
    auth: httpx2.Auth | None = None,
) -> httpx2.AsyncClient:
    kwargs: dict[str, Any] = {
        "follow_redirects": False,
        "transport": BoundedMcpTransport(),
        "event_hooks": {"response": [_refuse_oversized_response]},
    }
    if timeout is not None:
        kwargs["timeout"] = timeout
    if headers is not None:
        kwargs["headers"] = headers
    if auth is not None:
        kwargs["auth"] = auth
    return httpx2.AsyncClient(**kwargs)


def _strip_control_chars(text: str) -> str:
    return "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 0x20)


def _sanitize_description(text: str) -> str:
    return _strip_control_chars(text)[:MCP_MAX_DESC_LEN].strip()


def is_valid_tool_name(name: Any) -> bool:
    return isinstance(name, str) and 0 < len(name) <= MCP_MAX_NAME_LEN and bool(MCP_NAME_RE.match(name))


def sanitize_tool_schema(schema: Any) -> dict:
    try:
        return validate_tool_schema(schema)
    except McpSchemaError as exc:
        raise McpClientError(str(exc)) from exc


def _field(obj: Any, *names: str) -> Any:
    for name in names:
        value = getattr(obj, name, None)
        if value is not None:
            return value
    return None


def _tool_annotations(tool: Any) -> dict | None:
    ann = getattr(tool, "annotations", None)
    if ann is None:
        return None
    hints = {
        "read_only": _field(ann, "read_only_hint", "readOnlyHint"),
        "destructive": _field(ann, "destructive_hint", "destructiveHint"),
        "idempotent": _field(ann, "idempotent_hint", "idempotentHint"),
        "open_world": _field(ann, "open_world_hint", "openWorldHint"),
    }
    present = {k: v for k, v in hints.items() if v is not None}
    return present or None


def mcp_writes_external(annotations: dict | None) -> bool | None:
    if not annotations:
        return None
    if annotations.get("destructive") is True:
        return True
    read_only = annotations.get("read_only")
    return None if read_only is None else not read_only


async def _assert_url_allowed(url: str) -> None:
    try:
        await asyncio.to_thread(assert_safe_url, url)
    except UnsafeUrlError as e:
        raise McpUrlNotAllowedError(str(e)) from e


@dataclass(frozen=True)
class McpToolResult:
    text: str
    is_error: bool


def _result_to_text(result: Any) -> McpToolResult:
    structured = _field(result, "structured_content", "structuredContent")
    if structured is not None:
        text = orjson.dumps(structured).decode()
    else:
        parts = [part for item in (result.content or []) if (part := getattr(item, "text", None))]
        text = "\n".join(parts)
    if _field(result, "is_error", "isError") is True:
        return McpToolResult(f"Инструмент вернул ошибку: {text[:MCP_MAX_RESULT_LEN]}", True)
    return McpToolResult(text[:MCP_MAX_RESULT_LEN], False)


MCP_HTTP_CLIENT_LIMIT = 32


@dataclass
class McpHttpClientEntry:
    client: httpx2.AsyncClient
    borrowers: int = 0
    retiring: bool = False


_http_clients: dict[tuple, McpHttpClientEntry] = {}
_http_clients_lock = asyncio.Lock()


def _client_key(server_url: str, headers: dict[str, str]) -> tuple:
    return (server_url, tuple(sorted(headers.items())))


@asynccontextmanager
async def shared_http_client(
    server_url: str,
    headers: dict[str, str],
    timeout: float,
) -> AsyncIterator[httpx2.AsyncClient]:
    key = _client_key(server_url, headers)
    evicted = None
    async with _http_clients_lock:
        entry = _http_clients.get(key)
        if entry is not None and entry.retiring:
            raise McpClientError("Подключение к MCP-серверу завершается")
        if entry is None or entry.client.is_closed:
            if entry is not None:
                if entry.borrowers:
                    raise McpClientError("Подключение к MCP-серверу закрыто")
                del _http_clients[key]
            idle_key = None
            if len(_http_clients) >= MCP_HTTP_CLIENT_LIMIT:
                idle_key = next((k for k, item in _http_clients.items() if not item.borrowers), None)
                if idle_key is None:
                    raise McpClientError("Достигнут предел одновременных подключений к MCP-серверам")
            entry = McpHttpClientEntry(_no_redirect_http_client(headers=headers, timeout=httpx2.Timeout(timeout)))
            if idle_key is not None:
                evicted = _http_clients.pop(idle_key).client
            _http_clients[key] = entry
        entry.borrowers += 1
    try:
        if evicted is not None:
            await evicted.aclose()
        yield entry.client
    finally:
        async with _http_clients_lock:
            entry.borrowers -= 1
            close = entry.retiring and not entry.borrowers
            if close:
                del _http_clients[key]
        if close:
            await entry.client.aclose()


async def close_mcp_http_clients() -> None:
    async with _http_clients_lock:
        clients = []
        for key, entry in list(_http_clients.items()):
            entry.retiring = True
            if not entry.borrowers:
                clients.append(entry.client)
                del _http_clients[key]
    for client in clients:
        if not client.is_closed:
            await client.aclose()


def default_mode(transport: McpTransportEnum) -> str:
    return "legacy" if transport == McpTransportEnum.SSE else "auto"


class McpClientService:
    @staticmethod
    @asynccontextmanager
    async def _connect(
        server_url: str,
        transport: McpTransportEnum,
        headers: dict[str, str],
        timeout: float,
        mode: str,
    ) -> AsyncIterator[Client]:
        async with AsyncExitStack() as stack:
            if transport == McpTransportEnum.SSE:
                transport_cm = sse_client(
                    server_url,
                    headers=headers,
                    timeout=timeout,
                    httpx_client_factory=_no_redirect_http_client,
                )
            else:
                http_client = await stack.enter_async_context(shared_http_client(server_url, headers, timeout))
                transport_cm = streamable_http_client(server_url, http_client=http_client)
            client = await stack.enter_async_context(
                Client(
                    transport_cm,
                    mode=mode,
                    cache=None,
                    input_required_max_rounds=0,
                )
            )
            client.session._output_schema_validator = lambda name, schema: LocalToolValidator(schema)
            yield client

    async def _run(
        self,
        server_url: str,
        transport: McpTransportEnum,
        headers: dict[str, str],
        op,
        timeout: float,
        mode: str,
    ):
        async with asyncio.timeout(timeout):
            await _assert_url_allowed(server_url)
            async with self._connect(server_url, transport, headers, MCP_CONNECT_TIMEOUT, mode) as client:
                return await op(client)

    async def _discover(
        self,
        server_url: str,
        transport: McpTransportEnum,
        headers: dict[str, str],
        timeout: float,
        mode: str,
    ):
        return await self._run(server_url, transport, headers, self._list_all_tools, timeout, mode)

    @staticmethod
    async def _list_all_tools(client: Client):
        result = await client.list_tools()
        tools = list(result.tools)
        cursor = result.next_cursor
        seen = set()
        while cursor is not None:
            if cursor in seen or len(seen) >= MCP_MAX_TOOLS or len(tools) >= MCP_MAX_TOOLS:
                raise McpClientError(f"Сократите каталог MCP-сервера до {MCP_MAX_TOOLS} инструментов")
            seen.add(cursor)
            page = await client.list_tools(cursor=cursor)
            tools.extend(page.tools)
            cursor = page.next_cursor
        if len(tools) > MCP_MAX_TOOLS:
            raise McpClientError(f"Сократите каталог MCP-сервера до {MCP_MAX_TOOLS} инструментов")
        return result.model_copy(update={"tools": tools, "next_cursor": None})

    async def discover_tools(
        self,
        server_url: str,
        transport: McpTransportEnum,
        headers: dict[str, str],
        timeout: float = MCP_CONNECT_TIMEOUT,
    ) -> list[dict]:
        mode = default_mode(transport)
        try:
            async with asyncio.timeout(timeout):
                try:
                    result = await self._discover(server_url, transport, headers, timeout, mode)
                except McpUrlNotAllowedError:
                    raise
                except Exception:
                    if mode != "auto":
                        raise
                    result = await self._discover(server_url, transport, headers, timeout, "legacy")
        except McpUrlNotAllowedError:
            raise
        except Exception as e:
            raise McpClientError(f"failed to list tools: {type(e).__name__}: {e}") from e

        tools = []
        if len(result.tools) > MCP_MAX_TOOLS:
            raise McpClientError("Сократите каталог MCP-сервера до 50 инструментов")
        for tool in result.tools:
            if not is_valid_tool_name(tool.name):
                continue
            output_schema = _field(tool, "output_schema", "outputSchema")
            if output_schema is not None:
                sanitize_tool_schema(output_schema)
            tools.append(
                {
                    "name": tool.name,
                    "description": _sanitize_description(tool.description or ""),
                    "parameters": sanitize_tool_schema(_field(tool, "input_schema", "inputSchema")),
                    "annotations": _tool_annotations(tool),
                }
            )
        return tools

    async def call_tool(
        self,
        server_url: str,
        transport: McpTransportEnum,
        headers: dict[str, str],
        name: str,
        arguments: dict,
        is_current: Callable[[], bool],
        writes_external: bool,
    ) -> McpToolResult | None:
        attempted = False

        async def op(client: Client):
            nonlocal attempted
            listing = await self._list_all_tools(client)
            offered = [tool for tool in listing.tools if tool.name == name]
            if len(offered) != 1:
                raise McpClientError("Инструмент больше недоступен")
            if (mcp_writes_external(_tool_annotations(offered[0])) is not False) != writes_external:
                raise McpClientError("Права инструмента изменились после подключения")
            LocalToolValidator(_field(offered[0], "input_schema", "inputSchema")).validate_arguments(arguments)
            output_schema = _field(offered[0], "output_schema", "outputSchema")
            if output_schema is not None:
                LocalToolValidator(output_schema)
            if not is_current():
                return None
            try:
                attempted = True
                return await client.session.call_tool(name, arguments, read_timeout_seconds=float(MCP_CALL_TIMEOUT))
            except Exception as exc:
                raise McpToolExecutionError(f"tool call outcome unknown: {type(exc).__name__}") from exc

        try:
            result = await self._run(server_url, transport, headers, op, MCP_CALL_TIMEOUT, default_mode(transport))
            return _result_to_text(result) if result is not None else None
        except McpToolExecutionError, McpUrlNotAllowedError:
            raise
        except Exception as e:
            if attempted:
                raise McpToolExecutionError(f"tool call outcome unknown: {type(e).__name__}") from e
            raise McpClientError(f"tool call failed: {type(e).__name__}: {e}") from e


def get_mcp_client_service() -> McpClientService:
    return McpClientService()
