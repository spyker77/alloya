from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import orjson
from tests.handlers._factories import DrivenClock, make_call_handler

from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.dtmf import (
    DTMF_CONFIRM_STEER,
    DTMF_INPUT_PREFIX,
    DTMF_INTERDIGIT_FLUSH_SECONDS,
    DTMF_MAX_BUFFERED_DIGITS,
    CallDTMFHandler,
)
from src.handlers.call_helpers.turn_engine import TurnEngine


def _rig():
    handler = make_call_handler()
    clock = DrivenClock()
    handler.clock = clock
    handler.turn = TurnEngine(clock.now)
    handler.state.messages = []
    handler.update_call_messages = AsyncMock()
    handler._cp_discard_queued_playback = AsyncMock()
    handler._cp_mark_activity = MagicMock()
    handler._cp_on_caller_turn = MagicMock()
    handler._launch_control_decision = MagicMock()
    ws = SimpleNamespace(state=SimpleNamespace(name="OPEN"), send=AsyncMock())
    return CallDTMFHandler(handler), handler, ws, clock


def _sent(ws) -> list[dict]:
    return [orjson.loads(c.args[0]) for c in ws.send.await_args_list]


async def test_hash_flushes_the_entry_as_a_full_caller_turn():
    dtmf, handler, ws, _clock = _rig()

    for digit in "8953#":
        await dtmf.handle_digit(digit, ws)

    handler._cp_on_caller_turn.assert_called_once()
    handler._launch_control_decision.assert_called_once()
    committed = handler.update_call_messages.await_args.args[0]
    assert committed.speaker == SpeakerEnum.CALLER
    assert "8953" in committed.content

    sent = _sent(ws)
    assert sent[0]["type"] == "conversation.item.create"
    text = sent[0]["item"]["content"][0]["text"]
    assert text.startswith(f"{DTMF_INPUT_PREFIX} 8953")
    assert DTMF_CONFIRM_STEER in text
    assert sent[1]["type"] == "response.create"


async def test_a_pause_after_the_last_key_flushes_without_hash():
    dtmf, handler, ws, clock = _rig()

    for digit in "402":
        await dtmf.handle_digit(digit, ws)
    clock.advance(DTMF_INTERDIGIT_FLUSH_SECONDS - 1.0)
    await dtmf.tick(ws)

    handler._cp_on_caller_turn.assert_not_called()  # still typing — a slow caller must not be cut mid-entry

    clock.advance(2.0)
    await dtmf.tick(ws)

    handler._cp_on_caller_turn.assert_called_once()
    assert "402" in handler.update_call_messages.await_args.args[0].content


async def test_an_empty_buffer_never_flushes():
    dtmf, handler, ws, clock = _rig()

    clock.advance(DTMF_INTERDIGIT_FLUSH_SECONDS + 5.0)
    await dtmf.tick(ws)
    await dtmf.handle_digit("#", ws)

    handler._cp_on_caller_turn.assert_not_called()
    assert ws.send.await_args_list == []


async def test_the_first_key_silences_the_assistant_and_every_key_counts_as_activity():
    dtmf, handler, ws, _clock = _rig()
    handler.turn.response_in_flight = True

    for digit in "12":
        await dtmf.handle_digit(digit, ws)

    handler._cp_discard_queued_playback.assert_awaited_once()  # typing = acting; the assistant must shut up once
    assert handler.turn.condemn_response is True  # the STREAMING tail must not keep talking over the keypad
    assert handler._cp_mark_activity.call_count == 2  # a slow entry must never trip the silence hangup


async def test_typing_when_nothing_is_streaming_condemns_nothing():
    dtmf, handler, ws, _clock = _rig()

    await dtmf.handle_digit("5", ws)

    assert handler.turn.condemn_response is False


async def test_a_runaway_entry_flushes_at_the_buffer_cap():
    dtmf, handler, ws, _clock = _rig()

    for _ in range(DTMF_MAX_BUFFERED_DIGITS):
        await dtmf.handle_digit("7", ws)

    handler._cp_on_caller_turn.assert_called_once()
    assert "7" * DTMF_MAX_BUFFERED_DIGITS in handler.update_call_messages.await_args.args[0].content


async def test_a_closed_provider_still_records_the_turn_for_the_transcript():
    dtmf, handler, ws, _clock = _rig()
    ws.state.name = "CLOSED"

    for digit in "51#":
        await dtmf.handle_digit(digit, ws)

    handler.update_call_messages.assert_awaited_once()
    handler._cp_on_caller_turn.assert_called_once()
    assert ws.send.await_args_list == []
