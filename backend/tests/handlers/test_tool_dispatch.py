from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt
from src.ai.tool_definitions import (
    END_CALL,
    SCHEDULE_CALLBACK,
    SEND_NOTIFICATION_EMAIL,
    TRANSFER_TO_HUMAN,
)
from src.enums.assistant import BuiltinToolEnum
from src.enums.common import LanguageEnum
from src.enums.integration import IntegrationProviderEnum
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.integrations import registry as integration_registry
from src.services.custom_tool import ToolExecutionResult

DISPATCH_MODULE = "src.handlers.call_helpers.tool_dispatch"


@pytest.mark.parametrize("fmt", ["realtime", "responses"])
async def test_build_tools_excludes_control_flow_tools(tool_dispatcher, fmt):
    tools = await tool_dispatcher.build_tools(fmt, include_followup_tools=True)
    tool_names = [t.get("name") for t in tools]
    assert END_CALL.name not in tool_names
    assert TRANSFER_TO_HUMAN.name not in tool_names


async def test_prompt_never_promises_a_tool_the_model_is_not_given(assistant_config_factory):
    all_builtins = list(BuiltinToolEnum)
    config = assistant_config_factory(enabled_builtin_tools=all_builtins)
    ctx = ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="test")
    with patch(f"{DISPATCH_MODULE}.get_custom_tool_service") as mock_get:
        mock_get.return_value = MagicMock()
        offered = {
            t.get("name") for t in await ToolDispatcher(ctx=ctx).build_tools("realtime", include_followup_tools=True)
        }

    prompt = assemble_system_prompt(
        "Ты — помощник.",
        all_builtins,
        has_knowledge_base=False,
        custom_tools=None,
        mode=PromptModeEnum.VOICE,
        voice="marina",
        team_members=None,
        now=datetime(2026, 7, 10, 12, 0, tzinfo=UTC),
    )

    # Any builtin/control-flow tool the prompt NAMES must be one the model actually has.
    for tool_def in (END_CALL, TRANSFER_TO_HUMAN, SCHEDULE_CALLBACK, SEND_NOTIFICATION_EMAIL):
        if f"`{tool_def.name}`" in prompt or f"**{tool_def.name}**" in prompt:
            assert tool_def.name in offered, f"prompt names {tool_def.name!r} but build_tools never offers it"
    # ...and the control-flow tools the control plane owns must appear in NEITHER surface.
    assert {END_CALL.name, TRANSFER_TO_HUMAN.name}.isdisjoint(offered)
    assert END_CALL.name not in prompt and TRANSFER_TO_HUMAN.name not in prompt


@pytest.mark.parametrize("fmt", ["realtime", "responses"])
async def test_build_tools_flat_function_shape(assistant_config_factory, fmt):
    # Realtime and Responses both use the flat function-tool wire shape.
    config = assistant_config_factory(enabled_builtin_tools=[BuiltinToolEnum.SCHEDULE_CALLBACK])
    ctx = ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="test")
    with patch(f"{DISPATCH_MODULE}.get_custom_tool_service") as mock_get:
        mock_get.return_value = MagicMock()
        d = ToolDispatcher(ctx=ctx)
    tools = await d.build_tools(fmt, include_followup_tools=True)
    cb = next(t for t in tools if t.get("name") == SCHEDULE_CALLBACK.name)
    assert cb["type"] == "function"
    assert "description" in cb
    assert "parameters" in cb


@pytest.mark.parametrize(
    "include_followup,expected_present",
    [
        (False, False),
        (True, True),
    ],
    ids=["excluded_by_default", "included_when_requested"],
)
async def test_build_tools_followup_tools(assistant_config_factory, include_followup, expected_present):
    config = assistant_config_factory(
        enabled_builtin_tools=[
            BuiltinToolEnum.TRANSFER,
            BuiltinToolEnum.SCHEDULE_CALLBACK,
            BuiltinToolEnum.SEND_NOTIFICATION_EMAIL,
        ]
    )
    ctx = ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="test")
    with patch(f"{DISPATCH_MODULE}.get_custom_tool_service") as mock_get:
        mock_get.return_value = MagicMock()
        d = ToolDispatcher(ctx=ctx)
    tools = await d.build_tools("realtime", include_followup_tools=include_followup)
    tool_names = [t.get("name") for t in tools]
    for tool_def in (SCHEDULE_CALLBACK, SEND_NOTIFICATION_EMAIL):
        assert (tool_def.name in tool_names) is expected_present
    # transfer_to_human is the control plane's escalate path — never offered to the model.
    assert TRANSFER_TO_HUMAN.name not in tool_names


async def test_build_tools_no_knowledge_no_file_search(tool_dispatcher):
    tool_dispatcher.has_knowledge = False
    tool_dispatcher.knowledge_checked = True
    tools = await tool_dispatcher.build_tools("realtime")
    assert not any(t.get("name") == "file_search" for t in tools)
    assert not any(t.get("type") == "file_search" for t in tools)


