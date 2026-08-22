import asyncio
import logging
from collections import Counter
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import select

from src.enums.integration import IntegrationStatusEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.readback import (
    MAX_READBACK_REFUSALS,
    READBACK_REQUIRED_MESSAGE,
    READBACK_WINDOW_TURNS,
    missing_readbacks,
)
from src.handlers.call_helpers.test_mode import (
    DESTRUCTIVE_REFUSED_MESSAGE,
    MCP_WRITE_REFUSED_MESSAGE,
    mark_test_arguments,
)
from src.handlers.call_helpers.tool_classification import classify_tools
from src.handlers.call_helpers.write_ledger import (
    IN_FLIGHT_FAILED_MESSAGE,
    UNCONFIRMED_WRITE_MESSAGE,
    WriteLedger,
    write_key,
)
from src.infrastructure.db import db_context
from src.integrations import registry as integration_registry
from src.integrations.base import IntegrationOutcome, IntegrationTransientError
from src.integrations.crypto import get_default_crypto
from src.integrations.dispatch import dispatch_integration_tool
from src.models.integration import IntegrationConnection
from src.models.mcp import McpConnection
from src.schemas.call import AssistantConfig
from src.services.knowledge import KnowledgeService
from src.services.mcp import connection_auth_headers
from src.services.mcp_client import McpClientError, get_mcp_client_service

logger = logging.getLogger(__name__)


# Per-connection prefix namespaces MCP tools so two connections (or an MCP tool and a
# builtin/custom tool) can't collide. Reversed at dispatch by matching the connection id.
MCP_TOOL_PREFIX = "mcp_"
# Tight timeout for the call-setup tools/list fetch so a slow/dead MCP server can't stall a call.
MCP_DISCOVER_TIMEOUT = 5.0
MCP_MAX_CONNECTIONS = 5
MCP_UNREACHABLE_MESSAGE = "Сейчас это не получилось — попробуйте, пожалуйста, чуть позже."


def retain_read_tool_defs(tools: list[dict], writes: frozenset[str], unknown: frozenset[str]) -> list[dict]:
    return [
        tool
        for tool in tools
        if (name := tool.get("name") or "")
        and name != FILE_SEARCH_TOOL_NAME
        and name not in writes
        and name not in unknown
    ]


def _mcp_prefix(connection_id: UUID) -> str:
    return f"{MCP_TOOL_PREFIX}{connection_id.hex[:8]}_"


def _mcp_writes_external(annotations: dict | None) -> bool | None:
    if not annotations:
        return None
    if annotations.get("destructive") is True:
        return True
    read_only = annotations.get("read_only")
    return None if read_only is None else not read_only


FILE_SEARCH_TOOL_NAME = "file_search"


@dataclass
class ToolContext:
    assistant_config: AssistantConfig
    assistant_id: UUID
    session_id: str
    caller_phone: str | None = None
    test_mode: bool = False


