import asyncio
from unittest.mock import AsyncMock

from tests.handlers._factories import make_web_handler

from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.lines import TOOL_FILLER_LINES


async def _let_the_loop_turn(*_):
    await asyncio.sleep(0.01)


def _handler():
    handler = make_web_handler()
    handler.provider_ws = AsyncMock()
    handler.provider_ws.state.name = "OPEN"
    handler._cp_play_pcm = AsyncMock(return_value=True)
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler.clock.wait = AsyncMock(side_effect=_let_the_loop_turn)
    return handler


def _lines_spoken(handler) -> list[str]:
    return [call.args[0] for call in handler._cp_play_reengagement.await_args_list]


async def test_a_wait_is_bridged_by_a_spoken_filler_line():
    handler = _handler()

    assert await handler._cp_bridge_the_wait() is True

    assert _lines_spoken(handler) == [TOOL_FILLER_LINES[0]]
    assert handler._cp_play_pcm.await_args_list == []


async def test_the_knowledge_bridge_speaks_while_the_answer_is_still_being_written():
    handler = _handler()
    answer_ready = asyncio.Event()

    async def slow_answer(query, turn, evidence):
        await answer_ready.wait()
        return None

    async def release_after_the_line(*args):
        answer_ready.set()
        return True

    handler._cp_generate_off_band_answer = slow_answer
    handler._cp_play_reengagement = AsyncMock(side_effect=release_after_the_line)

    await handler._cp_answer_while_bridging_once(handler.provider_ws, "сколько стоит", "")

    assert _lines_spoken(handler) == [TOOL_FILLER_LINES[0]]


async def test_a_filler_the_caller_talked_over_sends_the_knowledge_answer_down_the_compensation_path():
    handler = _handler()
    handler._cp_play_reengagement = AsyncMock(return_value=False)
    handler._cp_generate_off_band_answer = AsyncMock(return_value=None)
    handler.turn.caller_speaking = True

    assert await handler._cp_answer_while_bridging_once(handler.provider_ws, "сколько стоит", "") is True
    assert handler._cp_drain_compensations()[CompensationEnum.KB_OFF_BAND_ANSWER.value] == 1
