import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from src.ai.prompt_assembler import assemble_system_prompt
from src.ai.tool_definitions import (
    END_CALL,
    SCHEDULE_CALLBACK,
    TRANSFER_TO_HUMAN,
)
from src.enums.assistant import BuiltinToolEnum, CapabilityIssueEnum
from src.enums.integration import IntegrationOutcomeStatusEnum, IntegrationProviderEnum
from src.enums.mcp import McpTransportEnum
from src.handlers.call_helpers.readback import ReadbackEvidence
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.integrations import registry as integration_registry
from src.integrations.base import IntegrationContext, IntegrationOutcome
from src.integrations.crypto import IntegrationCryptoError
from src.models.mcp import McpConnection
from src.services.mcp_client import McpToolResult
from tests.handlers._tool_catalog import offer_integrations

DISPATCH_MODULE = "src.handlers.call_helpers.tool_dispatch"


@pytest.mark.parametrize("source", ["native", "mcp"])
async def test_catalog_lookup_failure_reports_unavailable(tool_dispatcher, monkeypatch, source):
    monkeypatch.setattr(tool_dispatcher, "check_knowledge", AsyncMock(return_value=False))
    other = "_mcp_tool_definitions" if source == "native" else "_integration_tool_definitions"
    monkeypatch.setattr(tool_dispatcher, other, AsyncMock(return_value=[]))
    with patch(f"{DISPATCH_MODULE}.db_context") as db:
        db.return_value.__aenter__ = AsyncMock(side_effect=RuntimeError("connection lookup unavailable"))
        assert await tool_dispatcher.build_tools() == []
    assert [(issue.source, issue.reason) for issue in tool_dispatcher.capabilities().issues] == [
        (tool_dispatcher.ctx.assistant_config.name, CapabilityIssueEnum.UNAVAILABLE)
    ]


@pytest.mark.parametrize("count", [5, 6])
async def test_catalog_prewarm_never_partially_discovers_over_limit(tool_dispatcher, monkeypatch, count):
    connections = [McpConnection(id=uuid4(), display_name=f"Server {index}") for index in range(count)]
    monkeypatch.setattr(tool_dispatcher, "_load_mcp_connections", AsyncMock(return_value=connections))
    discover = AsyncMock(return_value=[])
    monkeypatch.setattr(tool_dispatcher, "_discover_mcp_tools", discover)
    await tool_dispatcher.prewarm(tool_dispatcher.ctx.assistant_config)
    assert [call.args[0].id for call in discover.await_args_list] == (
        [connection.id for connection in connections] if count == 5 else []
    )


async def test_catalog_withholds_colliding_prefixes_even_for_disjoint_tool_names(tool_dispatcher, monkeypatch):
    connections = [
        McpConnection(id=UUID("12345678-0000-4000-8000-000000000001"), display_name="First"),
        McpConnection(id=UUID("12345678-0000-4000-8000-000000000002"), display_name="Second"),
        McpConnection(id=UUID("90abcdef-0000-4000-8000-000000000003"), display_name="Unambiguous"),
    ]
    monkeypatch.setattr(tool_dispatcher, "check_knowledge", AsyncMock(return_value=False))
    monkeypatch.setattr(tool_dispatcher, "_integration_tool_definitions", AsyncMock(return_value=[]))
    monkeypatch.setattr(tool_dispatcher, "_load_mcp_connections", AsyncMock(return_value=connections))

    async def discover(connection):
        return [{"name": connection.display_name, "parameters": {"type": "object"}}]

    discovery = AsyncMock(side_effect=discover)
    monkeypatch.setattr(tool_dispatcher, "_discover_mcp_tools", discovery)
    tools = await tool_dispatcher.build_tools()
    assert [tool["name"] for tool in tools] == ["mcp_90abcdef_Unambiguous"]
    assert [(issue.source, issue.reason) for issue in tool_dispatcher.capabilities().issues] == [
        ("First", CapabilityIssueEnum.AMBIGUOUS_NAME),
        ("Second", CapabilityIssueEnum.AMBIGUOUS_NAME),
    ]
    discovery.assert_awaited_once_with(connections[2])


