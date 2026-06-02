import logging
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from sqlalchemy import select

from src.ai.tool_definitions import (
    END_CALL,
    SCHEDULE_CALLBACK,
    SEND_NOTIFICATION_EMAIL,
    TRANSFER_TO_HUMAN,
    build_transfer_to_assistant_tool,
)
from src.enums.assistant import BuiltinToolEnum
from src.enums.integration import IntegrationStatusEnum
from src.infrastructure.db import db_context
from src.integrations import registry as integration_registry
from src.integrations.crypto import get_default_crypto
from src.integrations.dispatch import dispatch_integration_tool
from src.models.integration import IntegrationConnection
from src.models.mcp import McpConnection
from src.schemas.call import AssistantConfig
from src.services.custom_tool import CustomToolService, ToolExecutionResult, get_custom_tool_service
from src.services.knowledge import KnowledgeService
from src.services.mcp_client import McpClientError, get_mcp_client_service

logger = logging.getLogger(__name__)

ToolFormat = Literal["realtime", "responses"]

# Per-connection prefix namespaces MCP tools so two connections (or an MCP tool and a
# builtin/custom tool) can't collide. Reversed at dispatch by matching the connection id.
MCP_TOOL_PREFIX = "mcp_"
# Tight timeout for the call-setup tools/list fetch so a slow/dead MCP server can't stall a call.
MCP_DISCOVER_TIMEOUT = 5.0


def _mcp_prefix(connection_id: UUID) -> str:
    return f"{MCP_TOOL_PREFIX}{connection_id.hex[:8]}_"


def tool_names_from_realtime_tools(tools: list[dict]) -> frozenset[str]:
    names = set()
    for tool in tools:
        name = tool.get("name") or (tool.get("function") or {}).get("name")
        if name:
            names.add(name)
    return frozenset(names)


# Yandex reserves this name; realtime repurposes `description` to carry vector_store_id.
FILE_SEARCH_TOOL_NAME = "file_search"
# Top-K chunks injected into the response prompt; tighter than the analytical search default (5)
# to keep per-turn token budget bounded during live generation.
FILE_SEARCH_MAX_RESULTS = 3


@dataclass
class ToolContext:
    assistant_config: AssistantConfig
    assistant_id: UUID
    session_id: str


