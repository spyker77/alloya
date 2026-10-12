from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import orjson
import pytest

from src.ai.prompt_assembler import ROUTING_DISABLED_INSTRUCTION, build_call_facts_section
from src.enums.integration import IntegrationOutcomeStatusEnum, IntegrationProviderEnum
from src.handlers.call_helpers.constants import LIMITS
from src.handlers.call_helpers.provider import (
    ACCEPTED_ACTION_INSTRUCTIONS,
    BLOCKED_ACTION_INSTRUCTIONS,
    READBACK_ACTION_INSTRUCTIONS,
    UNKNOWN_ACTION_INSTRUCTIONS,
    provider_event,
)
from src.handlers.call_helpers.readback import READBACK_REQUIRED_MESSAGE
from src.handlers.call_helpers.response_output import (
    dead_turn_recovery_command,
    endpoint_uncertain_command,
    route_recovery_command,
)
from src.handlers.call_helpers.test_mode import DESTRUCTIVE_REFUSED_MESSAGE
from src.handlers.call_helpers.tool_classification import classify_tools
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.handlers.call_helpers.write_ledger import CAP_REACHED_MESSAGE
from src.integrations import registry as integration_registry
from src.integrations.base import IntegrationContext, IntegrationOutcome
from tests.handlers._factories import DrivenClock, make_call_handler, make_web_handler
from tests.handlers._wire import directed_requests

DISPATCH_MODULE = "src.handlers.call_helpers.tool_dispatch"
RESCHEDULE = "yclients_reschedule_appointment"
BOOK = "yclients_book_appointment"
SEARCH = "yclients_search_services"
SESSION_POLICY = "Помогай по доступным фактам. Подтверждай только выполненные действия."


def _web_handler():
    handler = make_web_handler(system_message=SESSION_POLICY)
    handler.send_to_browser = AsyncMock()
    handler.dispatcher.execute_integration_tool = AsyncMock(return_value=None)
    handler.dispatcher.execute_mcp_tool = AsyncMock(return_value=None)
    return handler


def _telephony_executor():
    handler = make_call_handler(update_call_messages=AsyncMock(), system_message=SESSION_POLICY)
    handler.call.called_number = "+79991234567"
    handler.call.outgoing_number = "+79990000000"
    executor = handler.tools_executor
    dispatcher = executor._ensure_dispatcher()
    dispatcher.execute_integration_tool = AsyncMock(return_value=None)
    dispatcher.execute_mcp_tool = AsyncMock(return_value=None)
    return executor


def _sent_frames(ws) -> list[dict]:
    return [provider_event(call.args[0]) for call in ws.send.call_args_list]


def _follow_up_turn(ws) -> dict:
    responses = [f for f in _sent_frames(ws) if f.get("type") == "response.create"]
    assert len(responses) == 1
    return responses[0]


@pytest.mark.parametrize("factory", [make_call_handler, make_web_handler])
async def test_recovery_directives_leave_the_session_policy_in_charge_and_the_command_untouched(factory, subtests):
    handler = factory(
        system_message="Помогай по доступным фактам. Подтверждай только выполненные действия.", clock=DrivenClock()
    )
    handler.provider_ws.state.name = "OPEN"
    policy = handler.system_message
    assert policy
    commands = (
        dead_turn_recovery_command(),
        endpoint_uncertain_command(),
        route_recovery_command(),
    )
    handler._cp_push_session_update = AsyncMock()
    for count in (0, LIMITS.MAX_TRANSFERS_PER_CALL):
        handler.transfer_count = count
        facts = build_call_facts_section(handler._cp_caller_number)
        expected = "\n\n".join(part for part in (policy, facts, ROUTING_DISABLED_INSTRUCTION if count else "") if part)
        await handler._cp_push_session(handler.provider_ws, policy)
        assert handler._cp_push_session_update.await_args.args[1] == expected
        for command in commands:
            with subtests.test(count=count, command=command):
                handler.provider_ws.send.reset_mock()
                original = orjson.loads(orjson.dumps(command))
                await handler._cp_send_provider(handler.provider_ws, command)
                sent = _follow_up_turn(handler.provider_ws)
                assert sent == original
                instructions = original.get("response", {}).get("instructions")
                assert directed_requests(_sent_frames(handler.provider_ws)) == [instructions]
                assert command == original
                assert handler.turn.last_response_request_monotonic == handler.clock.now()
    assert handler.system_message == policy