@dataclass
class ToolDispatcher:
    ctx: ToolContext
    transcript: list[MessageInput]
    has_knowledge: bool = field(default=False, init=False)
    knowledge_checked: bool = field(default=False, init=False)
    vector_store_id: str | None = field(default=None, init=False)
    ledger: WriteLedger = field(default_factory=WriteLedger, init=False)
    readback_refusals: dict[str, int] = field(default_factory=dict, init=False)
    mcp_discovered: dict[UUID, list[dict]] = field(default_factory=dict, init=False)
    tool_metrics: Counter = field(default_factory=Counter, init=False)
    read_tool_defs: list[dict] = field(default_factory=list, init=False)
    write_tools: frozenset[str] = field(default=frozenset(), init=False)
    unknown_tools: frozenset[str] = field(default=frozenset(), init=False)
    generation: int = field(default=0, init=False)

    def retarget(self, ctx: ToolContext) -> None:
        self.ctx = ctx
        self.generation += 1
        self.has_knowledge = False
        self.knowledge_checked = False
        self.vector_store_id = None

    async def build_tools(self) -> list[dict]:
        tools: list[dict] = []

        if await self.check_knowledge() and self.vector_store_id:
            tools.append(file_search_realtime(self.vector_store_id))

        tools.extend(
            {**_to_realtime(tool_def), "writes_external": tool_def.writes_external}
            for tool_def in await self._integration_tool_definitions()
        )
        tools.extend(await self._mcp_tool_definitions())

        classified = classify_tools(tools)
        self.write_tools |= classified.writes
        self.unknown_tools |= classified.unknown
        self.read_tool_defs = retain_read_tool_defs(tools, self.write_tools, self.unknown_tools)
        return tools

    async def prewarm(self, config: AssistantConfig) -> None:
        try:
            connections = await self._load_mcp_connections(config)
        except Exception as e:
            logger.warning(f"Session {self.ctx.session_id} - mcp prewarm lookup failed: {e}")
            return
        await asyncio.gather(*(self._discover_mcp_tools(conn) for conn in connections[:MCP_MAX_CONNECTIONS]))

    async def _load_mcp_connections(self, config: AssistantConfig) -> list[McpConnection]:
        allowlist = config.enabled_mcp_connection_ids
        if allowlist is not None and not allowlist:
            return []
        async with db_context() as db:
            stmt = (
                select(McpConnection)
                .where(McpConnection.workspace_id == config.workspace_id)
                .order_by(McpConnection.created_at)
            )
            if allowlist is not None:
                stmt = stmt.where(McpConnection.id.in_(allowlist))
            result = await db.execute(stmt)
            return list(result.scalars().all())

    async def _mcp_tool_definitions(self) -> list[dict]:
        try:
            connections = await self._load_mcp_connections(self.ctx.assistant_config)
        except Exception as e:
            logger.warning(f"Session {self.ctx.session_id} - mcp connection lookup failed: {e}")
            return []

        if len(connections) > MCP_MAX_CONNECTIONS:
            logger.warning(
                f"Session {self.ctx.session_id} - {len(connections)} mcp connections, "
                f"probing the first {MCP_MAX_CONNECTIONS}"
            )
            connections = connections[:MCP_MAX_CONNECTIONS]

        discovered_per_connection = await asyncio.gather(*(self._discover_mcp_tools(conn) for conn in connections))

        tools: list[dict] = []
        for conn, discovered in zip(connections, discovered_per_connection, strict=True):
            prefix = _mcp_prefix(conn.id)
            tools.extend(
                {
                    "type": "function",
                    "name": prefix + tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get("parameters") or {"type": "object", "properties": {}},
                    "writes_external": _mcp_writes_external(tool.get("annotations")),
                }
                for tool in discovered
            )
        return tools

    async def _discover_mcp_tools(self, conn: McpConnection) -> list[dict]:
        if (cached := self.mcp_discovered.get(conn.id)) is not None:
            return cached
        try:
            discovered = await get_mcp_client_service().discover_tools(
                conn.server_url,
                conn.transport,
                connection_auth_headers(conn, get_default_crypto()),
                timeout=MCP_DISCOVER_TIMEOUT,
            )
        except Exception as e:
            logger.warning(f"Session {self.ctx.session_id} - mcp discover failed for {conn.id}: {e}")
            return []
        self.mcp_discovered[conn.id] = discovered
        return discovered

    def _meter_tool(self, tool_name: str, outcome: IntegrationOutcome | None) -> None:
        if outcome is None:
            return
        if outcome.wrote:
            kind = "write"
        elif outcome.readback_missing:
            kind = "readback"
        elif outcome.action_blocked:
            kind = "blocked"
        elif outcome.failed:
            kind = "failed"
        else:
            kind = "ok"
        self.tool_metrics[f"{tool_name}:{kind}"] += 1

    def drain_tool_metrics(self) -> dict[str, int]:
        counted = dict(self.tool_metrics)
        self.tool_metrics.clear()
        return counted

    async def execute_mcp_tool(self, tool_name: str, arguments: dict) -> IntegrationOutcome | None:
        outcome = await self._execute_mcp_tool(tool_name, arguments)
        self._meter_tool(tool_name, outcome)
        return outcome

    async def _execute_mcp_tool(self, tool_name: str, arguments: dict) -> IntegrationOutcome | None:
        if not tool_name or not tool_name.startswith(MCP_TOOL_PREFIX):
            return None

        is_write = tool_name in self.write_tools
        if self.ctx.test_mode and is_write:
            logger.info(f"Session {self.ctx.session_id} - refusing MCP write '{tool_name}' in test mode")
            return IntegrationOutcome.blocked(MCP_WRITE_REFUSED_MESSAGE)

        try:
            connections = await self._load_mcp_connections(self.ctx.assistant_config)
        except Exception as e:
            logger.warning(f"Session {self.ctx.session_id} - mcp connection lookup failed: {e}")
            return None

        match = next((c for c in connections if tool_name.startswith(_mcp_prefix(c.id))), None)
        if match is None:
            return None
        original = tool_name[len(_mcp_prefix(match.id)) :]

        key, blocked, reserved = await self._guard_write(tool_name, arguments, frozenset())
        if blocked is not None:
            return blocked

        try:
            headers = connection_auth_headers(match, get_default_crypto())
            result = await get_mcp_client_service().call_tool(
                match.server_url,
                match.transport,
                headers,
                original,
                arguments,
            )
        except McpClientError as e:
            logger.warning(f"Session {self.ctx.session_id} - mcp tool '{tool_name}' failed: {e}")
            if not reserved:
                return IntegrationOutcome.declined(MCP_UNREACHABLE_MESSAGE)
            self.ledger.settle_unknown(key, UNCONFIRMED_WRITE_MESSAGE)
            return IntegrationOutcome.blocked(UNCONFIRMED_WRITE_MESSAGE)
        except Exception:
            logger.exception(f"Session {self.ctx.session_id} - mcp tool '{tool_name}' raised before the vendor")
            if reserved:
                self.ledger.abandon(key)
            return IntegrationOutcome.declined(MCP_UNREACHABLE_MESSAGE)
        if reserved:
            self.ledger.settle(key, not result.is_error, result.text)
        return IntegrationOutcome(text=result.text, wrote=reserved and not result.is_error)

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
        withheld = []
        for provider in providers:
            spec = integration_registry.get_or_none(provider)
            if spec is None:
                continue
            for tool in spec.tools:
                if self.ctx.test_mode and tool.destructive:
                    withheld.append(tool.name)
                    continue
                tool_defs.append(tool)
        if withheld:
            logger.info(f"Session {self.ctx.session_id} - test mode withholds destructive tools: {sorted(withheld)}")
        return tool_defs

    def _recent_speech(self) -> str:
        said = [m.content for m in self.transcript if m.speaker == SpeakerEnum.ASSISTANT]
        return " ".join(said[-READBACK_WINDOW_TURNS:])

    async def _guard_write(
        self,
        tool_name: str,
        arguments: dict,
        server_supplied: frozenset[str],
    ) -> tuple[str, IntegrationOutcome | None, bool]:
        key = write_key(tool_name, arguments)
        is_write = tool_name in self.write_tools
        declared_write = is_write and tool_name not in self.unknown_tools

        if (previous := self.ledger.replay_of(key)) is not None:
            logger.info(f"Session {self.ctx.session_id} - repeat write '{tool_name}' replayed, vendor not called")
            if self.ledger.outcome_unknown(key):
                return key, IntegrationOutcome.blocked(previous), False
            return key, IntegrationOutcome.written(previous), False

        if (running := self.ledger.in_flight(key)) is not None:
            logger.info(f"Session {self.ctx.session_id} - duplicate '{tool_name}' joined the in-flight call")
            settled = await asyncio.shield(running)
            if settled is None:
                return key, IntegrationOutcome.blocked(IN_FLIGHT_FAILED_MESSAGE), False
            if self.ledger.outcome_unknown(key):
                return key, IntegrationOutcome.blocked(settled), False
            return key, IntegrationOutcome.written(settled), False

        spoken_args = {k: v for k, v in arguments.items() if k not in server_supplied}
        if declared_write and (missing := missing_readbacks(spoken_args, self._recent_speech())):
            self.readback_refusals[key] = seen = self.readback_refusals.get(key, 0) + 1
            if seen <= MAX_READBACK_REFUSALS:
                logger.info(f"Session {self.ctx.session_id} - '{tool_name}' not read back: {missing} — refusing")
                # A nudge, not a veto: the model is meant to read the value back and call again this turn.
                return key, IntegrationOutcome.readback_required(READBACK_REQUIRED_MESSAGE, tuple(missing)), False
            logger.warning(f"Session {self.ctx.session_id} - '{tool_name}' read-back unproven after {seen}; allowing")

        if is_write and self.ledger.at_cap(declared_write):
            logger.warning(f"Session {self.ctx.session_id} - cap reached, refusing '{tool_name}'")
            return key, IntegrationOutcome.blocked(self.ledger.cap_message(declared_write)), False

        if is_write:
            self.ledger.reserve(key, declared_write)
        return key, None, is_write

    @staticmethod
    def _integration_tool(tool_name: str):
        spec = integration_registry.find_by_tool_name(tool_name)
        return next((t for t in (spec.tools if spec else ()) if t.name == tool_name), None)

    def _with_caller_phone(self, tool_name: str, arguments: dict) -> tuple[dict, frozenset[str]]:
        if not self.ctx.caller_phone or arguments.get("phone"):
            return arguments, frozenset()
        tool = self._integration_tool(tool_name)
        properties = (tool.parameters.get("properties") or {}) if tool else {}
        if "phone" not in properties:
            return arguments, frozenset()
        return {**arguments, "phone": self.ctx.caller_phone}, frozenset({"phone"})

    async def execute_integration_tool(self, tool_name: str, arguments: dict) -> IntegrationOutcome | None:
        outcome = await self._execute_integration_tool(tool_name, arguments)
        self._meter_tool(tool_name, outcome)
        return outcome

    async def _execute_integration_tool(self, tool_name: str, arguments: dict) -> IntegrationOutcome | None:
        # None lets caller fall through to custom-tool handling.
        if integration_registry.find_by_tool_name(tool_name) is None:
            return None
        arguments, server_supplied = self._with_caller_phone(tool_name, arguments)
        if self.ctx.test_mode:
            tool = self._integration_tool(tool_name)
            if tool is not None and tool.destructive:
                # Unreachable through build_tools, which withholds these — kept for a name that arrives anyway.
                logger.warning(f"Session {self.ctx.session_id} - refusing destructive '{tool_name}' in test mode")
                return IntegrationOutcome.blocked(DESTRUCTIVE_REFUSED_MESSAGE)
            if tool is not None and tool.writes_external:
                arguments = mark_test_arguments(arguments, tool.parameters.get("properties") or {})
        key, blocked, reserved = await self._guard_write(tool_name, arguments, server_supplied)
        if blocked is not None:
            return blocked
        config = self.ctx.assistant_config
        try:
            outcome = await dispatch_integration_tool(
                workspace_id=config.workspace_id,
                tool_name=tool_name,
                arguments=arguments,
                enabled_connection_ids=config.enabled_integration_connection_ids,
            )
        except IntegrationTransientError as e:
            logger.warning(f"Session {self.ctx.session_id} - integration tool '{tool_name}' transient: {e}")
            if not reserved:
                return IntegrationOutcome.declined(
                    "Сейчас это сделать не получается. Скажи собеседнику прямо и предложи записать просьбу для сотрудника."
                )
            self.ledger.settle_unknown(key, UNCONFIRMED_WRITE_MESSAGE)
            return IntegrationOutcome.blocked(UNCONFIRMED_WRITE_MESSAGE)
        except Exception as e:
            if reserved:
                self.ledger.abandon(key)
            logger.exception(f"Session {self.ctx.session_id} - integration tool '{tool_name}' crashed: {e}")
            return IntegrationOutcome.declined(
                "Сейчас это сделать не получается. Скажи собеседнику прямо и предложи записать просьбу для сотрудника."
            )
        if outcome is None:
            if reserved:
                self.ledger.abandon(key)
            return None
        if reserved:
            self.ledger.settle(key, outcome.wrote, outcome.text)
        if outcome.wrote:
            # The line that makes "did this call actually book anything" answerable from our own data.
            logger.info(
                f"Session {self.ctx.session_id} - integration write: tool={tool_name} ref={outcome.external_ref}"
            )
        return outcome

    async def check_knowledge(self) -> bool:
        if self.knowledge_checked:
            return self.has_knowledge

        try:
            async with db_context() as db:
                ks = KnowledgeService(db)
                self.has_knowledge = await ks.assistant_has_documents(self.ctx.assistant_id)
                if self.has_knowledge:
                    self.vector_store_id = await ks.get_assistant_vector_store_id(self.ctx.assistant_id)
            if self.has_knowledge and not self.vector_store_id:
                logger.warning(
                    f"Session {self.ctx.session_id} - knowledge linked but the vector store is not provisioned yet; "
                    "retrying next turn instead of serving the whole call without file_search"
                )
                return False
            self.knowledge_checked = True
        except Exception:
            logger.warning(f"Session {self.ctx.session_id} - Failed to check knowledge availability")
            self.has_knowledge = False

        return self.has_knowledge


def _to_realtime(tool_def) -> dict:
    return tool_def.to_realtime_format()


def file_search_realtime(store_id: str) -> dict:
    # Yandex quirk: `description` carries the vector_store_id for this special tool.
    return {"type": "function", "name": FILE_SEARCH_TOOL_NAME, "description": store_id, "parameters": {}}
