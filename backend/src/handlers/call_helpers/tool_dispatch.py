import asyncio
import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

import orjson
from sqlalchemy import select

from src.ai.tool_call_parsing import FILE_SEARCH_TOOL_NAME
from src.enums.assistant import CapabilityIssueEnum
from src.enums.integration import IntegrationStatusEnum
from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.enums.telephony import CallDirectionEnum
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.readback import (
    MAX_READBACK_REFUSALS,
    READBACK_REQUIRED_MESSAGE,
    missing_readbacks,
    retained_assistant_speech,
)
from src.handlers.call_helpers.test_mode import (
    DESTRUCTIVE_REFUSED_MESSAGE,
    MCP_WRITE_REFUSED_MESSAGE,
    mark_test_arguments,
)
from src.handlers.call_helpers.tool_classification import WRITES_EXTERNAL_KEY, classify_tools
from src.handlers.call_helpers.write_ledger import (
    IN_FLIGHT_FAILED_MESSAGE,
    MAX_UNKNOWN_CALLS_PER_CALL,
    MAX_WRITES_PER_CALL,
    UNCONFIRMED_WRITE_MESSAGE,
    WriteLedger,
    write_key,
)
from src.infrastructure.db import db_context
from src.integrations import registry as integration_registry
from src.integrations.base import IntegrationContext, IntegrationOutcome, IntegrationTransientError
from src.integrations.crypto import get_default_crypto
from src.integrations.dispatch import dispatch_integration_tool, prepare_integration_tool, refresh_integration_context
from src.models.integration import IntegrationConnection
from src.models.mcp import McpConnection
from src.schemas.assistant import AssistantCapabilities, CapabilityIssue, ToolCapability
from src.schemas.call import AssistantConfig
from src.services.knowledge import KnowledgeService
from src.services.mcp import connection_auth_headers
from src.services.mcp_client import McpClientError, McpToolExecutionError, get_mcp_client_service, mcp_writes_external
from src.services.mcp_schema import McpArgumentsError, McpSchemaError, validate_tool_arguments, validate_tool_schema

logger = logging.getLogger(__name__)


MCP_TOOL_PREFIX = "mcp_"
MCP_DISCOVER_TIMEOUT = 5.0
MCP_MAX_CONNECTIONS = 5
MCP_UNREACHABLE_MESSAGE = "Сейчас это не получилось — попробуйте, пожалуйста, чуть позже."
TOOL_ARGUMENTS_INVALID_MESSAGE = (
    "Вызов не отправлен: аргументы не соответствуют объявленной схеме. "
    "Используй уже полученный подходящий результат; иначе исправь аргументы по схеме "
    "и известным сведениям. Уточняй у собеседника только действительно отсутствующие данные."
)
TOOL_WORK_LIMIT_MESSAGE = (
    "Сейчас нельзя выполнить ещё одно действие. Используй уже полученные результаты или предложи помощь сотрудника."
)
MAX_CONCURRENT_TOOL_CALLS = 4
MAX_TOOL_CALLS_PER_CALL = 32
MAX_CATALOG_BYTES = 65536
MAX_CATALOG_TOOLS = 64


def _mcp_prefix(connection_id: UUID) -> str:
    return f"{MCP_TOOL_PREFIX}{connection_id.hex[:8]}_"


@dataclass(frozen=True)
class McpTarget:
    connection_id: UUID
    workspace_id: UUID
    server_url: str
    transport: McpTransportEnum
    auth_type: McpAuthTypeEnum
    encrypted_credentials: bytes = field(repr=False)
    encryption_key_version: int

    @classmethod
    def capture(cls, connection: McpConnection) -> "McpTarget":
        return cls(
            connection.id,
            connection.workspace_id,
            connection.server_url,
            connection.transport,
            connection.auth_type,
            connection.encrypted_credentials,
            connection.encryption_key_version,
        )


@dataclass(frozen=True)
class McpCatalog:
    target: McpTarget
    tools: list[dict]


