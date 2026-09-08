from unittest.mock import AsyncMock, Mock

import pytest
from tests.handlers._factories import make_call_handler, make_web_handler

from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE

LEGS = pytest.mark.parametrize("factory", [make_call_handler, make_web_handler], ids=["telephony", "web"])

FIRST = "мне нужно записаться"
GROWN = "мне нужно записаться на четверг"


def quiet(handler):
    handler.update_call_messages = AsyncMock(return_value=True)
    handler._launch_control_decision = Mock()
    handler._cp_launch_kb_prefetch = Mock()
    handler._cp_launch_kb_speculation = Mock()
    handler._cp_commit_caller_turn = AsyncMock()
    handler._cp_commit_injected_line = AsyncMock()
    return handler


def committed(handler) -> list[str]:
    return [call.args[0] for call in handler._cp_commit_caller_turn.await_args_list]


@LEGS
async def test_the_provider_growing_prefix_is_committed_once_when_a_turn_is_answered(factory):
    handler = quiet(factory())

    await handler._cp_ingest_caller_transcript(FIRST)
    handler._cp_mark_turn_answered(handler._cp_caller_turns)
    await handler._cp_ingest_caller_transcript(GROWN)

    assert committed(handler) == [FIRST, "на четверг"]


@LEGS
async def test_an_aside_spoken_over_an_unanswered_turn_also_closes_its_span(factory):
    handler = quiet(factory())

    await handler._cp_ingest_caller_transcript(FIRST)
    await handler._cp_commit_aside(IDLE_REENGAGE_LINE)
    await handler._cp_ingest_caller_transcript(GROWN)

    assert committed(handler) == [FIRST, "на четверг"]
    handler._cp_commit_injected_line.assert_awaited_once_with(IDLE_REENGAGE_LINE)