@dataclass
class ToolDispatcher:
    ctx: ToolContext
    has_knowledge: bool = field(default=False, init=False)
    knowledge_checked: bool = field(default=False, init=False)
    vector_store_id: str | None = field(default=None, init=False)
    custom_tool_service: CustomToolService = field(init=False)

    def __post_init__(self) -> None:
        self.custom_tool_service = get_custom_tool_service()

    @property
    def file_search_available(self) -> bool:
        # Mirror build_tools' gate so the prompt hint never tells the model to call an unattached file_search.
        return self.has_knowledge and self.vector_store_id is not None

    async def build_tools(self, fmt: ToolFormat, include_twilio_tools: bool = False) -> list[dict]:
        config = self.ctx.assistant_config
        tools: list[dict] = [_to_realtime(END_CALL)]

        if include_twilio_tools:
            enabled = config.enabled_builtin_tools
            if BuiltinToolEnum.TRANSFER in enabled:
                tools.append(_to_realtime(TRANSFER_TO_HUMAN))
            if BuiltinToolEnum.SCHEDULE_CALLBACK in enabled:
                tools.append(_to_realtime(SCHEDULE_CALLBACK))
            if BuiltinToolEnum.SEND_NOTIFICATION_EMAIL in enabled:
                tools.append(_to_realtime(SEND_NOTIFICATION_EMAIL))

        if config.teammates:
            tools.append(build_transfer_to_assistant_tool([t.name for t in config.teammates]))

        if await self.check_knowledge() and self.vector_store_id:
            tools.append(
                _file_search_realtime(self.vector_store_id)
                if fmt == "realtime"
                else _file_search_responses(self.vector_store_id)
            )

        for tool in config.tools:
            if tool.get("type") == "function" and "function" in tool:
                # Flatten chat-completions envelope for realtime/responses.
                func = tool["function"]
                tools.append(
                    {
                        "type": "function",
                        "name": func["name"],
                        "description": func.get("description", ""),
                        "parameters": func.get("parameters", {}),
                    }
                )
            else:
                tools.append(tool)

        tools.extend(_to_realtime(tool_def) for tool_def in await self._integration_tool_definitions())
        tools.extend(await self._mcp_tool_definitions())

        return tools

    async def _load_mcp_connections(self) -> list[McpConnection]:
        config = self.ctx.assistant_config
        allowlist = config.enabled_mcp_connection_ids
        if allowlist is not None and not allowlist:
            return []
        async with db_context() as db:
            stmt = select(McpConnection).where(McpConnection.workspace_id == config.workspace_id)
            if allowlist is not None:
                stmt = stmt.where(McpConnection.id.in_(allowlist))
            result = await db.execute(stmt)
            return list(result.scalars().all())

    async def _mcp_tool_definitions(self) -> list[dict]:
        try:
            connections = await self._load_mcp_connections()
        except Exception as e:
            logger.warning(f"Session {self.ctx.session_id} - mcp connection lookup failed: {e}")
            return []

        tools: list[dict] = []
        for conn in connections:
            prefix = _mcp_prefix(conn.id)
            discovered = await self._discover_mcp_tools(conn)
            tools.extend(
                {
                    "type": "function",
                    "name": prefix + tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get("parameters") or {"type": "object", "properties": {}},
                }
                for tool in discovered
            )
        return tools

    async def _discover_mcp_tools(self, conn: McpConnection) -> list[dict]:
        try:
            token = get_default_crypto().decrypt_string(conn.encrypted_credentials, version=conn.encryption_key_version)
            return await get_mcp_client_service().discover_tools(
                conn.server_url,
                conn.transport,
                token,
                timeout=MCP_DISCOVER_TIMEOUT,
            )
        except Exception as e:
            logger.warning(f"Session {self.ctx.session_id} - mcp discover failed for {conn.id}: {e}")
            return []

    async def execute_mcp_tool(self, tool_name: str, arguments: dict) -> str | None:
        if not tool_name or not tool_name.startswith(MCP_TOOL_PREFIX):
            return None

        try:
            connections = await self._load_mcp_connections()
        except Exception as e:
            logger.warning(f"Session {self.ctx.session_id} - mcp connection lookup failed: {e}")
            return None

        for conn in connections:
            prefix = _mcp_prefix(conn.id)
            if not tool_name.startswith(prefix):
                continue
            original = tool_name[len(prefix) :]
            token = get_default_crypto().decrypt_string(conn.encrypted_credentials, version=conn.encryption_key_version)
            try:
                return await get_mcp_client_service().call_tool(
                    conn.server_url, conn.transport, token, original, arguments
                )
            except McpClientError as e:
                logger.warning(f"Session {self.ctx.session_id} - mcp tool '{tool_name}' failed: {e}")
                return "Не удалось обратиться к внешнему инструменту. Попробуйте чуть позже."

        return None

    async def _integration_tool_definitions(self) -> list:
        # Swallow failures — integrations are supplementary, not load-bearing.
        config = self.ctx.assistant_config
        allowlist = config.enabled_integration_connection_ids
        if allowlist is not None and not allowlist:
            return []

        try:
            async with db_context() as db:
                stmt = select(IntegrationConnection.provider).where(
                    IntegrationConnection.workspace_id == config.workspace_id,
                    IntegrationConnection.status == IntegrationStatusEnum.ACTIVE,
                )
                if allowlist is not None:
                    stmt = stmt.where(IntegrationConnection.id.in_(allowlist))
                result = await db.execute(stmt.distinct())
                providers = [row[0] for row in result.all()]
        except Exception as e:
            logger.warning(f"Session {self.ctx.session_id} - integration tool lookup failed: {e}")
            return []

        tool_defs = []
        for provider in providers:
            spec = integration_registry.get_or_none(provider)
            if spec is None:
                continue
            tool_defs.extend(spec.tools)
        return tool_defs

    async def execute_integration_tool(self, tool_name: str, arguments: dict) -> str | None:
        # None lets caller fall through to custom-tool handling.
        if integration_registry.find_by_tool_name(tool_name) is None:
            return None
        config = self.ctx.assistant_config
        try:
            return await dispatch_integration_tool(
                workspace_id=config.workspace_id,
                tool_name=tool_name,
                arguments=arguments,
                enabled_connection_ids=config.enabled_integration_connection_ids,
            )
        except Exception as e:
            logger.exception(f"Session {self.ctx.session_id} - integration tool '{tool_name}' crashed: {e}")
            return "Не удалось обратиться к внешней системе. Попробуйте чуть позже."

    async def check_knowledge(self) -> bool:
        if self.knowledge_checked:
            return self.has_knowledge

        self.knowledge_checked = True

        try:
            async with db_context() as db:
                ks = KnowledgeService(db)
                self.has_knowledge = await ks.assistant_has_documents(self.ctx.assistant_id)
                if self.has_knowledge:
                    self.vector_store_id = await ks.get_assistant_vector_store_id(self.ctx.assistant_id)
        except Exception:
            logger.warning(f"Session {self.ctx.session_id} - Failed to check knowledge availability")
            self.has_knowledge = False

        return self.has_knowledge

    async def execute_custom_tool(
        self,
        tool_name: str,
        tool_call_id: str,
        arguments: dict,
    ) -> ToolExecutionResult | None:
        tool_def = CustomToolService.find_tool_config(tool_name, self.ctx.assistant_config.tools)

        if tool_def is None or tool_def.server is None:
            return None

        logger.info(f"Session {self.ctx.session_id} - Executing custom tool '{tool_name}' via {tool_def.server.url}")
        return await self.custom_tool_service.execute(
            tool_name=tool_name,
            tool_call_id=tool_call_id,
            arguments=arguments,
            server=tool_def.server,
            call_id=self.ctx.session_id,
        )


def _to_realtime(tool_def) -> dict:
    return tool_def.to_realtime_format()


def _file_search_realtime(store_id: str) -> dict:
    # Yandex quirk: `description` carries the vector_store_id for this special tool.
    return {"type": "function", "name": FILE_SEARCH_TOOL_NAME, "description": store_id, "parameters": {}}


def _file_search_responses(store_id: str) -> dict:
    return {
        "type": FILE_SEARCH_TOOL_NAME,
        "vector_store_ids": [store_id],
        "max_num_results": FILE_SEARCH_MAX_RESULTS,
    }
