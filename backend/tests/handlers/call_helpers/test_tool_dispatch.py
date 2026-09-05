from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt
from src.ai.tool_definitions import (
    END_CALL,
    SCHEDULE_CALLBACK,
    TRANSFER_TO_HUMAN,
)
from src.enums.assistant import BuiltinToolEnum
from src.enums.integration import IntegrationProviderEnum
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher, retain_read_tool_defs
from src.integrations import registry as integration_registry
from src.integrations.base import IntegrationOutcome

DISPATCH_MODULE = "src.handlers.call_helpers.tool_dispatch"


@pytest.mark.parametrize("fmt", ["realtime", "responses"])
async def test_build_tools_excludes_all_control_and_action_tools(tool_dispatcher, fmt):
    tools = await tool_dispatcher.build_tools()
    tool_names = [t.get("name") for t in tools]
    for tool_def in (END_CALL, TRANSFER_TO_HUMAN, SCHEDULE_CALLBACK):
        assert tool_def.name not in tool_names


async def test_prompt_never_promises_a_tool_the_model_is_not_given(assistant_config_factory):
    all_builtins = list(BuiltinToolEnum)
    config = assistant_config_factory(enabled_builtin_tools=all_builtins)
    ctx = ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="test")
    offered = {t.get("name") for t in await ToolDispatcher(ctx=ctx, transcript=[]).build_tools()}

    prompt = assemble_system_prompt(
        "Ты — помощник.",
        has_knowledge_base=False,
        can_transfer_to_human=True,
        can_schedule_callback=True,
        mode=PromptModeEnum.VOICE,
        voice="marina",
        team_members=None,
        now=datetime(2026, 7, 10, 12, 0, tzinfo=UTC),
    )

    # Any builtin/control tool the prompt NAMES must be one the model actually has.
    for tool_def in (END_CALL, TRANSFER_TO_HUMAN, SCHEDULE_CALLBACK):
        if f"`{tool_def.name}`" in prompt or f"**{tool_def.name}**" in prompt:
            assert tool_def.name in offered
    # ...and every control/action tool the control plane owns must appear in NEITHER surface.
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


async def test_build_tools_includes_integration_tools_when_workspace_has_active_connection(
    tool_dispatcher,
    fake_integration_spec_factory,
):
    integration_registry.register(fake_integration_spec_factory())

    # Mock db_context to return a session whose execute() yields a row
    # with the YCLIENTS provider — simulating one ACTIVE connection.
    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.all.return_value = [(IntegrationProviderEnum.YCLIENTS,)]
    mock_db.execute = AsyncMock(return_value=mock_result)

    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)
        tools = await tool_dispatcher.build_tools()

    tool_names = [t.get("name") for t in tools]
    assert "yclients_book_appointment" in tool_names


async def test_build_tools_skips_integration_tools_when_no_active_connection(
    tool_dispatcher,
    fake_integration_spec_factory,
):
    integration_registry.register(fake_integration_spec_factory())

    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.all.return_value = []
    mock_db.execute = AsyncMock(return_value=mock_result)

    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)
        tools = await tool_dispatcher.build_tools()

    tool_names = [t.get("name") for t in tools]
    assert "yclients_book_appointment" not in tool_names


async def test_build_tools_empty_allowlist_skips_integrations(
    assistant_config_factory,
    fake_integration_spec_factory,
):
    integration_registry.register(fake_integration_spec_factory())
    config = assistant_config_factory(enabled_integration_connection_ids=[])
    ctx = ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="test")

    d = ToolDispatcher(ctx=ctx, transcript=[])
    # No db_context patch needed — empty allowlist returns early.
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
        # Must not raise — integration lookup is best-effort.
        tools = await tool_dispatcher.build_tools()

    tool_names = [t.get("name") for t in tools]
    assert isinstance(tools, list)  # best-effort integration lookup degraded gracefully, no crash
    assert "yclients_book_appointment" not in tool_names


async def test_execute_integration_tool_returns_none_for_unknown_tool(
    tool_dispatcher,
):
    result = await tool_dispatcher.execute_integration_tool("end_call", {})
    assert result is None


async def test_execute_integration_tool_dispatches_to_provider(
    tool_dispatcher,
    fake_integration_spec_factory,
):
    integration_registry.register(fake_integration_spec_factory())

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
            )

    assert output.text == "hello"
    assert output.wrote is True
    assert output.external_ref == "ref-1"
    mock_dispatch.assert_awaited_once()
    kwargs = mock_dispatch.await_args.kwargs
    assert kwargs["tool_name"] == "yclients_book_appointment"
    assert kwargs["arguments"] == {"service_id": 1}
    assert kwargs["workspace_id"] == tool_dispatcher.ctx.assistant_config.workspace_id


async def test_execute_integration_tool_returns_friendly_message_on_crash(
    tool_dispatcher,
    fake_integration_spec_factory,
):
    integration_registry.register(fake_integration_spec_factory())

    with patch(f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(side_effect=Exception("kaboom"))):
        output = await tool_dispatcher.execute_integration_tool("yclients_book_appointment", {})

    assert output is not None
    assert "не получается" in output.text  # a caller-safe apology, with no mention of systems or tools
    assert "внешн" not in output.text.lower()
    assert output.wrote is False  # a crash never counts as a write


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
    ctx = ToolContext(assistant_config=assistant_config_factory(), assistant_id=uuid4(), session_id="test")
    dispatcher = ToolDispatcher(ctx=ctx, transcript=[])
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


def test_read_tool_defs_hold_only_executable_reads():
    tools = [
        {"name": "file_search", "description": "kb"},
        {"name": "yclients_search_services", "description": "услуги"},
        {"name": "yclients_book_appointment", "description": "запись"},
        {"name": "mcp_ab12cd34_lookup", "description": "mcp read"},
        {"name": "mcp_ab12cd34_create", "description": "mcp unknown"},
    ]
    kept = retain_read_tool_defs(tools, frozenset({"yclients_book_appointment"}), frozenset({"mcp_ab12cd34_create"}))

    assert [t["name"] for t in kept] == ["yclients_search_services", "mcp_ab12cd34_lookup"]
