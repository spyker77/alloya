import logging
import time
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from sqlalchemy import select

from src.ai.models import DEFAULT_EMBEDDING_MODEL
from src.ai.tool_definitions import (
    END_CALL,
    SCHEDULE_CALLBACK,
    SEARCH_KNOWLEDGE,
    SEND_DTMF,
    SEND_NOTIFICATION_EMAIL,
    SEND_SMS,
    TRANSFER_CALL,
)
from src.enums.assistant import BuiltinToolEnum
from src.enums.billing import CostCategoryEnum
from src.enums.integration import IntegrationStatusEnum
from src.infrastructure.db import db_context
from src.integrations import registry as integration_registry
from src.integrations.dispatch import dispatch_integration_tool
from src.models.integration import IntegrationConnection
from src.schemas.call import AssistantConfig
from src.services.cost_tracking import CostService
from src.services.custom_tool import CustomToolService, ToolExecutionResult, get_custom_tool_service
from src.services.knowledge import KnowledgeService

logger = logging.getLogger(__name__)
ToolFormat = Literal["realtime", "chat"]


@dataclass
class ToolContext:
    assistant_config: AssistantConfig
    assistant_id: UUID
    session_id: str


@dataclass
class ToolDispatcher:
    """Shared tool resolution and execution across handler types.

    Separates *what tools do* (shared) from *how results are delivered* (handler-specific).
    """

    ctx: ToolContext
    has_knowledge: bool = field(default=False, init=False)
    knowledge_checked: bool = field(default=False, init=False)
    custom_tool_service: CustomToolService = field(init=False)

    def __post_init__(self) -> None:
        self.custom_tool_service = get_custom_tool_service()

    async def build_tools(self, fmt: ToolFormat, include_twilio_tools: bool = False) -> list[dict]:
        config = self.ctx.assistant_config
        to_format = _to_realtime if fmt == "realtime" else _to_chat

        tools: list[dict] = [to_format(END_CALL)]

        # Built-in Twilio tools — only for real calls.
        if include_twilio_tools:
            enabled = config.enabled_builtin_tools
            if BuiltinToolEnum.TRANSFER in enabled:
                tools.append(to_format(TRANSFER_CALL))
            if BuiltinToolEnum.DTMF in enabled:
                tools.append(to_format(SEND_DTMF))
            if BuiltinToolEnum.SMS in enabled:
                tools.append(to_format(SEND_SMS))
            if BuiltinToolEnum.SCHEDULE_CALLBACK in enabled:
                tools.append(to_format(SCHEDULE_CALLBACK))
            if BuiltinToolEnum.SEND_NOTIFICATION_EMAIL in enabled:
                tools.append(to_format(SEND_NOTIFICATION_EMAIL))

        if await self.check_knowledge():
            tools.append(to_format(SEARCH_KNOWLEDGE))

        for tool in config.tools:
            if tool.get("type") == "function" and "function" in tool:
                func = tool["function"]
                if fmt == "realtime":
                    tools.append(
                        {
                            "type": "function",
                            "name": func["name"],
                            "description": func.get("description", ""),
                            "parameters": func.get("parameters", {}),
                        }
                    )
                else:
                    # Chat Completions format — pass through as-is.
                    tools.append(tool)
            else:
                tools.append(tool)

        # Integration Hub tools — only providers with an ACTIVE workspace
        # connection. Per-assistant allowlist narrows the set further.
        tools.extend(to_format(tool_def) for tool_def in await self._integration_tool_definitions())

        return tools

    async def _integration_tool_definitions(self) -> list:
        # Failures swallowed — the integration layer is supplementary,
        # not load-bearing for the call.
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
        except Exception as exc:
            logger.warning(f"Session {self.ctx.session_id} - integration tool lookup failed: {exc}")
            return []

        tool_defs = []
        for provider in providers:
            spec = integration_registry.get_or_none(provider)
            if spec is None:
                continue
            tool_defs.extend(spec.tools)
        return tool_defs

    async def execute_integration_tool(
        self,
        tool_name: str,
        arguments: dict,
    ) -> str | None:
        # Returns None when no provider owns tool_name so the caller can
        # fall through to custom-tool handling.
        if integration_registry.find_by_tool_name(tool_name) is None:
            return None
        config = self.ctx.assistant_config
        try:
            async with db_context() as db:
                return await dispatch_integration_tool(
                    db,
                    workspace_id=config.workspace_id,
                    tool_name=tool_name,
                    arguments=arguments,
                    enabled_connection_ids=config.enabled_integration_connection_ids,
                )
        except Exception as exc:
            logger.exception(f"Session {self.ctx.session_id} - integration tool '{tool_name}' crashed: {exc}")
            return "Не удалось обратиться к внешней системе. Попробуйте чуть позже."

    async def check_knowledge(self) -> bool:
        if self.knowledge_checked:
            return self.has_knowledge

        self.knowledge_checked = True

        try:
            async with db_context() as db:
                ks = KnowledgeService(db)
                self.has_knowledge = await ks.assistant_has_documents(self.ctx.assistant_id)
        except Exception:
            logger.warning(f"Session {self.ctx.session_id} - Failed to check knowledge availability")
            self.has_knowledge = False

        return self.has_knowledge

    async def search_knowledge(self, query: str) -> tuple[str, dict | None]:
        t_start = time.monotonic()
        try:
            workspace_id = self.ctx.assistant_config.workspace_id
            call_id = UUID(self.ctx.session_id)

            async with db_context() as db:
                ks = KnowledgeService(db)
                outcome = await ks.search(
                    workspace_id=workspace_id,
                    query=query,
                    limit=3,
                    assistant_id=self.ctx.assistant_id,
                )

            if outcome.embedding_tokens > 0:
                await CostService.record_chat_completion(
                    workspace_id,
                    call_id,
                    CostCategoryEnum.EMBEDDING,
                    DEFAULT_EMBEDDING_MODEL,
                    outcome.embedding_tokens,
                )

            total_ms = round((time.monotonic() - t_start) * 1000.0, 1)
            timing: dict | None = {
                "tool": "search_knowledge",
                "total_ms": total_ms,
                "embedding_ms": outcome.embedding_ms,
                "qdrant_ms": outcome.qdrant_ms,
                "search_total_ms": outcome.total_ms,
            }

            if outcome.results:
                logger.info(f"Session {self.ctx.session_id} - Knowledge search returned {len(outcome.results)} results")
                chunks = [f"[Источник: {r.filename} | Релевантность: {r.score:.0%}]\n{r.text}" for r in outcome.results]
                return "Вот что я нашёл в базе знаний:\n\n" + "\n\n---\n\n".join(chunks), timing

            logger.info(f"Session {self.ctx.session_id} - Knowledge search returned no results")
            return "Я не нашёл конкретной информации об этом в базе знаний.", timing

        except Exception as e:
            logger.exception(f"Session {self.ctx.session_id} - Error in knowledge search")
            total_ms = round((time.monotonic() - t_start) * 1000.0, 1)
            return "У меня сейчас не получается найти эту информацию.", {
                "tool": "search_knowledge",
                "total_ms": total_ms,
                "error": str(e),
            }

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


def _to_chat(tool_def) -> dict:
    return tool_def.to_chat_format()
