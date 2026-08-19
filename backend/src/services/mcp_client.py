import asyncio
import logging
import re
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx2
import orjson
from mcp import Client
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client

from src.enums.mcp import McpTransportEnum
from src.utils.ssrf import SafeResolvingTransport, UnsafeUrlError, assert_safe_url

logger = logging.getLogger(__name__)

MCP_CONNECT_TIMEOUT = 15.0  # transport + version negotiation + list_tools
MCP_CALL_TIMEOUT = 12.0
MCP_MAX_TOOLS = 50
MCP_MAX_DESC_LEN = 1024
MCP_MAX_NAME_LEN = 48
MCP_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
MCP_MAX_SCHEMA_BYTES = 8192
MCP_MAX_SCHEMA_DEPTH = 8
MCP_MAX_RESULT_LEN = 8192
MCP_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class McpClientError(Exception):
    pass


class McpUrlNotAllowedError(McpClientError):
    pass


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
        "transport": SafeResolvingTransport(),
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


def _sanitize_schema(node: Any, depth: int = 0) -> Any:
    if depth > MCP_MAX_SCHEMA_DEPTH:
        return None
    if isinstance(node, str):
        return _strip_control_chars(node)[:MCP_MAX_DESC_LEN]
    if isinstance(node, list):
        return [cleaned for item in node if (cleaned := _sanitize_schema(item, depth + 1)) is not None]
    if isinstance(node, dict):
        return {
            str(key)[:MCP_MAX_DESC_LEN]: cleaned
            for key, value in node.items()
            if (cleaned := _sanitize_schema(value, depth + 1)) is not None
        }
    return node


def sanitize_tool_schema(schema: Any) -> dict:
    empty = {"type": "object", "properties": {}}
    if not isinstance(schema, dict):
        return empty
    cleaned = _sanitize_schema(schema)
    if not isinstance(cleaned, dict) or not cleaned or len(orjson.dumps(cleaned)) > MCP_MAX_SCHEMA_BYTES:
        return empty
    return cleaned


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
    if structured:
        text = orjson.dumps(structured).decode()
    else:
        parts = [part for item in (result.content or []) if (part := getattr(item, "text", None))]
        text = "\n".join(parts)
    if _field(result, "is_error", "isError") is True:
        return McpToolResult(f"Инструмент вернул ошибку: {text[:MCP_MAX_RESULT_LEN]}", True)
    return McpToolResult(text[:MCP_MAX_RESULT_LEN], False)


MCP_HTTP_CLIENT_LIMIT = 32

_http_clients: dict[tuple, httpx2.AsyncClient] = {}
_http_clients_lock = asyncio.Lock()


def _client_key(server_url: str, headers: dict[str, str]) -> tuple:
    return (server_url, tuple(sorted(headers.items())))


async def shared_http_client(server_url: str, headers: dict[str, str], timeout: float) -> httpx2.AsyncClient:
    key = _client_key(server_url, headers)
    client = _http_clients.get(key)
    if client is not None and not client.is_closed:
        return client

    async with _http_clients_lock:
        existing = _http_clients.get(key)
        if existing is not None and not existing.is_closed:
            return existing
        if len(_http_clients) >= MCP_HTTP_CLIENT_LIMIT:
            # Oldest first. dict.popitem() would evict the entry just inserted and thrash.
            evicted = _http_clients.pop(next(iter(_http_clients)))
            if not evicted.is_closed:
                await evicted.aclose()
        fresh = _no_redirect_http_client(headers=headers, timeout=httpx2.Timeout(timeout))
        _http_clients[key] = fresh
        return fresh


async def close_mcp_http_clients() -> None:
    async with _http_clients_lock:
        clients = list(_http_clients.values())
        _http_clients.clear()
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
                transport_cm = streamable_http_client(
                    server_url,
                    http_client=await shared_http_client(server_url, headers, timeout),
                )
            client = await stack.enter_async_context(
                Client(transport_cm, mode=mode, cache=None, input_required_max_rounds=0)
            )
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
        return await self._run(server_url, transport, headers, lambda c: c.list_tools(), timeout, mode)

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

        return [
            {
                "name": tool.name,
                "description": _sanitize_description(tool.description or ""),
                "parameters": sanitize_tool_schema(_field(tool, "input_schema", "inputSchema")),
                "annotations": _tool_annotations(tool),
            }
            for tool in result.tools[:MCP_MAX_TOOLS]
            if is_valid_tool_name(tool.name)
        ]

    async def call_tool(
        self,
        server_url: str,
        transport: McpTransportEnum,
        headers: dict[str, str],
        name: str,
        arguments: dict,
    ) -> McpToolResult:
        def op(client: Client):
            return client.call_tool(name, arguments, read_timeout_seconds=float(MCP_CALL_TIMEOUT))

        try:
            result = await self._run(server_url, transport, headers, op, MCP_CALL_TIMEOUT, default_mode(transport))
        except McpClientError:
            raise
        except Exception as e:
            raise McpClientError(f"tool call failed: {type(e).__name__}: {e}") from e
        return _result_to_text(result)


def get_mcp_client_service() -> McpClientService:
    return McpClientService()
