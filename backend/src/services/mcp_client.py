import asyncio
import logging
import re
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx2
import orjson
from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client

from src.enums.mcp import McpTransportEnum
from src.services.mcp_session_pool import mcp_session_pool
from src.utils.ssrf import UnsafeUrlError, assert_safe_url

logger = logging.getLogger(__name__)

MCP_CONNECT_TIMEOUT = 15.0  # transport + initialize + list_tools
MCP_CALL_TIMEOUT = 12.0
MCP_MAX_TOOLS = 50
MCP_MAX_DESC_LEN = 1024
MCP_MAX_NAME_LEN = 48
MCP_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
MCP_MAX_SCHEMA_BYTES = 8192
MCP_MAX_SCHEMA_DEPTH = 8
MCP_MAX_RESULT_LEN = 8192


class McpClientError(Exception):
    pass


class McpUrlNotAllowedError(McpClientError):
    pass


def _no_redirect_http_client(
    headers: dict[str, str] | None = None,
    timeout: httpx2.Timeout | None = None,
    auth: httpx2.Auth | None = None,
) -> httpx2.AsyncClient:
    kwargs: dict[str, Any] = {"follow_redirects": False}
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


class McpClientService:
    @staticmethod
    def _session_factory(
        server_url: str,
        transport: McpTransportEnum,
        headers: dict[str, str],
        timeout: float,
    ) -> Callable[[], AbstractAsyncContextManager[ClientSession]]:
        @asynccontextmanager
        async def open_session() -> AsyncIterator[ClientSession]:
            if transport == McpTransportEnum.SSE:
                async with (
                    sse_client(
                        server_url, headers=headers, timeout=timeout, httpx_client_factory=_no_redirect_http_client
                    ) as (read, write),
                    ClientSession(read, write) as session,
                ):
                    yield session
            else:
                async with (
                    _no_redirect_http_client(headers=headers, timeout=httpx2.Timeout(timeout)) as http_client,
                    streamable_http_client(server_url, http_client=http_client) as (read, write),
                    ClientSession(read, write) as session,
                ):
                    yield session

        return open_session

    async def _run(
        self,
        server_url: str,
        transport: McpTransportEnum,
        headers: dict[str, str],
        op,
        timeout: float,
    ):
        factory = self._session_factory(server_url, transport, headers, MCP_CONNECT_TIMEOUT)
        async with asyncio.timeout(timeout):
            await _assert_url_allowed(server_url)
            return await mcp_session_pool.run(server_url, transport, headers, factory, op, timeout)

    async def discover_tools(
        self,
        server_url: str,
        transport: McpTransportEnum,
        headers: dict[str, str],
        timeout: float = MCP_CONNECT_TIMEOUT,
    ) -> list[dict]:
        try:
            result = await self._run(server_url, transport, headers, lambda s: s.list_tools(), timeout)
        except McpClientError:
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
        def op(session: ClientSession):
            return session.call_tool(name, arguments, read_timeout_seconds=float(MCP_CALL_TIMEOUT))

        try:
            result = await self._run(server_url, transport, headers, op, MCP_CALL_TIMEOUT)
        except McpClientError:
            raise
        except Exception as e:
            raise McpClientError(f"tool call failed: {type(e).__name__}: {e}") from e
        return _result_to_text(result)


def get_mcp_client_service() -> McpClientService:
    return McpClientService()
