from uuid import uuid4

from src.enums.assistant import BuiltinToolEnum
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.schemas.call import TeammateRef


def _dispatcher(config):
    return ToolDispatcher(ctx=ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="s"))


async def test_team_gets_no_control_tools(assistant_config_factory):
    config = assistant_config_factory(
        teammates=[TeammateRef(assistant_id=uuid4(), name="Designer", description="d")],
        enabled_builtin_tools=[BuiltinToolEnum.TRANSFER],
    )
    tools = await _dispatcher(config).build_tools("realtime", include_followup_tools=True)
    names = {t.get("name") for t in tools}
    assert "transfer_to_assistant" not in names
    assert "end_call" not in names
    assert "transfer_to_human" not in names


async def test_non_team_gets_no_control_flow_tools(assistant_config_factory):
    # Control plane owns end/escalate/route for every call — the model gets no control-flow tools.
    config = assistant_config_factory(teammates=[])
    tools = await _dispatcher(config).build_tools("realtime")
    names = {t.get("name") for t in tools}
    assert "end_call" not in names
    assert "transfer_to_assistant" not in names


async def test_transfer_to_assistant_never_offered_in_responses_format(assistant_config_factory):
    config = assistant_config_factory(teammates=[TeammateRef(assistant_id=uuid4(), name="Designer", description="d")])
    tools = await _dispatcher(config).build_tools("responses")
    assert not any(t.get("name") == "transfer_to_assistant" for t in tools)
