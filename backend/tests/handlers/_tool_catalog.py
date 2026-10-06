from unittest.mock import AsyncMock, patch

from src.handlers.call_helpers.tool_dispatch import ToolDispatcher
from src.integrations import registry
from src.integrations.base import IntegrationContext


def capture_integrations(dispatcher: ToolDispatcher, definitions, monkeypatch) -> list:
    async def fake_refresh(context, is_current):
        return context if is_current() else None

    monkeypatch.setattr("src.handlers.call_helpers.tool_dispatch.refresh_integration_context", fake_refresh)
    definitions = list(definitions)
    config = dispatcher.ctx.assistant_config
    connections = config.enabled_integration_connection_ids
    dispatcher.integration_targets = {
        tool.name: IntegrationContext(
            config.workspace_id,
            connections[0] if connections else config.workspace_id,
            registry.find_by_tool_name(tool.name).provider,
            "Test connection",
            {},
            {},
            dispatcher.ctx.caller_direction,
        )
        for tool in definitions
    }
    return definitions


async def offer_integrations(dispatcher: ToolDispatcher, definitions, monkeypatch) -> list[dict]:
    definitions = capture_integrations(dispatcher, definitions, monkeypatch)
    with (
        patch.object(dispatcher, "check_knowledge", AsyncMock(return_value=False)),
        patch.object(dispatcher, "_integration_tool_definitions", AsyncMock(return_value=list(definitions))),
        patch.object(dispatcher, "_mcp_tool_definitions", AsyncMock(return_value=[])),
    ):
        return await dispatcher.build_tools()
