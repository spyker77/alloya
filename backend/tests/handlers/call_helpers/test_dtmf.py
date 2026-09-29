import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import orjson

from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.dtmf import (
    DTMF_CONFIRM_STEER,
    DTMF_INPUT_PREFIX,
    DTMF_INTERDIGIT_FLUSH_SECONDS,
    DTMF_MAX_BUFFERED_DIGITS,
    CallDTMFHandler,
)
from src.handlers.call_helpers.turn_engine import TurnEngine
from tests.handlers._factories import DrivenClock, make_call_handler


def _rig():
    handler = make_call_handler()
    clock = DrivenClock()
    handler.clock = clock
    handler.turn = TurnEngine(clock.now)
    handler.state.messages = []
    handler.update_call_messages = AsyncMock()
    handler._cp_supersede_playback = AsyncMock()
    handler._cp_on_caller_speech = MagicMock()
    handler._cp_mark_activity = MagicMock()
    handler._cp_on_accepted_caller_turn = MagicMock()
    handler._launch_control_decision = MagicMock()
    ws = SimpleNamespace(state=SimpleNamespace(name="OPEN"), send=AsyncMock())
    return CallDTMFHandler(handler), handler, ws, clock


def _sent(ws) -> list[dict]:
    return [orjson.loads(c.args[0]) for c in ws.send.await_args_list]


async def test_hash_flushes_the_entry_as_a_full_caller_turn():
    dtmf, handler, ws, _clock = _rig()

    for digit in "8953#":
        await dtmf.handle_digit(digit, ws)

    handler._cp_on_accepted_caller_turn.assert_called_once()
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


async def test_a_keypad_entry_withdraws_the_open_directives_before_it_reaches_the_model():
    dtmf, handler, ws, _clock = _rig()
    await handler._cp_send_directive(ws, "Не вызывай инструменты в этом ответе.")
    [directive] = _sent(ws)

    for digit in "8953#":
        await dtmf.handle_digit(digit, ws)

    entry = _sent(ws)[1:]
    assert entry[0] == {"type": "conversation.item.delete", "item_id": directive["item"]["id"]}
    assert [frame["type"] for frame in entry[1:]] == ["conversation.item.create", "response.create"]


async def test_a_pause_after_the_last_key_flushes_without_hash():
    dtmf, handler, ws, clock = _rig()

    for digit in "402":
        await dtmf.handle_digit(digit, ws)
    clock.advance(DTMF_INTERDIGIT_FLUSH_SECONDS - 1.0)
    await dtmf.tick(ws)

    handler._cp_on_accepted_caller_turn.assert_not_called()

    clock.advance(2.0)
    await dtmf.tick(ws)

    handler._cp_on_accepted_caller_turn.assert_called_once()
    assert "402" in handler.update_call_messages.await_args.args[0].content


async def test_an_empty_buffer_never_flushes():
    dtmf, handler, ws, clock = _rig()

    clock.advance(DTMF_INTERDIGIT_FLUSH_SECONDS + 5.0)
    await dtmf.tick(ws)
    await dtmf.handle_digit("#", ws)

    handler._cp_on_accepted_caller_turn.assert_not_called()
    assert ws.send.await_args_list == []


async def test_the_second_key_silences_the_assistant_and_every_key_counts_as_activity():
    dtmf, handler, ws, _clock = _rig()
    handler.turn.response_in_flight = True

    await dtmf.handle_digit("1", ws)
    handler._cp_supersede_playback.assert_not_awaited()
    assert handler.turn.condemn_response is False

    await dtmf.handle_digit("2", ws)

    handler._cp_supersede_playback.assert_awaited_once()
    handler._cp_on_caller_speech.assert_called_once()
    assert handler.turn.condemn_response is True
    assert handler._cp_mark_activity.call_count == 2


