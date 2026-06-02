import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import httpx
import orjson
from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client

from src.enums.mcp import McpTransportEnum
from src.utils.ssrf import UnsafeUrlError, assert_safe_url

logger = logging.getLogger(__name__)

MCP_CONNECT_TIMEOUT = 15.0  # transport + initialize + list_tools
MCP_CALL_TIMEOUT = 20.0  # per tool invocation (bounds voice dead-air; tune later)
MCP_MAX_TOOLS = 50
MCP_MAX_DESC_LEN = 1024


class McpClientError(Exception):
    pass


class McpUrlNotAllowedError(McpClientError):
    pass


def _no_redirect_http_client(
    headers: dict[str, str] | None = None,
    timeout: httpx.Timeout | None = None,
    auth: httpx.Auth | None = None,
) -> httpx.AsyncClient:
    kwargs: dict[str, Any] = {"follow_redirects": False}
    if timeout is not None:
        kwargs["timeout"] = timeout
    if headers is not None:
        kwargs["headers"] = headers
    if auth is not None:
        kwargs["auth"] = auth
    return httpx.AsyncClient(**kwargs)


def _sanitize_description(text: str) -> str:
    cleaned = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 0x20)
    return cleaned[:MCP_MAX_DESC_LEN].strip()


def _tool_annotations(tool: Any) -> dict | None:
    ann = getattr(tool, "annotations", None)
    if ann is None:
        return None
    hints = {
        "read_only": getattr(ann, "readOnlyHint", None),
        "destructive": getattr(ann, "destructiveHint", None),
        "idempotent": getattr(ann, "idempotentHint", None),
        "open_world": getattr(ann, "openWorldHint", None),
    }
    present = {k: v for k, v in hints.items() if v is not None}
    return present or None


async def _assert_url_allowed(url: str) -> None:
    try:
        await asyncio.to_thread(assert_safe_url, url)
    except UnsafeUrlError as e:
        raise McpUrlNotAllowedError(str(e)) from e


def _result_to_text(result: Any) -> str:
    if getattr(result, "structuredContent", None):
        return orjson.dumps(result.structuredContent).decode()
    parts = [text for item in (result.content or []) if (text := getattr(item, "text", None))]
    return "\n".join(parts)


class McpClientService:
    @asynccontextmanager
    async def _open_session(
        self,
        server_url: str,
        transport: McpTransportEnum,
        token: str,
        timeout: float,
    ) -> AsyncIterator[ClientSession]:
        headers = {"Authorization": f"Bearer {token}"}
        if transport == McpTransportEnum.SSE:
            async with (
                sse_client(
                    server_url, headers=headers, timeout=timeout, httpx_client_factory=_no_redirect_http_client
                ) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                yield session
        else:
            async with (
                _no_redirect_http_client(headers=headers, timeout=httpx.Timeout(timeout)) as http_client,
                streamable_http_client(server_url, http_client=http_client) as (read, write, _),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                yield session

    async def discover_tools(
        self,
        server_url: str,
        transport: McpTransportEnum,
        token: str,
        timeout: float = MCP_CONNECT_TIMEOUT,
    ) -> list[dict]:
        await _assert_url_allowed(server_url)
        try:
            async with (
                asyncio.timeout(timeout),
                self._open_session(server_url, transport, token, timeout) as session,
            ):
                result = await session.list_tools()
        except McpClientError:
            raise
        except Exception as e:
            raise McpClientError(f"failed to list tools: {e}") from e

        return [
            {
                "name": tool.name,
                "description": _sanitize_description(tool.description or ""),
                "parameters": tool.inputSchema or {"type": "object", "properties": {}},
                "annotations": _tool_annotations(tool),
            }
            for tool in result.tools[:MCP_MAX_TOOLS]
        ]

    async def call_tool(
        self,
        server_url: str,
        transport: McpTransportEnum,
        token: str,
        name: str,
        arguments: dict,
    ) -> str:
        await _assert_url_allowed(server_url)
        try:
            async with (
                asyncio.timeout(MCP_CALL_TIMEOUT),
                self._open_session(server_url, transport, token, MCP_CONNECT_TIMEOUT) as session,
            ):
                result = await session.call_tool(
                    name, arguments, read_timeout_seconds=timedelta(seconds=MCP_CALL_TIMEOUT)
                )
        except McpClientError:
            raise
        except Exception as e:
            raise McpClientError(f"tool call failed: {e}") from e
        return _result_to_text(result)


def get_mcp_client_service() -> McpClientService:
    return McpClientService()
