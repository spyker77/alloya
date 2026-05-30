from uuid import uuid4

from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.schemas.call import TeammateRef


def _dispatcher(config):
    return ToolDispatcher(ctx=ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="s"))


async def test_transfer_tool_present_with_teammates(assistant_config_factory):
    config = assistant_config_factory(
        teammates=[
            TeammateRef(assistant_id=uuid4(), name="Designer", description="d"),
            TeammateRef(assistant_id=uuid4(), name="Architect", description="a"),
        ]
    )
    tools = await _dispatcher(config).build_tools("realtime")

    transfer = next((t for t in tools if t.get("name") == "transfer_to_assistant"), None)
    assert transfer is not None
    assert sorted(transfer["parameters"]["properties"]["target"]["enum"]) == ["Architect", "Designer"]


async def test_transfer_tool_absent_without_teammates(assistant_config_factory):
    config = assistant_config_factory(teammates=[])
    tools = await _dispatcher(config).build_tools("realtime")
    assert not any(t.get("name") == "transfer_to_assistant" for t in tools)


async def test_transfer_tool_present_in_responses_format(assistant_config_factory):
    config = assistant_config_factory(teammates=[TeammateRef(assistant_id=uuid4(), name="Designer", description="d")])
    tools = await _dispatcher(config).build_tools("responses")
    assert any(t.get("name") == "transfer_to_assistant" for t in tools)