@pytest.mark.parametrize("reverse", [False, True])
async def test_catalog_dispatch_rechecks_connection_prefix_uniqueness(tool_dispatcher, monkeypatch, reverse):
    connections = [
        McpConnection(
            id=UUID(f"12345678-0000-4000-8000-00000000000{index}"),
            display_name=f"Server {index}",
            server_url=f"https://server-{index}.example/mcp",
            transport=McpTransportEnum.STREAMABLE_HTTP,
        )
        for index in (1, 2)
    ]
    monkeypatch.setattr(tool_dispatcher, "check_knowledge", AsyncMock(return_value=False))
    monkeypatch.setattr(tool_dispatcher, "_integration_tool_definitions", AsyncMock(return_value=[]))
    load = AsyncMock(return_value=[connections[1]])
    monkeypatch.setattr(tool_dispatcher, "_load_mcp_connections", load)
    monkeypatch.setattr(
        tool_dispatcher,
        "_discover_mcp_tools",
        AsyncMock(return_value=[{"name": "second_only", "parameters": {"type": "object"}}]),
    )
    name = "mcp_12345678_second_only"
    assert [tool["name"] for tool in await tool_dispatcher.build_tools()] == [name]
    load.return_value = list(reversed(connections)) if reverse else connections
    service = SimpleNamespace(call_tool=AsyncMock(return_value=McpToolResult("unexpected", False)))
    monkeypatch.setattr(f"{DISPATCH_MODULE}.get_mcp_client_service", lambda: service)
    monkeypatch.setattr(f"{DISPATCH_MODULE}.get_default_crypto", lambda: None)
    monkeypatch.setattr(f"{DISPATCH_MODULE}.connection_auth_headers", lambda *_args: {})
    outcome = await tool_dispatcher.execute_mcp_tool(
        name,
        {},
        tool_dispatcher.generation,
        lambda: True,
        readback=lambda: ReadbackEvidence(None, ()),
    )
    service.call_tool.assert_not_awaited()
    assert outcome is not None and outcome.action_blocked
    assert tool_dispatcher.catalog_issues[-1].reason is CapabilityIssueEnum.AMBIGUOUS_NAME
    assert tool_dispatcher.ledger.writes == tool_dispatcher.ledger.unknown_calls == 0
    assert tool_dispatcher.ledger.pending == {}


async def test_build_tools_excludes_all_control_and_action_tools(tool_dispatcher):
    tools = await tool_dispatcher.build_tools()
    tool_names = [t.get("name") for t in tools]
    for tool_def in (END_CALL, TRANSFER_TO_HUMAN, SCHEDULE_CALLBACK):
        assert tool_def.name not in tool_names


async def test_prompt_never_promises_a_tool_the_model_is_not_given(assistant_config_factory):
    all_builtins = list(BuiltinToolEnum)
    config = assistant_config_factory(enabled_builtin_tools=all_builtins)
    ctx = ToolContext(caller_direction=None, assistant_config=config, assistant_id=uuid4(), session_id="test")
    offered = {t.get("name") for t in await ToolDispatcher(ctx=ctx).build_tools()}

    prompt = assemble_system_prompt(
        "Ты — помощник.",
        has_knowledge_base=False,
        can_transfer_to_human=True,
        can_schedule_callback=True,
        voice="sofia",
        now=datetime(2026, 7, 10, 12, 0, tzinfo=UTC),
    )

    for tool_def in (END_CALL, TRANSFER_TO_HUMAN, SCHEDULE_CALLBACK):
        if f"`{tool_def.name}`" in prompt or f"**{tool_def.name}**" in prompt:
            assert tool_def.name in offered
    owned = {END_CALL.name, TRANSFER_TO_HUMAN.name, SCHEDULE_CALLBACK.name}
    assert owned.isdisjoint(offered)
    assert END_CALL.name not in prompt and TRANSFER_TO_HUMAN.name not in prompt


async def test_build_tools_no_knowledge_no_file_search(tool_dispatcher):
    tool_dispatcher.has_knowledge = False
    tool_dispatcher.knowledge_checked = True
    tools = await tool_dispatcher.build_tools()
    assert not any(t.get("name") == "file_search" for t in tools)
    assert not any(t.get("type") == "file_search" for t in tools)


async def test_build_tools_realtime_emits_file_search_with_vector_store(tool_dispatcher):
    tool_dispatcher.has_knowledge = True
    tool_dispatcher.knowledge_checked = True
    tool_dispatcher.vector_store_id = "vs-test"

    tools = await tool_dispatcher.build_tools()

    fs = next((t for t in tools if t.get("name") == "file_search"), None)
    assert fs is not None
    assert fs["type"] == "function"
    assert fs["description"] == "vs-test"
    assert fs["parameters"] == {}
    assert fs["writes_external"] is False


