import asyncio
import socket
from itertools import pairwise

import orjson
import pytest
import websockets
from tests.e2e.fake_yandex import (
    ANSWER,
    ANSWER_CHUNKS,
    DEFAULT_CALLER_SCRIPT,
    FOLLOWUP_ANSWER_CHUNKS,
    GREETING,
    WAITING_FOLLOWUP,
    FakeYandexRealtime,
    ScriptedToolCall,
    parse_tool_calls,
)

from src.handlers.call_helpers.messages import revises_transcript


def test_no_two_consecutive_answers_look_like_a_revision_of_each_other():
    answers = ["".join(chunks) for chunks in (ANSWER_CHUNKS, *FOLLOWUP_ANSWER_CHUNKS)]

    revising = [
        (before, after)
        for before, after in pairwise(answers)
        if revises_transcript(before, after) or revises_transcript(after, before)
    ]

    assert revising == []


BOOK_CALL = ScriptedToolCall("mcp_deadbeef_create_booking", {"name": "Иван", "guests": 2})


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _drain_until(ws, wanted: str, cap: int = 40) -> list[dict]:
    seen = []
    for _ in range(cap):
        msg = orjson.loads(await ws.recv())
        seen.append(msg)
        if msg.get("type") == wanted:
            return seen
    raise AssertionError(f"never saw {wanted}; got {[m.get('type') for m in seen]}")


async def test_fake_yandex_greets_and_records_caller_audio():
    port = _free_port()
    fake = FakeYandexRealtime(port=port)
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            assert orjson.loads(await ws.recv())["type"] == "session.created"

            await ws.send(orjson.dumps({"type": "session.update", "session": {}}).decode())
            assert orjson.loads(await ws.recv())["type"] == "session.updated"

            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            events = await _drain_until(ws, "response.done")
            kinds = [e.get("type") for e in events]
            assert "response.output_text.delta" in kinds
            assert "response.output_audio.delta" in kinds
            done = events[-1]
            transcript = done["response"]["output"][0]["content"][0]["transcript"]
            assert transcript == GREETING

            assert fake.saw_input_audio is False
            await ws.send(orjson.dumps({"type": "input_audio_buffer.append", "audio": "AAAA"}).decode())
            await ws.send(orjson.dumps({"type": "session.update", "session": {}}).decode())  # round-trip to flush
            await ws.recv()
            assert fake.saw_input_audio is True
    finally:
        await fake.stop()


async def test_fault_empty_text_emits_error_frame():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, fault="empty_text")
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            assert orjson.loads(await ws.recv())["type"] == "session.created"
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            msg = orjson.loads(await ws.recv())
            assert msg["type"] == "error" and msg["error"]["code"] == "INVALID_ARGUMENT"
    finally:
        await fake.stop()


async def test_fault_ws_drop_closes_mid_response():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, fault="ws_drop")
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await ws.recv()  # one audio delta, then the server drops the socket
            with pytest.raises(websockets.ConnectionClosed):
                await ws.recv()
    finally:
        await fake.stop()


async def test_fault_silent_never_responds():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, fault="silent")
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(ws.recv(), timeout=0.3)  # provider stays dark
    finally:
        await fake.stop()


def test_unknown_fault_rejected():
    with pytest.raises(ValueError, match="unknown FAKE_YANDEX_FAULT"):
        FakeYandexRealtime(fault="bogus")


async def test_a_named_tape_voices_every_utterance_in_order():
    fake = FakeYandexRealtime(script="waiting")
    assert fake.scripts == [DEFAULT_CALLER_SCRIPT, WAITING_FOLLOWUP]


async def test_the_original_single_utterance_marker_still_works():
    assert FakeYandexRealtime(script="1").scripts == [DEFAULT_CALLER_SCRIPT]


async def test_a_raw_string_is_a_one_utterance_tape():
    assert FakeYandexRealtime(script="привет").scripts == ["привет"]


async def test_no_script_means_a_silent_caller():
    assert FakeYandexRealtime(script="").scripts == []


