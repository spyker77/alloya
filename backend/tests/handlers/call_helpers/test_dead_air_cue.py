import asyncio
from unittest.mock import AsyncMock, patch

from tests.handlers._factories import make_web_handler

import src.handlers.call_helpers.cues as cues
from src.config import CONFIG
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.cues import DEAD_AIR_CUE_TEXT
from src.handlers.call_helpers.lines import TOOL_FILLER_LINES


async def _let_the_loop_turn(*_):
    await asyncio.sleep(0.01)


SPOKEN = b"\x00\x00" * 1760 + b"\x10\x27" * 8000


def _handler(monkeypatch, cue_enabled: bool):
    monkeypatch.setattr(CONFIG, "DEAD_AIR_CUE", cue_enabled)
    handler = make_web_handler()
    handler.provider_ws = AsyncMock()
    handler.provider_ws.state.name = "OPEN"
    handler._cp_play_pcm = AsyncMock(return_value=True)
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_synthesize_reengagement = AsyncMock(return_value=SPOKEN)
    handler.clock.wait = AsyncMock(side_effect=_let_the_loop_turn)
    cues._cache.clear()
    return handler


def _cue_played(handler) -> list[str]:
    return [call.args[2] for call in handler._cp_play_pcm.await_args_list]


def _lines_spoken(handler) -> list[str]:
    return [call.args[0] for call in handler._cp_play_reengagement.await_args_list]


async def test_with_the_cue_off_the_wait_is_bridged_by_the_word_line_exactly_as_before(monkeypatch):
    handler = _handler(monkeypatch, cue_enabled=False)

    assert await handler._cp_bridge_the_wait(lambda: True) is True

    assert _cue_played(handler) == []
    assert _lines_spoken(handler) == [TOOL_FILLER_LINES[0]]


async def test_a_wait_that_outlives_the_budget_gets_the_sound_first_and_the_words_after(monkeypatch):
    handler = _handler(monkeypatch, cue_enabled=True)
    assert await handler._cp_bridge_the_wait(lambda: True) is True

    assert _cue_played(handler) == [DEAD_AIR_CUE_TEXT]
    assert _lines_spoken(handler) == [TOOL_FILLER_LINES[0]]
    assert handler._cp_compensations[CompensationEnum.DEAD_AIR_CUE.value] == 1


async def test_a_wait_that_ends_inside_the_budget_costs_the_caller_only_the_sound(monkeypatch):
    handler = _handler(monkeypatch, cue_enabled=True)
    assert await handler._cp_bridge_the_wait(lambda: False) is True

    assert _cue_played(handler) == [DEAD_AIR_CUE_TEXT]
    assert _lines_spoken(handler) == []


async def test_a_caller_who_starts_talking_during_the_sound_is_not_talked_over_by_the_words(monkeypatch):
    handler = _handler(monkeypatch, cue_enabled=True)
    with patch.object(type(handler), "_cp_caller_speaking", property(lambda self: True)):
        assert await handler._cp_bridge_the_wait(lambda: True) is True

    assert _lines_spoken(handler) == []


async def test_a_cue_that_cannot_be_synthesized_falls_back_to_silence_not_a_crash(monkeypatch):
    handler = _handler(monkeypatch, cue_enabled=True)
    handler._cp_synthesize_reengagement = AsyncMock(return_value=None)

    assert await handler._cp_bridge_the_wait(lambda: True) is False

    assert _cue_played(handler) == []
    assert _lines_spoken(handler) == []


async def test_the_knowledge_bridge_plays_the_sound_while_the_answer_is_still_being_written(monkeypatch):
    handler = _handler(monkeypatch, cue_enabled=True)
    answer_ready = asyncio.Event()

    async def slow_answer(query, turn, evidence):
        await answer_ready.wait()
        return None

    handler._cp_generate_off_band_answer = slow_answer

    async def release_after_cue(*args):
        answer_ready.set()
        return True

    handler._cp_play_pcm = AsyncMock(side_effect=release_after_cue)

    await handler._cp_answer_while_bridging_once(handler.provider_ws, "сколько стоит", "")

    assert _cue_played(handler) == [DEAD_AIR_CUE_TEXT]
    assert _lines_spoken(handler) == []