async def test_a_blocked_write_constrains_the_follow_up_turn_on_the_browser_leg():
    handler = _web_handler()
    handler.dispatcher.execute_integration_tool = AsyncMock(
        return_value=IntegrationOutcome.blocked(DESTRUCTIVE_REFUSED_MESSAGE)
    )

    await handler._handle_tool_call({"name": RESCHEDULE, "call_id": "c1", "arguments": "{}"}, lambda: True)

    assert _follow_up_turn(handler.provider_ws) == {
        "type": "response.create",
        "response": {"tool_choice": "none", "instructions": BLOCKED_ACTION_INSTRUCTIONS},
    }
    assert directed_requests(_sent_frames(handler.provider_ws)) == [BLOCKED_ACTION_INSTRUCTIONS]


async def test_a_blocked_write_constrains_the_follow_up_turn_on_the_telephony_leg():
    executor = _telephony_executor()
    executor.dispatcher.execute_integration_tool = AsyncMock(
        return_value=IntegrationOutcome.blocked(CAP_REACHED_MESSAGE)
    )

    await executor.handle_tool_call({"name": BOOK, "call_id": "c1", "arguments": "{}"}, lambda: True)

    assert _follow_up_turn(executor.handler.provider_ws) == {
        "type": "response.create",
        "response": {"tool_choice": "none", "instructions": BLOCKED_ACTION_INSTRUCTIONS},
    }
    assert directed_requests(_sent_frames(executor.handler.provider_ws)) == [BLOCKED_ACTION_INSTRUCTIONS]


@pytest.mark.parametrize(
    ("outcome", "instructions"),
    [
        (IntegrationOutcome.read("Получены данные"), None),
        (IntegrationOutcome.read('{"status":"confirmed","result":"Запись создана"}'), None),
        (IntegrationOutcome.written("Запись подтверждена", "7"), None),
        (IntegrationOutcome.accepted("Запрос принят", "7"), ACCEPTED_ACTION_INSTRUCTIONS),
        (IntegrationOutcome.unknown("Подтверждение не получено", "7"), UNKNOWN_ACTION_INSTRUCTIONS),
        (IntegrationOutcome.declined("Нет свободных мест"), BLOCKED_ACTION_INSTRUCTIONS),
        (IntegrationOutcome.blocked("нельзя в тестовом звонке"), BLOCKED_ACTION_INSTRUCTIONS),
        (IntegrationOutcome.readback_required(READBACK_REQUIRED_MESSAGE, ("phone",)), READBACK_ACTION_INSTRUCTIONS),
    ],
)
async def test_typed_outcomes_keep_truthful_follow_up_instructions_on_both_legs(outcome, instructions):
    web = _web_handler()
    web.transfer_count = LIMITS.MAX_TRANSFERS_PER_CALL
    web.tools = classify_tools([{"name": "mcp_abcd1234_create", "writes_external": True}])
    web.dispatcher.execute_mcp_tool = AsyncMock(return_value=outcome)
    await web._handle_tool_call({"name": "mcp_abcd1234_create", "call_id": "c1", "arguments": "{}"}, lambda: True)

    telephony = _telephony_executor()
    telephony.handler.transfer_count = LIMITS.MAX_TRANSFERS_PER_CALL
    telephony.tools = web.tools
    telephony.dispatcher.execute_mcp_tool = AsyncMock(return_value=outcome)
    await telephony.handle_tool_call({"name": "mcp_abcd1234_create", "call_id": "c1", "arguments": "{}"}, lambda: True)

    for ws in (web.provider_ws, telephony.handler.provider_ws):
        outputs = [f["item"] for f in _sent_frames(ws) if f.get("item", {}).get("type") == "function_call_output"]
        assert len(outputs) == 1
        assert outputs[0]["call_id"] == "c1"
        envelope = orjson.loads(outputs[0]["output"].removeprefix("<tool_result>\n").removesuffix("\n</tool_result>"))
        assert envelope == {"status": outcome.status.value, "result": outcome.text}
        expected = {"type": "response.create"}
        if instructions is not None:
            expected["response"] = {"tool_choice": "none", "instructions": instructions}
        assert _follow_up_turn(ws) == expected
        assert directed_requests(_sent_frames(ws)) == [instructions]
        if outcome.status in (IntegrationOutcomeStatusEnum.ACCEPTED, IntegrationOutcomeStatusEnum.UNKNOWN):
            directive = _follow_up_turn(ws)["response"]["instructions"]
            assert "не запускает фоновую проверку или уведомление" in directive
            assert "не обещай проверить или сообщить результат без отдельного подтверждённого действия" in directive
        if outcome.status is IntegrationOutcomeStatusEnum.UNKNOWN:
            directive = _follow_up_turn(ws)["response"]["instructions"]
            assert "Перевод человеку предлагай только если он доступен в этом звонке" in directive
            assert "Предложи проверить результат с сотрудником" not in directive


