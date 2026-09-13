import asyncio
import contextlib
from unittest.mock import AsyncMock, Mock

import pytest
from tests.handlers._factories import make_call_handler, make_web_handler

from src.handlers.call_helpers import control_plane

FRAGMENT = "мне нужно записаться на"
FINISHED = "хочу записаться на маникюр"

LEGS = pytest.mark.parametrize("factory", [make_call_handler, make_web_handler], ids=["telephony", "web"])


def quiet(handler):
    handler.update_call_messages = AsyncMock(return_value=True)
    handler._launch_control_decision = Mock()
    handler._deliver_released_audio = AsyncMock(return_value=(True, None))
    return handler


@LEGS
async def test_an_unfinished_caller_turn_arms_the_gate_on_both_legs(factory):
    handler = quiet(factory())

    await handler._cp_ingest_caller_transcript({"transcript": FRAGMENT})

    assert handler.turn.patience_deadline is not None
    assert handler._patience_task is not None
    handler._patience_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await handler._patience_task


@LEGS
async def test_a_finished_caller_turn_arms_nothing(factory):
    handler = quiet(factory())

    await handler._cp_ingest_caller_transcript({"transcript": FINISHED})

    assert handler.turn.patience_deadline is None
    assert handler._patience_task is None


@LEGS
async def test_the_held_reply_is_released_through_the_leg_after_the_hold(factory, monkeypatch):
    monkeypatch.setattr(control_plane, "PATIENCE_HOLD_MS", 10)
    monkeypatch.setattr(control_plane, "PATIENCE_RELEASE_SLACK_SECONDS", 0.0)
    handler = quiet(factory())

    await handler._cp_ingest_caller_transcript({"transcript": FRAGMENT})
    assert handler.turn.gate_audio("item-1", "AAAA") == []
    handler.turn.patience_deadline = handler.turn._now() + 0.01
    await handler._patience_task

    handler._deliver_released_audio.assert_awaited_once()
    released = handler._deliver_released_audio.await_args.args[0]
    assert [intent.delta for intent in released] == ["AAAA"]


@LEGS
async def test_a_resumed_caller_means_nothing_is_ever_delivered(factory, monkeypatch):
    monkeypatch.setattr(control_plane, "PATIENCE_HOLD_MS", 10)
    monkeypatch.setattr(control_plane, "PATIENCE_RELEASE_SLACK_SECONDS", 0.0)
    handler = quiet(factory())

    await handler._cp_ingest_caller_transcript({"transcript": FRAGMENT})
    handler.turn.gate_audio("item-1", "AAAA")
    handler.turn.on_speech_started()
    await handler._patience_task

    handler._deliver_released_audio.assert_not_awaited()