async def test_build_tools_no_file_search_without_store(tool_dispatcher):
    tool_dispatcher.has_knowledge = True
    tool_dispatcher.knowledge_checked = True
    tool_dispatcher.vector_store_id = None

    tools = await tool_dispatcher.build_tools()

    assert not any(t.get("name") == "file_search" for t in tools)
    assert not any(t.get("type") == "file_search" for t in tools)


async def test_check_knowledge_loads_vector_store_id(tool_dispatcher):
    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db = AsyncMock()
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)

        with patch(f"{DISPATCH_MODULE}.KnowledgeService") as MockKS:
            mock_ks = AsyncMock()
            mock_ks.assistant_has_documents = AsyncMock(return_value=True)
            mock_ks.get_assistant_vector_store_id = AsyncMock(return_value="vs-abc")
            MockKS.return_value = mock_ks

            await tool_dispatcher.check_knowledge()

    assert tool_dispatcher.vector_store_id == "vs-abc"


async def test_check_knowledge_skips_store_lookup_when_no_documents(tool_dispatcher):
    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db = AsyncMock()
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)

        with patch(f"{DISPATCH_MODULE}.KnowledgeService") as MockKS:
            mock_ks = AsyncMock()
            mock_ks.assistant_has_documents = AsyncMock(return_value=False)
            mock_ks.get_assistant_vector_store_id = AsyncMock(return_value="vs-abc")
            MockKS.return_value = mock_ks

            await tool_dispatcher.check_knowledge()

    assert tool_dispatcher.vector_store_id is None
    mock_ks.get_assistant_vector_store_id.assert_not_awaited()


@pytest.mark.parametrize(
    "has_docs,expected",
    [
        (True, True),
        (False, False),
    ],
    ids=["documents_exist", "no_documents"],
)
async def test_check_knowledge(tool_dispatcher, has_docs, expected):
    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db = AsyncMock()
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)

        with patch(f"{DISPATCH_MODULE}.KnowledgeService") as MockKS:
            mock_ks = AsyncMock()
            mock_ks.assistant_has_documents = AsyncMock(return_value=has_docs)
            MockKS.return_value = mock_ks

            result = await tool_dispatcher.check_knowledge()

    assert result is expected
    assert tool_dispatcher.has_knowledge is expected


async def test_check_knowledge_caches_result(tool_dispatcher):
    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db = AsyncMock()
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)

        with patch(f"{DISPATCH_MODULE}.KnowledgeService") as MockKS:
            mock_ks = AsyncMock()
            mock_ks.assistant_has_documents = AsyncMock(return_value=True)
            MockKS.return_value = mock_ks

            await tool_dispatcher.check_knowledge()
            await tool_dispatcher.check_knowledge()

            mock_ks.assistant_has_documents.assert_awaited_once()


async def test_check_knowledge_handles_exception(tool_dispatcher):
    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db_ctx.return_value.__aenter__ = AsyncMock(side_effect=Exception("DB error"))

        result = await tool_dispatcher.check_knowledge()

    assert result is False
    assert tool_dispatcher.has_knowledge is False


@pytest.mark.parametrize("preparation_fails", [False, True])
async def test_build_tools_includes_integration_tools_when_workspace_has_active_connection(
    tool_dispatcher,
    fake_integration_spec_factory,
    preparation_fails,
):
    integration_registry.register(fake_integration_spec_factory())

    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.all.return_value = [(IntegrationProviderEnum.YCLIENTS,), (IntegrationProviderEnum.BITRIX24,)]
    mock_result.scalar.return_value = False
    mock_result.scalars.return_value.all.return_value = []
    mock_db.execute = AsyncMock(return_value=mock_result)

    async def prepare(workspace_id, tool_name, allowlist, direction, is_current):
        provider = integration_registry.find_by_tool_name(tool_name).provider
        if preparation_fails and provider is IntegrationProviderEnum.YCLIENTS:
            raise IntegrationCryptoError("key unavailable")
        return IntegrationContext(workspace_id, uuid4(), provider, "Test connection", {}, {}, direction)

    with (
        patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx,
        patch.object(tool_dispatcher, "check_knowledge", AsyncMock(return_value=False)),
        patch.object(tool_dispatcher, "_load_mcp_connections", AsyncMock(return_value=[])),
        patch(f"{DISPATCH_MODULE}.prepare_integration_tool", side_effect=prepare),
    ):
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)
        tools = await tool_dispatcher.build_tools()

    tool_names = [t.get("name") for t in tools]
    assert ("yclients_book_appointment" in tool_names) is not preparation_fails
    assert "bitrix24_create_lead" in tool_names
    assert any(issue.source == "yclients" for issue in tool_dispatcher.catalog_issues) is preparation_fails
    assert "file_search" not in tool_names