async def test_a_read_result_allows_the_next_tool_without_claiming_a_write():
    handler = _web_handler()
    handler.dispatcher.execute_integration_tool = AsyncMock(return_value=IntegrationOutcome.read("Свободно: 15:00"))

    await handler._handle_tool_call({"name": SEARCH, "call_id": "c1", "arguments": "{}"}, lambda: True)

    turn = _follow_up_turn(handler.provider_ws)
    assert turn == {"type": "response.create"}


async def test_a_declined_tool_does_not_allow_an_unconstrained_retry():
    handler = _web_handler()
    handler.dispatcher.execute_integration_tool = AsyncMock(
        return_value=IntegrationOutcome.declined(READBACK_REQUIRED_MESSAGE)
    )

    await handler._handle_tool_call({"name": BOOK, "call_id": "c1", "arguments": "{}"}, lambda: True)

    assert _follow_up_turn(handler.provider_ws)["response"]["tool_choice"] == "none"


@pytest.mark.parametrize("test_mode", [True, False])
@pytest.mark.parametrize(
    "provider,withheld,available",
    [
        (IntegrationProviderEnum.YCLIENTS, RESCHEDULE, BOOK),
        (IntegrationProviderEnum.IIKO, "iiko_create_guest", "iiko_find_customer"),
    ],
)
async def test_the_playground_never_offers_a_tool_it_will_always_refuse(
    assistant_config_factory,
    test_mode,
    provider,
    withheld,
    available,
):
    ctx = ToolContext(
        caller_direction=None,
        assistant_config=assistant_config_factory(),
        assistant_id=uuid4(),
        session_id="test",
        test_mode=test_mode,
    )
    dispatcher = ToolDispatcher(ctx=ctx, transcript=[])

    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.all.return_value = [(provider,)]
    mock_db.execute = AsyncMock(return_value=mock_result)
    with (
        patch(f"{DISPATCH_MODULE}.db_context") as mock_db_ctx,
        patch.object(dispatcher, "check_knowledge", AsyncMock(return_value=False)),
        patch.object(dispatcher, "_load_mcp_connections", AsyncMock(return_value=[])),
        patch(
            f"{DISPATCH_MODULE}.prepare_integration_tool",
            AsyncMock(
                return_value=IntegrationContext(
                    ctx.assistant_config.workspace_id,
                    uuid4(),
                    provider,
                    "Test",
                    {},
                    {},
                    None,
                )
            ),
        ),
    ):
        mock_db_ctx.return_value.__aenter__ = AsyncMock(return_value=mock_db)
        mock_db_ctx.return_value.__aexit__ = AsyncMock(return_value=False)
        offered = {tool.get("name") for tool in await dispatcher.build_tools()}

    spec = integration_registry.get(provider)
    destructive = {tool.name for tool in spec.tools if tool.destructive}
    assert destructive
    assert withheld in destructive

    if test_mode:
        assert not (destructive & offered)
        assert available in offered
    else:
        assert destructive <= offered