async def test_build_tools_realtime_emits_file_search_with_vector_store(tool_dispatcher):
    tool_dispatcher.has_knowledge = True
    tool_dispatcher.knowledge_checked = True
    tool_dispatcher.vector_store_id = "vs-test"

    tools = await tool_dispatcher.build_tools("realtime")

    fs = next((t for t in tools if t.get("name") == "file_search"), None)
    assert fs is not None
    assert fs["type"] == "function"
    assert fs["description"] == "vs-test"
    assert fs["parameters"] == {}


async def test_build_tools_responses_emits_typed_file_search_with_vector_store(tool_dispatcher):
    tool_dispatcher.has_knowledge = True
    tool_dispatcher.knowledge_checked = True
    tool_dispatcher.vector_store_id = "vs-test"

    tools = await tool_dispatcher.build_tools("responses")

    fs = next((t for t in tools if t.get("type") == "file_search"), None)
    assert fs is not None
    assert fs["vector_store_ids"] == ["vs-test"]
    assert fs["max_num_results"] == 3
    assert not any(t.get("type") == "function" and t.get("name") == "file_search" for t in tools)


async def test_build_tools_no_file_search_without_store(tool_dispatcher):
    tool_dispatcher.has_knowledge = True
    tool_dispatcher.knowledge_checked = True
    tool_dispatcher.vector_store_id = None

    tools = await tool_dispatcher.build_tools("realtime")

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


@pytest.mark.parametrize("fmt", ["realtime", "responses"])
async def test_build_tools_includes_custom_tools(assistant_config_factory, fmt):
    custom_tool = {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get the weather",
            "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
        },
    }
    config = assistant_config_factory(tools=[custom_tool])
    ctx = ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="test")
    with patch(f"{DISPATCH_MODULE}.get_custom_tool_service") as mock_get:
        mock_get.return_value = MagicMock()
        d = ToolDispatcher(ctx=ctx)
    tools = await d.build_tools(fmt)
    tool_names = [t.get("name") for t in tools]
    assert "get_weather" in tool_names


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


async def test_execute_custom_tool_returns_result_when_server_configured(assistant_config_factory):
    custom_tool = {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get the weather",
            "parameters": {"type": "object", "properties": {}},
        },
        "server": {"url": "https://example.com/api"},
    }
    config = assistant_config_factory(
        system_prompt="You are a helpful assistant.",
        language=LanguageEnum.EN,
        tools=[custom_tool],
    )
    ctx = ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="test")

    mock_service = MagicMock()
    expected_result = ToolExecutionResult(success=True, output='{"temp": 72}', attempts=1)
    mock_service.execute = AsyncMock(return_value=expected_result)

    with patch(f"{DISPATCH_MODULE}.get_custom_tool_service", return_value=mock_service):
        d = ToolDispatcher(ctx=ctx)
        result = await d.execute_custom_tool("get_weather", "call-1", {"city": "NYC"})

    assert result is not None
    assert result.success is True
    assert result.output == '{"temp": 72}'


async def test_execute_custom_tool_returns_none_when_tool_not_found(tool_dispatcher):
    result = await tool_dispatcher.execute_custom_tool("nonexistent_tool", "call-1", {})
    assert result is None


async def test_execute_custom_tool_returns_none_when_no_server(assistant_config_factory):
    custom_tool = {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get the weather",
            "parameters": {"type": "object", "properties": {}},
        },
    }
    config = assistant_config_factory(
        system_prompt="You are a helpful assistant.",
        language=LanguageEnum.EN,
        tools=[custom_tool],
    )
    ctx = ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="test")

    with patch(f"{DISPATCH_MODULE}.get_custom_tool_service") as mock_get:
        mock_get.return_value = MagicMock()
        d = ToolDispatcher(ctx=ctx)
        result = await d.execute_custom_tool("get_weather", "call-1", {})

    assert result is None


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
        tools = await tool_dispatcher.build_tools("realtime")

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
        tools = await tool_dispatcher.build_tools("realtime")

    tool_names = [t.get("name") for t in tools]
    assert "yclients_book_appointment" not in tool_names


async def test_build_tools_empty_allowlist_skips_integrations(
    assistant_config_factory,
    fake_integration_spec_factory,
):
    integration_registry.register(fake_integration_spec_factory())
    config = assistant_config_factory(enabled_integration_connection_ids=[])
    ctx = ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="test")

    with patch(f"{DISPATCH_MODULE}.get_custom_tool_service") as mock_get:
        mock_get.return_value = MagicMock()
        d = ToolDispatcher(ctx=ctx)
    # No db_context patch needed — empty allowlist returns early.
    tools = await d.build_tools("realtime")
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
        tools = await tool_dispatcher.build_tools("realtime")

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
            f"{DISPATCH_MODULE}.dispatch_integration_tool", new=AsyncMock(return_value="hello")
        ) as mock_dispatch:
            output = await tool_dispatcher.execute_integration_tool(
                "yclients_book_appointment",
                {"service_id": 1},
            )

    assert output == "hello"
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
    assert "Не удалось" in output or "не удалось" in output
