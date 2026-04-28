from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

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
from src.enums.common import LanguageEnum
from src.enums.integration import IntegrationProviderEnum
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.integrations import registry as integration_registry
from src.services.custom_tool import ToolExecutionResult
from src.services.knowledge import SearchOutcome, SearchResult

DISPATCH_MODULE = "src.handlers.call_helpers.tool_dispatch"


@pytest.mark.parametrize(
    "fmt,extract_name",
    [
        ("realtime", lambda t: t.get("name")),
        ("chat", lambda t: t["function"]["name"]),
    ],
    ids=["realtime", "chat"],
)
async def test_build_tools_always_includes_end_call(tool_dispatcher, fmt, extract_name):
    tools = await tool_dispatcher.build_tools(fmt)
    tool_names = [extract_name(t) for t in tools]
    assert END_CALL.name in tool_names


async def test_build_tools_realtime_format(tool_dispatcher):
    tools = await tool_dispatcher.build_tools("realtime")
    end_call = next(t for t in tools if t.get("name") == END_CALL.name)
    assert end_call["type"] == "function"
    assert "description" in end_call
    assert "parameters" in end_call


async def test_build_tools_chat_format(tool_dispatcher):
    tools = await tool_dispatcher.build_tools("chat")
    end_call = next(t for t in tools if t["function"]["name"] == END_CALL.name)
    assert end_call["type"] == "function"
    assert "function" in end_call
    assert "description" in end_call["function"]


@pytest.mark.parametrize(
    "include_twilio,expected_present",
    [
        (False, False),
        (True, True),
    ],
    ids=["excluded_by_default", "included_when_requested"],
)
async def test_build_tools_twilio_tools(assistant_config_factory, include_twilio, expected_present):
    config = assistant_config_factory(
        enabled_builtin_tools=[
            BuiltinToolEnum.TRANSFER,
            BuiltinToolEnum.DTMF,
            BuiltinToolEnum.SMS,
            BuiltinToolEnum.SCHEDULE_CALLBACK,
            BuiltinToolEnum.SEND_NOTIFICATION_EMAIL,
        ]
    )
    ctx = ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="test")
    with patch(f"{DISPATCH_MODULE}.get_custom_tool_service") as mock_get:
        mock_get.return_value = MagicMock()
        d = ToolDispatcher(ctx=ctx)
    tools = await d.build_tools("realtime", include_twilio_tools=include_twilio)
    tool_names = [t.get("name") for t in tools]
    for tool_def in (TRANSFER_CALL, SEND_DTMF, SEND_SMS, SCHEDULE_CALLBACK, SEND_NOTIFICATION_EMAIL):
        assert (tool_def.name in tool_names) is expected_present


@pytest.mark.parametrize(
    "has_knowledge,expected_present",
    [
        (False, False),
        (True, True),
    ],
    ids=["no_documents", "has_documents"],
)
async def test_build_tools_search_knowledge(tool_dispatcher, has_knowledge, expected_present):
    tool_dispatcher.has_knowledge = has_knowledge
    tool_dispatcher.knowledge_checked = True
    tools = await tool_dispatcher.build_tools("realtime")
    tool_names = [t.get("name") for t in tools]
    assert (SEARCH_KNOWLEDGE.name in tool_names) is expected_present


@pytest.mark.parametrize(
    "fmt,extract_name",
    [
        ("realtime", lambda t: t.get("name")),
        ("chat", lambda t: t.get("function", {}).get("name")),
    ],
    ids=["realtime", "chat"],
)
async def test_build_tools_includes_custom_tools(assistant_config_factory, fmt, extract_name):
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
    tool_names = [extract_name(t) for t in tools]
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


async def test_search_knowledge_returns_formatted_results(tool_dispatcher):
    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db = AsyncMock()
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)

        with patch(f"{DISPATCH_MODULE}.KnowledgeService") as MockKS:
            mock_ks = AsyncMock()
            mock_ks.search = AsyncMock(
                return_value=SearchOutcome(
                    results=[
                        SearchResult(
                            text="Chunk about pricing: $99/mo",
                            filename="pricing.md",
                            score=0.92,
                            chunk_index=0,
                            document_id="doc-1",
                        ),
                        SearchResult(
                            text="Chunk about support hours",
                            filename="support.md",
                            score=0.85,
                            chunk_index=1,
                            document_id="doc-2",
                        ),
                    ],
                    embedding_tokens=0,
                )
            )
            MockKS.return_value = mock_ks

            result, timing = await tool_dispatcher.search_knowledge("pricing")

    assert "базе знаний" in result
    assert "$99/mo" in result
    assert "pricing.md" in result
    assert "92%" in result
    assert timing is not None
    assert "total_ms" in timing


async def test_search_knowledge_returns_no_results_message(tool_dispatcher):
    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db = AsyncMock()
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)

        with patch(f"{DISPATCH_MODULE}.KnowledgeService") as MockKS:
            mock_ks = AsyncMock()
            mock_ks.search = AsyncMock(return_value=SearchOutcome(results=[], embedding_tokens=0))
            MockKS.return_value = mock_ks

            result, timing = await tool_dispatcher.search_knowledge("nonexistent topic")

    assert "не нашёл" in result
    assert timing is not None


async def test_search_knowledge_returns_error_on_exception(tool_dispatcher):
    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db_ctx.return_value.__aenter__ = AsyncMock(side_effect=Exception("DB error"))

        result, timing = await tool_dispatcher.search_knowledge("anything")

    assert "не получается" in result
    assert timing is not None
    assert "error" in timing


async def test_search_knowledge_passes_correct_params(tool_dispatcher):
    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db = AsyncMock()
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)

        with patch(f"{DISPATCH_MODULE}.KnowledgeService") as MockKS:
            mock_ks = AsyncMock()
            mock_ks.search = AsyncMock(return_value=SearchOutcome(results=[], embedding_tokens=0))
            MockKS.return_value = mock_ks

            _result, _timing = await tool_dispatcher.search_knowledge("test query")

            mock_ks.search.assert_awaited_once_with(
                workspace_id=tool_dispatcher.ctx.assistant_config.workspace_id,
                query="test query",
                limit=3,
                assistant_id=tool_dispatcher.ctx.assistant_id,
            )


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
    assert END_CALL.name in tool_names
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

    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db_ctx.return_value.__aenter__ = AsyncMock(side_effect=Exception("kaboom"))
        output = await tool_dispatcher.execute_integration_tool("yclients_book_appointment", {})

    assert output is not None
    assert "Не удалось" in output or "не удалось" in output