async def test_build_tools_skips_integration_tools_when_no_active_connection(
    tool_dispatcher,
    fake_integration_spec_factory,
):
    integration_registry.register(fake_integration_spec_factory())

    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.all.return_value = []
    mock_result.scalar.return_value = False
    mock_result.scalars.return_value.all.return_value = []
    mock_db.execute = AsyncMock(return_value=mock_result)

    with (
        patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx,
        patch.object(tool_dispatcher, "check_knowledge", AsyncMock(return_value=False)),
        patch.object(tool_dispatcher, "_load_mcp_connections", AsyncMock(return_value=[])),
    ):
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)
        tools = await tool_dispatcher.build_tools()

    tool_names = [t.get("name") for t in tools]
    assert "yclients_book_appointment" not in tool_names
    assert "file_search" not in tool_names


async def test_build_tools_empty_allowlist_skips_integrations(
    assistant_config_factory,
    fake_integration_spec_factory,
):
    integration_registry.register(fake_integration_spec_factory())
    config = assistant_config_factory(enabled_integration_connection_ids=[])
    ctx = ToolContext(caller_direction=None, assistant_config=config, assistant_id=uuid4(), session_id="test")

    d = ToolDispatcher(ctx=ctx)
    tools = await d.build_tools()
    tool_names = [t.get("name") for t in tools]
    assert "yclients_book_appointment" not in tool_names


async def test_build_tools_swallows_db_exception(
    tool_dispatcher,
    fake_integration_spec_factory,
):
    integration_registry.register(fake_integration_spec_factory())

    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db_ctx.return_value.__aenter__ = AsyncMock(side_effect=Exception("DB down"))
        tools = await tool_dispatcher.build_tools()

    tool_names = [t.get("name") for t in tools]
    assert isinstance(tools, list)
    assert "yclients_book_appointment" not in tool_names


async def test_execute_integration_tool_returns_none_for_unknown_tool(
    tool_dispatcher,
):
    result = await tool_dispatcher.execute_integration_tool(
        "end_call",
        {},
        tool_dispatcher.generation,
        lambda: True,
        readback=lambda: ReadbackEvidence(None, ()),
    )
    assert result is None


async def test_execute_integration_tool_dispatches_to_provider(
    tool_dispatcher,
    monkeypatch,
    fake_integration_spec_factory,
):
    spec = fake_integration_spec_factory()
    integration_registry.register(spec)
    await offer_integrations(tool_dispatcher, spec.tools, monkeypatch)

    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db = AsyncMock()
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)

        with patch(
            f"{DISPATCH_MODULE}.dispatch_integration_tool",
            new=AsyncMock(return_value=IntegrationOutcome.written("hello", "ref-1")),
        ) as mock_dispatch:
            output = await tool_dispatcher.execute_integration_tool(
                "yclients_book_appointment",
                {"service_id": 1},
                tool_dispatcher.generation,
                lambda: True,
                readback=lambda: ReadbackEvidence(None, ()),
            )

    assert output.text == "hello"
    assert output.wrote is True
    assert output.external_ref == "ref-1"
    mock_dispatch.assert_awaited_once()
    kwargs = mock_dispatch.await_args.kwargs
    assert kwargs["tool_name"] == "yclients_book_appointment"
    assert kwargs["arguments"] == {"service_id": 1}
    assert kwargs["context"].workspace_id == tool_dispatcher.ctx.assistant_config.workspace_id


async def test_execute_integration_tool_returns_friendly_message_on_crash(
    tool_dispatcher,
    monkeypatch,
    fake_integration_spec_factory,
):
    spec = fake_integration_spec_factory()
    integration_registry.register(spec)
    await offer_integrations(tool_dispatcher, spec.tools, monkeypatch)

    with patch(
        f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(side_effect=Exception("kaboom"))
    ) as vendor:
        output = await tool_dispatcher.execute_integration_tool(
            "yclients_book_appointment",
            {"service_id": 1},
            tool_dispatcher.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )

    vendor.assert_awaited_once()
    assert output is not None
    assert "не получается" in output.text
    assert "внешн" not in output.text.lower()
    assert output.wrote is False


