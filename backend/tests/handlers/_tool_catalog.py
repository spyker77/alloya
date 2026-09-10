from unittest.mock import AsyncMock, patch

from src.handlers.call_helpers.tool_dispatch import ToolDispatcher


async def offer_integrations(dispatcher: ToolDispatcher, definitions) -> list[dict]:
    with (
        patch.object(dispatcher, "check_knowledge", AsyncMock(return_value=False)),
        patch.object(dispatcher, "_integration_tool_definitions", AsyncMock(return_value=list(definitions))),
        patch.object(dispatcher, "_mcp_tool_definitions", AsyncMock(return_value=[])),
    ):
        return await dispatcher.build_tools()
