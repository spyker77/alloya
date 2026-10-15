from unittest.mock import ANY, AsyncMock

import orjson

from src.enums.integration import IntegrationOutcomeStatusEnum
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.readback import ReadbackEvidence
from src.integrations.base import IntegrationOutcome
from tests.handlers._factories import make_web_handler

BOOK = "yclients_book_appointment"
MCP_TOOL = "mcp_abcd1234_search"


def _handler():
    h = make_web_handler()
    h.session_id = "web-tools"
    h.send_to_browser = AsyncMock()
    h.dispatcher.execute_integration_tool = AsyncMock(return_value=None)
    h.dispatcher.execute_mcp_tool = AsyncMock(return_value=None)
    return h


def _fenced(output: str) -> str:
    assert output.startswith("<tool_result>") and output.endswith("</tool_result>")
    return output.removeprefix("<tool_result>").removesuffix("</tool_result>").strip()


def _tool_response(h) -> dict | None:
    for call in h.provider_ws.send.call_args_list:
        payload = provider_event(call.args[0])
        if payload.get("type") == "conversation.item.create":
            return payload["item"]
    return None


async def test_an_integration_tool_answers_the_model_and_shows_in_the_browser():
    h = _handler()
    h.dispatcher.execute_integration_tool = AsyncMock(return_value=IntegrationOutcome.written("Запись создана.", "7"))

    await h._handle_tool_call({"name": BOOK, "call_id": "c1", "arguments": '{"service_id": 42}'}, lambda: True)

    h.dispatcher.execute_integration_tool.assert_awaited_once_with(
        BOOK,
        {"service_id": 42},
        h.dispatcher.generation,
        ANY,
        ANY,
    )
    assert h.dispatcher.execute_integration_tool.await_args.args[3]() is True
    assert h.dispatcher.execute_integration_tool.await_args.args[4]() == ReadbackEvidence(None, ())
    h.dispatcher.execute_mcp_tool.assert_not_awaited()
    assert orjson.loads(_fenced(_tool_response(h)["output"])) == {
        "status": IntegrationOutcomeStatusEnum.CONFIRMED,
        "result": "Запись создана.",
    }
    shown = [c.args[0]["action_outcome"] for c in h.send_to_browser.call_args_list if "action_outcome" in c.args[0]]
    assert len(shown) == 1
    assert shown[0]["tool_name"] == BOOK
    assert shown[0]["outcome"] == "confirmed"


async def test_an_mcp_tool_is_dispatched_when_no_integration_claims_the_name():
    h = _handler()
    h.dispatcher.execute_mcp_tool = AsyncMock(return_value=IntegrationOutcome.read("нашёл три записи"))

    await h._handle_tool_call({"name": MCP_TOOL, "call_id": "c2", "arguments": '{"q": "x"}'}, lambda: True)

    h.dispatcher.execute_mcp_tool.assert_awaited_once_with(MCP_TOOL, {"q": "x"}, h.dispatcher.generation, ANY, ANY)
    assert h.dispatcher.execute_mcp_tool.await_args.args[3]() is True
    assert h.dispatcher.execute_mcp_tool.await_args.args[4]() == ReadbackEvidence(None, ())
    assert orjson.loads(_fenced(_tool_response(h)["output"])) == {
        "status": IntegrationOutcomeStatusEnum.READ,
        "result": "нашёл три записи",
    }
    assert any("нашёл три записи" in message.content for message in h.state.messages)


async def test_an_unclaimed_tool_still_gets_an_answer():
    h = _handler()

    await h._handle_tool_call({"name": "unknown_tool", "call_id": "c3", "arguments": "{}"}, lambda: True)

    envelope = orjson.loads(_fenced(_tool_response(h)["output"]))
    assert envelope["status"] == IntegrationOutcomeStatusEnum.BLOCKED
    assert orjson.loads(envelope["result"])["status"] == "not_available"


async def test_malformed_arguments_do_not_break_dispatch():
    h = _handler()
    h.dispatcher.execute_mcp_tool = AsyncMock(return_value=IntegrationOutcome.read("ok"))

    await h._handle_tool_call({"name": MCP_TOOL, "call_id": "c4", "arguments": "{not json"}, lambda: True)

    h.dispatcher.execute_mcp_tool.assert_awaited_once_with(MCP_TOOL, None, h.dispatcher.generation, ANY, ANY)
    assert h.dispatcher.execute_mcp_tool.await_args.args[4]() == ReadbackEvidence(None, ())