async def test_integration_executor_timeout_retains_unknown_and_replays_without_redispatch(
    tool_dispatcher,
    monkeypatch,
    fake_integration_spec_factory,
    clean_integration_registry,
):
    attempts = []
    receipts = []
    cancelled = []

    async def execute(context, name, arguments):
        attempts.append((context.connection_id, name, dict(arguments)))
        try:
            await asyncio.Event().wait()
            receipts.append("8419207")
            return IntegrationOutcome.written("Запись подтверждена", receipts[-1])
        finally:
            cancelled.append(name)

    spec = replace(fake_integration_spec_factory(), executor=execute)
    integration_registry.register(spec)
    assert integration_registry.find_by_tool_name(spec.tools[0].name) is spec
    await offer_integrations(tool_dispatcher, spec.tools, monkeypatch)
    monkeypatch.setattr("src.integrations.dispatch.INTEGRATION_EXECUTION_TIMEOUT_SECONDS", 0.01)
    name = spec.tools[0].name
    arguments = {"service_id": 1}
    async with asyncio.timeout(2):
        outcome = await tool_dispatcher.execute_integration_tool(
            name,
            arguments,
            tool_dispatcher.generation,
            lambda: True,
            readback=lambda: ReadbackEvidence(None, ()),
        )
    assert outcome.status is IntegrationOutcomeStatusEnum.UNKNOWN
    assert outcome.external_ref is None
    assert receipts == []
    assert len(attempts) == 1
    assert cancelled == [name]
    assert tool_dispatcher.ledger.writes == 1
    assert tool_dispatcher.ledger.pending == {}
    assert list(tool_dispatcher.ledger.replays.values()) == [outcome]
    assert tool_dispatcher.active_tool_calls == 0
    replay = await tool_dispatcher.execute_integration_tool(
        name,
        arguments,
        tool_dispatcher.generation,
        lambda: True,
        readback=lambda: ReadbackEvidence(None, ()),
    )
    assert replay == outcome
    assert replay.status is IntegrationOutcomeStatusEnum.UNKNOWN
    assert len(attempts) == 1
    assert receipts == []
    assert tool_dispatcher.tool_attempts == 1


async def test_knowledge_check_does_not_cache_a_store_that_is_still_provisioning(tool_dispatcher, monkeypatch):
    tool_dispatcher.knowledge_checked = False
    monkeypatch.setattr(
        "src.handlers.call_helpers.tool_dispatch.KnowledgeService.assistant_has_documents",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        "src.handlers.call_helpers.tool_dispatch.KnowledgeService.get_assistant_vector_store_id",
        AsyncMock(return_value=None),
    )

    assert await tool_dispatcher.check_knowledge() is False
    assert tool_dispatcher.knowledge_checked is False


def test_tool_metrics_classify_write_blocked_failed_and_ok(assistant_config_factory):
    ctx = ToolContext(
        caller_direction=None,
        assistant_config=assistant_config_factory(),
        assistant_id=uuid4(),
        session_id="test",
    )
    dispatcher = ToolDispatcher(ctx=ctx)
    dispatcher._meter_tool("yclients_book_appointment", IntegrationOutcome.written("готово", "r-1"))
    dispatcher._meter_tool("yclients_book_appointment", IntegrationOutcome.blocked("нельзя"))
    dispatcher._meter_tool("yclients_search_services", IntegrationOutcome.declined("сервис недоступен"))
    dispatcher._meter_tool("yclients_search_services", IntegrationOutcome.read("вот услуги"))
    dispatcher._meter_tool("unclaimed_tool", None)
    dispatcher._meter_tool("yclients_book_appointment", IntegrationOutcome.readback_required("повтори", ("phone",)))

    assert dispatcher.drain_tool_metrics() == {
        "yclients_book_appointment:write": 1,
        "yclients_book_appointment:blocked": 1,
        "yclients_book_appointment:readback": 1,
        "yclients_search_services:failed": 1,
        "yclients_search_services:ok": 1,
    }
    assert dispatcher.drain_tool_metrics() == {}
