from unittest.mock import AsyncMock

import orjson
import pytest

from src.enums.integration import IntegrationOutcomeStatusEnum
from src.handlers.call_helpers.provider import (
    ACCEPTED_ACTION_INSTRUCTIONS,
    BLOCKED_ACTION_INSTRUCTIONS,
    READBACK_ACTION_INSTRUCTIONS,
    UNKNOWN_ACTION_INSTRUCTIONS,
    send_tool_response,
)
from src.integrations.base import IntegrationOutcome


async def _send_command(ws, payload: dict) -> bool:
    await ws.send(orjson.dumps(payload).decode())
    return True


@pytest.mark.parametrize(
    ("status", "directive"),
    [
        (IntegrationOutcomeStatusEnum.ACCEPTED, ACCEPTED_ACTION_INSTRUCTIONS),
        (IntegrationOutcomeStatusEnum.DECLINED, BLOCKED_ACTION_INSTRUCTIONS),
        (IntegrationOutcomeStatusEnum.UNKNOWN, UNKNOWN_ACTION_INSTRUCTIONS),
        (IntegrationOutcomeStatusEnum.BLOCKED, BLOCKED_ACTION_INSTRUCTIONS),
        (IntegrationOutcomeStatusEnum.READBACK_REQUIRED, READBACK_ACTION_INSTRUCTIONS),
    ],
    ids=["accepted", "declined", "unknown", "blocked", "readback_required"],
)
async def test_a_tool_outcome_rule_reaches_the_shared_request_owner_after_its_receipt(status, directive):
    ws = AsyncMock()

    requested = await send_tool_response(
        ws,
        "call_1",
        "book",
        IntegrationOutcome(text="нет ответа", status=status),
        "call",
        lambda: True,
        _send_command,
        _send_command,
    )

    sent = [orjson.loads(call.args[0]) for call in ws.send.call_args_list]
    assert requested
    assert [event["type"] for event in sent] == [
        "conversation.item.create",
        "response.create",
    ]
    assert sent[0]["item"]["type"] == "function_call_output"
    assert sent[1]["response"]["instructions"] == directive


async def test_a_tool_response_without_a_socket_or_a_call_id_sends_nothing():
    ws = AsyncMock()

    without_socket = await send_tool_response(
        None,
        "call_1",
        "book",
        IntegrationOutcome.read("результат"),
        "Call c",
        lambda: True,
        _send_command,
        _send_command,
    )
    without_call = await send_tool_response(
        ws,
        "",
        "book",
        IntegrationOutcome.read("результат"),
        "Call c",
        lambda: True,
        _send_command,
        _send_command,
    )

    ws.send.assert_not_called()
    assert (without_socket, without_call) == (False, False)


async def test_a_refused_receipt_is_not_followed_by_a_reply_request():
    ws = AsyncMock()

    async def refused(_ws, _item):
        return False

    requested = await send_tool_response(
        ws,
        "call_1",
        "book",
        IntegrationOutcome.blocked("нельзя"),
        "Call c",
        lambda: True,
        refused,
        _send_command,
    )
    assert requested is False
    ws.send.assert_not_awaited()


async def test_a_confirmed_tool_outcome_asks_for_the_reply_with_nothing_to_whisper():
    ws = AsyncMock()

    await send_tool_response(
        ws,
        "call_1",
        "book",
        IntegrationOutcome.written("записано"),
        "call",
        lambda: True,
        _send_command,
        _send_command,
    )

    sent = [orjson.loads(call.args[0]) for call in ws.send.call_args_list]
    assert [event["type"] for event in sent] == ["conversation.item.create", "response.create"]