async def test_a_scripted_tool_call_lands_in_response_done_output():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, script="1", tool_calls=[BOOK_CALL])
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())

            greeting = (await _drain_until(ws, "response.done"))[-1]
            assert greeting["response"]["output"][0]["type"] == "message"

            tool_turn = (await _drain_until(ws, "response.done"))[-1]
            item = tool_turn["response"]["output"][0]
            assert item["type"] == "function_call"
            assert item["name"] == BOOK_CALL.name
            assert orjson.loads(item["arguments"]) == BOOK_CALL.arguments
            assert item["call_id"]
    finally:
        await fake.stop()


async def test_the_tool_turn_carries_no_audio_so_the_dispatch_is_what_makes_the_turn_real():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, script="1", tool_calls=[BOOK_CALL])
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await _drain_until(ws, "response.done")  # the spoken greeting

            after_caller = await _drain_until(ws, "response.done")
            kinds = [e.get("type") for e in after_caller]
            assert "response.output_audio.delta" not in kinds
            assert "response.output_text.delta" not in kinds
    finally:
        await fake.stop()


async def test_the_tool_result_leg_is_accepted_and_the_next_turn_is_spoken():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, script="1", tool_calls=[BOOK_CALL])
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await _drain_until(ws, "response.done")
            call_id = (await _drain_until(ws, "response.done"))[-1]["response"]["output"][0]["call_id"]

            result = {"type": "function_call_output", "call_id": call_id, "output": '{"status":"booked"}'}
            await ws.send(orjson.dumps({"type": "conversation.item.create", "item": result}).decode())
            ack = await _drain_until(ws, "conversation.item.created")
            assert ack[-1]["item"]["call_id"] == call_id
            assert fake.tool_results == [result]

            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            spoken = (await _drain_until(ws, "response.done"))[-1]
            assert spoken["response"]["output"][0]["content"][0]["transcript"] == GREETING
    finally:
        await fake.stop()


async def test_a_tape_without_tool_calls_still_answers_the_caller_out_loud():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, script="1")
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await _drain_until(ws, "response.done")

            after_caller = (await _drain_until(ws, "response.done"))[-1]
            assert after_caller["response"]["output"][0]["content"][0]["transcript"] == ANSWER
    finally:
        await fake.stop()


async def test_tool_calls_are_consumed_one_per_caller_turn():
    second = ScriptedToolCall("mcp_deadbeef_cancel_booking", {"reference": "R-1"})
    port = _free_port()
    fake = FakeYandexRealtime(port=port, script="waiting", tool_calls=[BOOK_CALL, second])
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await _drain_until(ws, "response.done")
            first_item = (await _drain_until(ws, "response.done"))[-1]["response"]["output"][0]
            assert first_item["name"] == BOOK_CALL.name

            first_result = {
                "type": "function_call_output",
                "call_id": first_item["call_id"],
                "output": '{"status":"booked"}',
            }
            await ws.send(orjson.dumps({"type": "conversation.item.create", "item": first_result}).decode())
            await _drain_until(ws, "conversation.item.created")

            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await _drain_until(ws, "response.done")  # the spoken turn that follows the tool result
            second_item = (await _drain_until(ws, "response.done"))[-1]["response"]["output"][0]
            assert second_item["name"] == second.name
            assert second_item["call_id"] != first_item["call_id"]
    finally:
        await fake.stop()


def test_no_tool_tape_means_no_tool_calls():
    assert FakeYandexRealtime(tool_calls=[]).tool_calls == []
    assert parse_tool_calls("") == []


def test_a_tool_tape_is_parsed_from_json():
    assert parse_tool_calls('[{"name": "book", "arguments": {"guests": 2}}]') == [
        ScriptedToolCall("book", {"guests": 2})
    ]
    assert parse_tool_calls('[{"name": "ping"}]') == [ScriptedToolCall("ping", {})]


@pytest.mark.parametrize(
    "raw, match",
    [
        ("{", "not JSON"),
        ('{"name": "book"}', "must be a JSON array"),
        ('["book"]', "must be an object"),
        ('[{"arguments": {}}]', "needs a name"),
        ('[{"name": "book", "arguments": "guests=2"}]', "arguments must be an object"),
    ],
)
def test_a_malformed_tool_tape_is_rejected_at_construction(raw, match):
    with pytest.raises(ValueError, match=match):
        parse_tool_calls(raw)
