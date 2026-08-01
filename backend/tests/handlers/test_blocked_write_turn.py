from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import orjson
import pytest
from tests.handlers._factories import make_web_handler

from src.enums.integration import IntegrationProviderEnum
from src.handlers.call_helpers.provider import BLOCKED_ACTION_INSTRUCTIONS
from src.handlers.call_helpers.readback import READBACK_REQUIRED_MESSAGE
from src.handlers.call_helpers.test_mode import DESTRUCTIVE_REFUSED_MESSAGE
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.handlers.call_helpers.write_ledger import CAP_REACHED_MESSAGE
from src.integrations import registry as integration_registry
from src.integrations.base import IntegrationOutcome

DISPATCH_MODULE = "src.handlers.call_helpers.tool_dispatch"
RESCHEDULE = "yclients_reschedule_appointment"
BOOK = "yclients_book_appointment"
SEARCH = "yclients_search_services"


def _web_handler():
    handler = make_web_handler()
    handler.send_to_browser = AsyncMock()
    handler.provider_ws = AsyncMock()
    handler.dispatcher = SimpleNamespace(
        execute_integration_tool=AsyncMock(return_value=None),
        execute_mcp_tool=AsyncMock(return_value=None),
        generation=0,
    )
    return handler


def _telephony_executor():
    handler = MagicMock()
    handler.call_id = "test-call"
    handler.update_call_messages = AsyncMock()
    handler.provider_ws = AsyncMock()
    executor = CallToolsExecutor(handler)
    executor.dispatcher = SimpleNamespace(
        execute_integration_tool=AsyncMock(return_value=None),
        execute_mcp_tool=AsyncMock(return_value=None),
        generation=0,
    )
    return executor


def _sent_frames(ws) -> list[dict]:
    return [orjson.loads(call.args[0]) for call in ws.send.call_args_list]


def _follow_up_turn(ws) -> dict:
    responses = [f for f in _sent_frames(ws) if f.get("type") == "response.create"]
    assert len(responses) == 1, f"expected exactly one follow-up turn, got {responses}"
    return responses[0]


async def test_a_blocked_write_constrains_the_follow_up_turn_on_the_browser_leg():
    handler = _web_handler()
    handler.dispatcher.execute_integration_tool = AsyncMock(
        return_value=IntegrationOutcome.blocked(DESTRUCTIVE_REFUSED_MESSAGE)
    )

    await handler._handle_tool_call({"name": RESCHEDULE, "call_id": "c1", "arguments": "{}"})

    turn = _follow_up_turn(handler.provider_ws)
    assert turn["response"]["tool_choice"] == "none", (
        f"the turn after a refused write was unconstrained — the assistant is free to announce a reschedule "
        f"that never happened. frame: {turn}"
    )
    assert turn["response"]["instructions"] == BLOCKED_ACTION_INSTRUCTIONS


async def test_a_blocked_write_constrains_the_follow_up_turn_on_the_telephony_leg():
    executor = _telephony_executor()
    executor.dispatcher.execute_integration_tool = AsyncMock(
        return_value=IntegrationOutcome.blocked(CAP_REACHED_MESSAGE)
    )

    await executor.handle_tool_call({"name": BOOK, "call_id": "c1", "arguments": "{}"})

    turn = _follow_up_turn(executor.handler.provider_ws)
    assert turn["response"]["tool_choice"] == "none", (
        f"dual-handler parity broken: the browser leg constrains the turn after a refused write and telephony "
        f"does not. frame: {turn}"
    )
    assert turn["response"]["instructions"] == BLOCKED_ACTION_INSTRUCTIONS


async def test_a_blocked_mcp_write_constrains_the_follow_up_turn_on_both_legs():
    web = _web_handler()
    web.dispatcher.execute_mcp_tool = AsyncMock(return_value=IntegrationOutcome.blocked("нельзя в тестовом звонке"))
    await web._handle_tool_call({"name": "mcp_abcd1234_create", "call_id": "c1", "arguments": "{}"})

    telephony = _telephony_executor()
    telephony.dispatcher.execute_mcp_tool = AsyncMock(
        return_value=IntegrationOutcome.blocked("нельзя в тестовом звонке")
    )
    await telephony.handle_tool_call({"name": "mcp_abcd1234_create", "call_id": "c1", "arguments": "{}"})

    for ws in (web.provider_ws, telephony.handler.provider_ws):
        assert _follow_up_turn(ws)["response"]["tool_choice"] == "none"


async def test_a_successful_tool_result_drives_an_unconstrained_follow_up_turn():
    handler = _web_handler()
    handler.dispatcher.execute_integration_tool = AsyncMock(return_value=IntegrationOutcome.read("Свободно: 15:00"))

    await handler._handle_tool_call({"name": SEARCH, "call_id": "c1", "arguments": "{}"})

    turn = _follow_up_turn(handler.provider_ws)
    assert turn == {"type": "response.create"}, (
        f"a plain lookup result came back with a constrained turn — the model cannot chain the write that "
        f"follows it. frame: {turn}"
    )


async def test_a_read_back_nudge_is_not_treated_as_a_blocked_write():
    handler = _web_handler()
    handler.dispatcher.execute_integration_tool = AsyncMock(
        return_value=IntegrationOutcome.declined(READBACK_REQUIRED_MESSAGE)
    )

    await handler._handle_tool_call({"name": BOOK, "call_id": "c1", "arguments": "{}"})

    assert _follow_up_turn(handler.provider_ws) == {"type": "response.create"}


@pytest.mark.parametrize("test_mode", [True, False])
async def test_the_playground_never_offers_a_tool_it_will_always_refuse(assistant_config_factory, test_mode):
    ctx = ToolContext(
        assistant_config=assistant_config_factory(),
        assistant_id=uuid4(),
        session_id="test",
        test_mode=test_mode,
    )
    dispatcher = ToolDispatcher(ctx=ctx, transcript=[])

    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.all.return_value = [(IntegrationProviderEnum.YCLIENTS,)]
    mock_db.execute = AsyncMock(return_value=mock_result)
    with patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx:
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)
        offered = {tool.get("name") for tool in await dispatcher.build_tools("realtime")}

    spec = integration_registry.get(IntegrationProviderEnum.YCLIENTS)
    destructive = {tool.name for tool in spec.tools if tool.destructive}
    assert destructive, "yclients must declare destructive tools for this test to mean anything"
    assert RESCHEDULE in destructive

    if test_mode:
        assert not (destructive & offered), (
            f"the playground offers destructive tools it refuses every time — the model calls one, is declined, "
            f"and tells the caller it worked. offered: {sorted(destructive & offered)}"
        )
        assert BOOK in offered, "withholding must be scoped to destructive tools, not to every write"
    else:
        assert destructive <= offered, "a real call must still be able to reschedule and cancel"