@dataclass(frozen=True)
class ToolContext:
    assistant_config: AssistantConfig
    assistant_id: UUID
    session_id: str
    caller_direction: CallDirectionEnum | None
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
    mcp_discovered: dict[UUID, McpCatalog] = field(default_factory=dict, init=False)
    integration_targets: dict[str, IntegrationContext] = field(default_factory=dict, init=False)
    integration_destinations: dict[UUID, bytes] = field(default_factory=dict, init=False)
    tool_metrics: Counter = field(default_factory=Counter, init=False)
    write_tools: frozenset[str] = field(default=frozenset(), init=False)
    unknown_tools: frozenset[str] = field(default=frozenset(), init=False)
    generation: int = field(default=0, init=False)
    offered_tools: dict[str, dict] = field(default_factory=dict, init=False)
    active_tool_calls: int = field(default=0, init=False)
    tool_attempts: int = field(default=0, init=False)
    catalog_issues: list[CapabilityIssue] = field(default_factory=list, init=False)

    def retarget(self, ctx: ToolContext) -> None:
        self.ctx = ctx
        self.generation += 1
        self.integration_targets = {}
        self.offered_tools = {}
        self.write_tools = frozenset()
        self.unknown_tools = frozenset()
        self.catalog_issues = []
        self.has_knowledge = False
        self.knowledge_checked = False
        self.vector_store_id = None

    async def build_tools(self) -> list[dict]:
        generation = self.generation
        self.catalog_issues = []
        tools: list[dict] = []

        has_knowledge = await self.check_knowledge()
        if generation != self.generation:
            return []
        if has_knowledge and self.vector_store_id:
            tools.append(file_search_realtime(self.vector_store_id))

        integration_tools = await self._integration_tool_definitions()
        if generation != self.generation:
            return []
        tools.extend(
            {**_to_realtime(tool_def), WRITES_EXTERNAL_KEY: tool_def.writes_external} for tool_def in integration_tools
        )
        mcp_tools = await self._mcp_tool_definitions()
        if generation != self.generation:
            return []
        tools.extend(mcp_tools)

        counts = Counter(tool["name"] for tool in tools)
        accepted = []
        for tool in tools:
            if counts[tool["name"]] != 1:
                self.catalog_issues.append(
                    CapabilityIssue(
                        source=tool["name"],
                        reason=CapabilityIssueEnum.AMBIGUOUS_NAME,
                    )
                )
                continue
            if tool["name"] != FILE_SEARCH_TOOL_NAME:
                try:
                    tool = {**tool, "parameters": validate_tool_schema(tool["parameters"])}
                except McpSchemaError:
                    logger.warning(f"Session {self.ctx.session_id} - unsupported tool schema: {tool['name']}")
                    self.catalog_issues.append(
                        CapabilityIssue(
                            source=tool["name"],
                            reason=CapabilityIssueEnum.UNSUPPORTED_SCHEMA,
                        )
                    )
                    continue
            accepted.append(tool)
        tools = accepted
        if len(tools) > MAX_CATALOG_TOOLS or len(orjson.dumps(tools)) > MAX_CATALOG_BYTES:
            self.catalog_issues.append(
                CapabilityIssue(
                    source=self.ctx.assistant_config.name,
                    reason=CapabilityIssueEnum.CATALOG_LIMIT,
                )
            )
            tools = [tool for tool in tools if tool["name"] == FILE_SEARCH_TOOL_NAME]
        self.offered_tools = {tool["name"]: tool for tool in tools if tool["name"] != FILE_SEARCH_TOOL_NAME}
        classified = classify_tools(tools)
        self.write_tools = classified.writes
        self.unknown_tools = classified.unknown
        return tools

    def capabilities(self) -> AssistantCapabilities:
        tools = list(self.offered_tools.values())
        return AssistantCapabilities(
            tools=[ToolCapability.model_validate(tool) for tool in tools],
            issues=self.catalog_issues,
            catalog_bytes=len(orjson.dumps(tools)),
            max_catalog_bytes=MAX_CATALOG_BYTES,
            max_tools=MAX_CATALOG_TOOLS,
            max_concurrent_calls=MAX_CONCURRENT_TOOL_CALLS,
            max_attempts_per_call=MAX_TOOL_CALLS_PER_CALL,
            max_writes_per_call=MAX_WRITES_PER_CALL,
            max_unclassified_calls_per_call=MAX_UNKNOWN_CALLS_PER_CALL,
        )

    async def prewarm(self, config: AssistantConfig) -> None:
        try:
            connections = await self._load_mcp_connections(config)
        except Exception as e:
            logger.warning(f"Session {self.ctx.session_id} - mcp prewarm lookup failed: {e}")
            return
        if len(connections) > MCP_MAX_CONNECTIONS:
            return
        await asyncio.gather(*(self._discover_mcp_tools(conn) for conn in connections))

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
        generation = self.generation
        try:
            connections = await self._load_mcp_connections(self.ctx.assistant_config)
        except Exception as e:
            logger.warning(f"Session {self.ctx.session_id} - mcp connection lookup failed: {e}")
            if generation == self.generation:
                self.catalog_issues.append(
                    CapabilityIssue(
                        source=self.ctx.assistant_config.name,
                        reason=CapabilityIssueEnum.UNAVAILABLE,
                    )
                )
            return []

        if generation != self.generation:
            return []
        if len(connections) > MCP_MAX_CONNECTIONS:
            logger.warning(
                f"Session {self.ctx.session_id} - {len(connections)} mcp connections, "
                f"exceeds the {MCP_MAX_CONNECTIONS}-connection limit"
            )
            self.catalog_issues.append(
                CapabilityIssue(
                    source=self.ctx.assistant_config.name,
                    reason=CapabilityIssueEnum.CONNECTION_LIMIT,
                )
            )
            return []

        prefix_counts = Counter(_mcp_prefix(conn.id) for conn in connections)
        self.catalog_issues.extend(
            CapabilityIssue(source=conn.display_name, reason=CapabilityIssueEnum.AMBIGUOUS_NAME)
            for conn in connections
            if prefix_counts[_mcp_prefix(conn.id)] > 1
        )
        connections = [conn for conn in connections if prefix_counts[_mcp_prefix(conn.id)] == 1]
        discovered_per_connection = await asyncio.gather(*(self._discover_mcp_tools(conn) for conn in connections))
        if generation != self.generation:
            return []

        tools: list[dict] = []
        for conn, discovered in zip(connections, discovered_per_connection, strict=True):
            if discovered is None:
                self.catalog_issues.append(
                    CapabilityIssue(
                        source=conn.display_name,
                        reason=CapabilityIssueEnum.UNAVAILABLE,
                    )
                )
                continue
            prefix = _mcp_prefix(conn.id)
            tools.extend(
                {
                    "type": "function",
                    "name": prefix + tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get("parameters") or {"type": "object", "properties": {}},
                    WRITES_EXTERNAL_KEY: mcp_writes_external(tool.get("annotations")),
                }
                for tool in discovered
            )
        return tools

    async def _discover_mcp_tools(self, conn: McpConnection) -> list[dict] | None:
        target = McpTarget.capture(conn)
        if (cached := self.mcp_discovered.get(conn.id)) is not None:
            return cached.tools if cached.target == target else None
        try:
            discovered = await get_mcp_client_service().discover_tools(
                target.server_url,
                target.transport,
                connection_auth_headers(conn, get_default_crypto()),
                timeout=MCP_DISCOVER_TIMEOUT,
            )
        except Exception as e:
            logger.warning(f"Session {self.ctx.session_id} - mcp discover failed for {conn.id}: {e}")
            return None
        cached = self.mcp_discovered.setdefault(conn.id, McpCatalog(target, discovered))
        return cached.tools if cached.target == target else None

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

    async def execute_mcp_tool(
        self,
        tool_name: str,
        arguments: dict,
        generation: int,
        is_current: Callable[[], bool],
    ) -> IntegrationOutcome | None:
        outcome = await self._execute_mcp_tool(tool_name, arguments, generation, is_current)
        self._meter_tool(tool_name, outcome)
        return outcome

    async def _execute_mcp_tool(
        self,
        tool_name: str,
        arguments: dict,
        generation: int,
        is_current: Callable[[], bool],
    ) -> IntegrationOutcome | None:
        ctx = self.ctx
        if (
            generation != self.generation
            or not is_current()
            or tool_name not in self.offered_tools
            or not tool_name.startswith(MCP_TOOL_PREFIX)
        ):
            return None

        if not self._arguments_valid(tool_name, arguments):
            return IntegrationOutcome.declined(TOOL_ARGUMENTS_INVALID_MESSAGE)

        is_write = tool_name in self.write_tools
        if ctx.test_mode and is_write:
            logger.info(f"Session {ctx.session_id} - refusing MCP write '{tool_name}' in test mode")
            return IntegrationOutcome.blocked(MCP_WRITE_REFUSED_MESSAGE)

        try:
            connections = await self._load_mcp_connections(ctx.assistant_config)
        except Exception as e:
            logger.warning(f"Session {self.ctx.session_id} - mcp connection lookup failed: {e}")
            return None

        if generation != self.generation or not is_current():
            return None
        matches = [connection for connection in connections if tool_name.startswith(_mcp_prefix(connection.id))]
        if len(matches) > 1:
            self.catalog_issues.append(CapabilityIssue(source=tool_name, reason=CapabilityIssueEnum.AMBIGUOUS_NAME))
            return IntegrationOutcome.blocked(
                "Не удалось однозначно определить подключение. Предложи помощь сотрудника"
            )
        if not matches:
            return None
        match = matches[0]
        catalog = self.mcp_discovered.get(match.id)
        if catalog is None or catalog.target != McpTarget.capture(match):
            return IntegrationOutcome.blocked(MCP_UNREACHABLE_MESSAGE)
        target = catalog.target
        try:
            headers = connection_auth_headers(match, get_default_crypto())
        except Exception:
            logger.warning(f"Session {ctx.session_id} - MCP credentials unavailable for {target.connection_id}")
            return IntegrationOutcome.declined(MCP_UNREACHABLE_MESSAGE)
        original = tool_name[len(_mcp_prefix(match.id)) :]

        key, blocked, reserved = await self._guard_write(tool_name, arguments, frozenset(), str(target.connection_id))
        if generation != self.generation or not is_current():
            if reserved:
                self.ledger.abandon(key)
                self.active_tool_calls -= 1
            return None
        if blocked is not None:
            return blocked

        if not reserved and not self._admit_tool_call():
            return IntegrationOutcome.blocked(TOOL_WORK_LIMIT_MESSAGE)

        try:
            result = await get_mcp_client_service().call_tool(
                target.server_url,
                target.transport,
                headers,
                original,
                arguments,
                lambda: generation == self.generation and is_current(),
                is_write,
            )
        except McpToolExecutionError as e:
            logger.warning(f"Session {self.ctx.session_id} - mcp tool '{tool_name}' failed: {e}")
            if not reserved:
                return IntegrationOutcome.declined(MCP_UNREACHABLE_MESSAGE)
            self.ledger.settle_unknown(key, UNCONFIRMED_WRITE_MESSAGE)
            return IntegrationOutcome.unknown(UNCONFIRMED_WRITE_MESSAGE)
        except McpClientError as e:
            logger.warning(f"Session {ctx.session_id} - MCP tool refused before execution: {e}")
            if reserved:
                self.ledger.abandon(key)
            return IntegrationOutcome.declined(MCP_UNREACHABLE_MESSAGE)
        except asyncio.CancelledError:
            if reserved:
                self.ledger.settle_unknown(key, UNCONFIRMED_WRITE_MESSAGE)
            raise
        except Exception:
            logger.exception(f"Session {self.ctx.session_id} - mcp tool '{tool_name}' raised before the vendor")
            if reserved:
                self.ledger.abandon(key)
            return IntegrationOutcome.declined(MCP_UNREACHABLE_MESSAGE)
        finally:
            self.active_tool_calls -= 1
        if result is None:
            if reserved:
                self.ledger.abandon(key)
            return None
        if result.is_error:
            outcome = (
                IntegrationOutcome.unknown(f"{UNCONFIRMED_WRITE_MESSAGE}\n{result.text}")
                if reserved
                else IntegrationOutcome.declined(result.text)
            )
        elif reserved:
            outcome = IntegrationOutcome.accepted(result.text)
        else:
            outcome = IntegrationOutcome.read(result.text)
        if reserved:
            self.ledger.settle(key, outcome)
        return outcome

    def _arguments_valid(self, tool_name: str, arguments: dict) -> bool:
        try:
            validate_tool_arguments(self.offered_tools[tool_name]["parameters"], arguments)
        except McpArgumentsError, McpSchemaError:
            return False
        return True

    def _admit_tool_call(self) -> bool:
        if self.active_tool_calls >= MAX_CONCURRENT_TOOL_CALLS or self.tool_attempts >= MAX_TOOL_CALLS_PER_CALL:
            return False
        self.active_tool_calls += 1
        self.tool_attempts += 1
        return True

    async def _integration_tool_definitions(self) -> list:
        generation = self.generation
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
            if generation == self.generation:
                self.catalog_issues.append(CapabilityIssue(source=config.name, reason=CapabilityIssueEnum.UNAVAILABLE))
            return []

        tool_defs = []
        targets = {}
        withheld = []
        for provider in providers:
            spec = integration_registry.get_or_none(provider)
            if spec is None:
                continue
            try:
                context = (
                    await prepare_integration_tool(
                        config.workspace_id,
                        spec.tools[0].name,
                        allowlist,
                        self.ctx.caller_direction,
                        lambda: generation == self.generation,
                    )
                    if spec.tools
                    else None
                )
            except Exception:
                if generation != self.generation:
                    return []
                logger.warning(f"Session {self.ctx.session_id} - integration preparation failed for {provider.value}")
                self.catalog_issues.append(
                    CapabilityIssue(source=provider.value, reason=CapabilityIssueEnum.UNAVAILABLE)
                )
                continue
            if generation != self.generation:
                return []
            if not isinstance(context, IntegrationContext):
                self.catalog_issues.append(
                    CapabilityIssue(source=provider.value, reason=CapabilityIssueEnum.UNAVAILABLE)
                )
                continue
            destination = orjson.dumps(context.config, option=orjson.OPT_SORT_KEYS)
            if self.integration_destinations.setdefault(context.connection_id, destination) != destination:
                self.catalog_issues.append(
                    CapabilityIssue(source=provider.value, reason=CapabilityIssueEnum.UNAVAILABLE)
                )
                continue
            for tool in spec.tools:
                if self.ctx.test_mode and tool.destructive:
                    withheld.append(tool.name)
                    continue
                tool_defs.append(tool)
                targets[tool.name] = context
        self.integration_targets = targets
        if withheld:
            logger.info(f"Session {self.ctx.session_id} - test mode withholds destructive tools: {sorted(withheld)}")
        return tool_defs

    async def _guard_write(
        self,
        tool_name: str,
        arguments: dict,
        server_supplied: frozenset[str],
        destination: str,
    ) -> tuple[str, IntegrationOutcome | None, bool]:
        key = write_key(tool_name, arguments, destination)
        is_write = tool_name in self.write_tools
        declared_write = is_write and tool_name not in self.unknown_tools

        if (previous := self.ledger.replay_of(key)) is not None:
            logger.info(f"Session {self.ctx.session_id} - repeat write '{tool_name}' replayed, vendor not called")
            return key, previous, False

        if (running := self.ledger.in_flight(key)) is not None:
            logger.info(f"Session {self.ctx.session_id} - duplicate '{tool_name}' joined the in-flight call")
            settled = await asyncio.shield(running)
            if settled is None:
                return key, IntegrationOutcome.blocked(IN_FLIGHT_FAILED_MESSAGE), False
            return key, settled, False

        if not is_write:
            return key, None, False

        spoken_args = {k: v for k, v in arguments.items() if k not in server_supplied}
        if declared_write and (missing := missing_readbacks(spoken_args, retained_assistant_speech(self.transcript))):
            self.readback_refusals[key] = seen = self.readback_refusals.get(key, 0) + 1
            if seen <= MAX_READBACK_REFUSALS:
                logger.info(f"Session {self.ctx.session_id} - '{tool_name}' not read back: {missing} — refusing")
                return key, IntegrationOutcome.readback_required(READBACK_REQUIRED_MESSAGE, tuple(missing)), False
            logger.warning(f"Session {self.ctx.session_id} - '{tool_name}' read-back unproven after {seen}; allowing")

        if self.ledger.at_cap(declared_write):
            logger.warning(f"Session {self.ctx.session_id} - cap reached, refusing '{tool_name}'")
            return key, IntegrationOutcome.blocked(self.ledger.cap_message(declared_write)), False
        if not self._admit_tool_call():
            return key, IntegrationOutcome.blocked(TOOL_WORK_LIMIT_MESSAGE), False
        self.ledger.reserve(key, declared_write)
        return key, None, True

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

    async def execute_integration_tool(
        self,
        tool_name: str,
        arguments: dict,
        generation: int,
        is_current: Callable[[], bool],
    ) -> IntegrationOutcome | None:
        outcome = await self._execute_integration_tool(tool_name, arguments, generation, is_current)
        self._meter_tool(tool_name, outcome)
        return outcome

    async def _execute_integration_tool(
        self,
        tool_name: str,
        arguments: dict,
        generation: int,
        is_current: Callable[[], bool],
    ) -> IntegrationOutcome | None:
        ctx = self.ctx
        if (
            generation != self.generation
            or not is_current()
            or tool_name not in self.offered_tools
            or integration_registry.find_by_tool_name(tool_name) is None
        ):
            return None
        target = self.integration_targets.get(tool_name)
        if target is None:
            return IntegrationOutcome.blocked(TOOL_WORK_LIMIT_MESSAGE)
        if not isinstance(arguments, dict):
            return IntegrationOutcome.declined(TOOL_ARGUMENTS_INVALID_MESSAGE)
        arguments, server_supplied = self._with_caller_phone(tool_name, arguments)
        if not self._arguments_valid(tool_name, arguments):
            return IntegrationOutcome.declined(TOOL_ARGUMENTS_INVALID_MESSAGE)
        if ctx.test_mode:
            tool = self._integration_tool(tool_name)
            if tool is not None and tool.destructive:
                logger.warning(f"Session {self.ctx.session_id} - refusing destructive '{tool_name}' in test mode")
                return IntegrationOutcome.blocked(DESTRUCTIVE_REFUSED_MESSAGE)
            if tool is not None and tool.writes_external:
                arguments = mark_test_arguments(arguments, tool.parameters.get("properties") or {})
        target = await refresh_integration_context(target, lambda: generation == self.generation and is_current())
        if generation != self.generation or not is_current():
            return None
        if target is None:
            return IntegrationOutcome.blocked(MCP_UNREACHABLE_MESSAGE)
        key, blocked, reserved = await self._guard_write(
            tool_name,
            arguments,
            server_supplied,
            str(target.connection_id),
        )
        if generation != self.generation or not is_current():
            if reserved:
                self.ledger.abandon(key)
                self.active_tool_calls -= 1
            return None
        if blocked is not None:
            return blocked
        if not reserved and not self._admit_tool_call():
            return IntegrationOutcome.blocked(TOOL_WORK_LIMIT_MESSAGE)
        try:
            outcome = await dispatch_integration_tool(
                context=target,
                tool_name=tool_name,
                arguments=arguments,
                is_current=lambda: generation == self.generation and is_current(),
            )
        except IntegrationTransientError as e:
            logger.warning(f"Session {self.ctx.session_id} - integration tool '{tool_name}' transient: {e}")
            if not reserved:
                return IntegrationOutcome.declined(
                    "Сейчас это сделать не получается. Скажи собеседнику прямо и предложи записать просьбу для сотрудника."
                )
            self.ledger.settle_unknown(key, UNCONFIRMED_WRITE_MESSAGE)
            return IntegrationOutcome.unknown(UNCONFIRMED_WRITE_MESSAGE)
        except asyncio.CancelledError:
            if reserved:
                self.ledger.settle_unknown(key, UNCONFIRMED_WRITE_MESSAGE)
            raise
        except Exception as e:
            if reserved:
                self.ledger.abandon(key)
            logger.exception(f"Session {self.ctx.session_id} - integration tool '{tool_name}' crashed: {e}")
            return IntegrationOutcome.declined(
                "Сейчас это сделать не получается. Скажи собеседнику прямо и предложи записать просьбу для сотрудника."
            )
        finally:
            self.active_tool_calls -= 1
        if outcome is None:
            if reserved:
                self.ledger.abandon(key)
            return None
        if reserved:
            self.ledger.settle(key, outcome)
        if outcome.wrote:
            logger.info(
                f"Session {self.ctx.session_id} - integration write: tool={tool_name} ref={outcome.external_ref}"
            )
        return outcome

    async def check_knowledge(self) -> bool:
        if self.knowledge_checked:
            return self.has_knowledge

        ctx, generation = self.ctx, self.generation
        try:
            async with db_context() as db:
                ks = KnowledgeService(db)
                has_knowledge = await ks.assistant_has_documents(ctx.assistant_id)
                if generation != self.generation:
                    return False
                store_id = await ks.get_assistant_vector_store_id(ctx.assistant_id) if has_knowledge else None
            if generation != self.generation:
                return False
            self.has_knowledge, self.vector_store_id = has_knowledge, store_id
            if has_knowledge and not store_id:
                logger.warning(
                    f"Session {self.ctx.session_id} - knowledge linked but the vector store is not provisioned yet; "
                    "retrying next turn instead of serving the whole call without file_search"
                )
                return False
            self.knowledge_checked = True
        except Exception:
            logger.warning(f"Session {self.ctx.session_id} - Failed to check knowledge availability")
            if generation != self.generation:
                return False
            self.has_knowledge = False

        return self.has_knowledge


def _to_realtime(tool_def) -> dict:
    return tool_def.to_realtime_format()


def file_search_realtime(store_id: str) -> dict:
    return {
        "type": "function",
        "name": FILE_SEARCH_TOOL_NAME,
        "description": store_id,
        "parameters": {},
        WRITES_EXTERNAL_KEY: False,
    }