async def test_one_accidental_keypress_never_cuts_the_answer_and_is_never_read_back():
    dtmf, handler, ws, clock = _rig()
    handler.turn.response_in_flight = True

    await dtmf.handle_digit("5", ws)
    clock.advance(DTMF_INTERDIGIT_FLUSH_SECONDS + 1.0)
    await dtmf.tick(ws)

    handler._cp_supersede_playback.assert_not_awaited()
    assert handler.turn.condemn_response is False
    handler._cp_on_accepted_caller_turn.assert_not_called()
    assert ws.send.await_args_list == []
    assert dtmf.buffer == []


async def test_a_stray_hash_with_nothing_typed_is_a_complete_no_op():
    dtmf, handler, ws, _clock = _rig()
    handler.turn.response_in_flight = True

    await dtmf.handle_digit("#", ws)

    handler._cp_supersede_playback.assert_not_awaited()
    assert handler.turn.condemn_response is False
    handler._cp_mark_activity.assert_not_called()
    assert ws.send.await_args_list == []


async def test_a_single_digit_the_caller_terminates_is_a_real_entry():
    dtmf, handler, ws, _clock = _rig()

    for digit in "1#":
        await dtmf.handle_digit(digit, ws)

    handler._cp_supersede_playback.assert_awaited_once()
    handler._cp_on_accepted_caller_turn.assert_called_once()
    assert "1" in handler.update_call_messages.await_args.args[0].content


async def test_keys_pressed_while_the_caller_talks_to_a_human_are_ignored():
    dtmf, handler, ws, _clock = _rig()
    handler.state.monitoring = True

    for digit in "123#":
        await dtmf.handle_digit(digit, ws)

    handler._cp_on_accepted_caller_turn.assert_not_called()
    handler._cp_supersede_playback.assert_not_awaited()
    assert ws.send.await_args_list == []


async def test_a_runaway_entry_flushes_at_the_buffer_cap():
    dtmf, handler, ws, _clock = _rig()

    for _ in range(DTMF_MAX_BUFFERED_DIGITS):
        await dtmf.handle_digit("7", ws)

    handler._cp_on_accepted_caller_turn.assert_called_once()
    assert "7" * DTMF_MAX_BUFFERED_DIGITS in handler.update_call_messages.await_args.args[0].content


async def test_a_closed_provider_still_records_the_turn_for_the_transcript():
    dtmf, handler, ws, _clock = _rig()
    ws.state.name = "CLOSED"

    for digit in "51#":
        await dtmf.handle_digit(digit, ws)

    handler.update_call_messages.assert_awaited_once()
    handler._cp_on_accepted_caller_turn.assert_called_once()
    assert ws.send.await_args_list == []


async def test_a_completed_lookup_cannot_ground_a_later_keypad_entry(monkeypatch):
    dtmf, handler, ws, _clock = _rig()
    del handler._cp_on_caller_speech
    del handler._cp_on_accepted_caller_turn
    handler.provider_ws = ws
    handler.update_call_messages.side_effect = handler.state.messages.append
    handler._cp_tool_prefetch = asyncio.create_task(AsyncMock(return_value=("lookup", "Старая заявка: 4500 рублей"))())
    await handler._cp_tool_prefetch

    for digit in "51#":
        await dtmf.handle_digit(digit, ws)

    assert handler._cp_prefetched_tool_result() is None
    replacement = AsyncMock()
    replacement.state.name = "OPEN"
    monkeypatch.setattr(control_plane_module, "connect_realtime_ws", AsyncMock(return_value=replacement))
    handler._cp_send_session_config = AsyncMock()
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    await handler._cp_reconnect_session()

    assert handler.provider_ws is replacement
    sent = _sent(replacement)
    assert [event for event in sent if event["type"] == "response.create"] == [{"type": "response.create"}]
    restored = "\n".join(
        event["item"]["content"][0]["text"] for event in sent if event["type"] == "conversation.item.create"
    )
    assert "51" in restored and "4500" not in restored
