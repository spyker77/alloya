import asyncio
import base64
from pathlib import Path

import orjson
import pytest
import websockets

from tests._servers import free_port
from tests.e2e.fake_yandex import FakeYandexRealtime, ScriptedToolCall

FIXTURES = Path(__file__).parent / "fixtures"

FAKE_SCENARIOS = {
    "greeting_only": ("", [], False),
    "single_turn": ("Хочу записаться на стрижку", [], False),
    "multi_turn": ("waiting", [], False),
    "tool_call": (
        "Хочу записаться",
        [
            ScriptedToolCall("mcp_deadbeef_create_booking", {"guests": 2}, True),
            ScriptedToolCall("mcp_deadbeef_check_availability", {"date": "2026-09-01"}, False),
        ],
        False,
    ),
    "bargein": ("Хочу записаться", [], True),
}

CONTENT_DELTA_TYPES = ("response.output_text.delta", "response.output_audio.delta", "response.audio.delta")


async def record_fake_stream(script: str, tool_calls: list[ScriptedToolCall], barge: bool) -> list[dict]:
    fake = FakeYandexRealtime(port=free_port(), script=script, tool_calls=list(tool_calls))
    fake.barge = barge
    await fake.start()
    events: list[dict] = []
    try:
        async with websockets.connect(f"ws://{fake.host}:{fake.port}/v1/realtime?model=x") as ws:
            events.append(orjson.loads(await asyncio.wait_for(ws.recv(), 2.0)))
            await ws.send(orjson.dumps({"type": "session.update", "session": {}}).decode())
            await ws.send(orjson.dumps({"type": "response.create"}).decode())
            while True:
                try:
                    event = orjson.loads(await asyncio.wait_for(ws.recv(), 1.0))
                except TimeoutError:
                    break
                events.append(event)
                if event.get("type") != "response.done":
                    continue
                calls = [i for i in event["response"].get("output", []) if i.get("type") == "function_call"]
                for call in calls:
                    await ws.send(
                        orjson.dumps(
                            {
                                "type": "conversation.item.create",
                                "item": {
                                    "type": "function_call_output",
                                    "call_id": call["call_id"],
                                    "output": '{"status": "ok"}',
                                },
                            }
                        ).decode()
                    )
                if calls:
                    await ws.send(orjson.dumps({"type": "response.create"}).decode())
    finally:
        await fake.stop()
    return events


RECORDED: dict[str, list[dict]] = {}

SOURCES = [pytest.param(("fake", name), id=f"fake-{name}") for name in FAKE_SCENARIOS] + [
    pytest.param(("capture", p), id=f"capture-{p.stem}") for p in sorted(FIXTURES.glob("yandex_capture_*.json"))
]


async def load_stream(kind: str, key) -> list[dict]:
    if kind == "capture":
        return orjson.loads(key.read_bytes())["events"]
    if key not in RECORDED:
        script, tool_calls, barge = FAKE_SCENARIOS[key]
        RECORDED[key] = await record_fake_stream(script, tool_calls, barge)
    return RECORDED[key]


def _content_deltas(stream: list[dict]) -> list[dict]:
    return [e for e in stream if e.get("type") in CONTENT_DELTA_TYPES]


@pytest.mark.parametrize("source", SOURCES)
async def test_stream_opens_with_a_single_session_created(source):
    stream = await load_stream(*source)
    assert stream[0]["type"] == "session.created"
    assert sum(1 for e in stream if e.get("type") == "session.created") == 1
    for event in stream:
        if event.get("type") in ("session.created", "session.updated"):
            assert isinstance(event.get("session"), dict)


@pytest.mark.parametrize("source", SOURCES)
async def test_every_content_delta_names_its_item_and_response(source):
    stream = await load_stream(*source)
    for delta in _content_deltas(stream):
        assert delta.get("item_id")
        assert delta.get("response_id")
        assert "delta" in delta


@pytest.mark.parametrize("source", SOURCES)
async def test_audio_deltas_decode_to_nonempty_even_pcm16(source):
    stream = await load_stream(*source)
    audio = [e for e in stream if e.get("type") in ("response.output_audio.delta", "response.audio.delta")]
    for delta in audio:
        pcm = base64.b64decode(delta["delta"])
        assert pcm and len(pcm) % 2 == 0


@pytest.mark.parametrize("source", SOURCES)
async def test_deltas_only_arrive_inside_an_open_response(source):
    stream = await load_stream(*source)
    open_ids = set()
    for event in stream:
        if event.get("type") == "response.created":
            open_ids.add(event["response"]["id"])
        elif event.get("type") in CONTENT_DELTA_TYPES:
            assert event["response_id"] in open_ids


@pytest.mark.parametrize("source", SOURCES)
async def test_uninterrupted_responses_close_with_done(source):
    stream = await load_stream(*source)
    first_delta_at: dict[str, int] = {}
    done_ids = set()
    barge_positions = []
    for position, event in enumerate(stream):
        if event.get("type") in CONTENT_DELTA_TYPES:
            first_delta_at.setdefault(event["response_id"], position)
        elif event.get("type") == "response.done":
            done_ids.add(event["response"].get("id"))
        elif event.get("type") == "input_audio_buffer.speech_started":
            barge_positions.append(position)
    for response_id, position in first_delta_at.items():
        closed = response_id in done_ids
        barged = any(b > position for b in barge_positions)
        assert closed or barged


@pytest.mark.parametrize("source", SOURCES)
async def test_done_reports_completed_wellformed_output(source):
    stream = await load_stream(*source)
    for event in stream:
        if event.get("type") != "response.done":
            continue
        response = event["response"]
        assert response.get("status") == "completed"
        assert isinstance(response.get("output"), list)
        for item in response["output"]:
            assert item.get("type") in ("message", "function_call")
            if item["type"] == "function_call":
                assert item.get("name")
                assert item.get("call_id")
                assert isinstance(orjson.loads(item["arguments"]), dict)
            else:
                for content in item.get("content", []):
                    if content.get("type") == "output_audio":
                        assert isinstance(content.get("transcript"), str)
                    if content.get("type") == "output_text":
                        assert isinstance(content.get("text"), str)


def function_call_ids(stream: list[dict]) -> list[str]:
    return [
        item["call_id"]
        for event in stream
        if event.get("type") == "response.done"
        for item in event["response"].get("output", [])
        if item.get("type") == "function_call"
    ]


@pytest.mark.parametrize("source", SOURCES)
async def test_call_ids_unique_across_the_session(source):
    stream = await load_stream(*source)
    call_ids = function_call_ids(stream)
    assert len(call_ids) == len(set(call_ids))


@pytest.mark.parametrize("source", SOURCES)
async def test_caller_turns_are_ordered(source):
    stream = await load_stream(*source)
    depth = 0
    for event in stream:
        if event.get("type") == "input_audio_buffer.speech_started":
            depth += 1
        elif event.get("type") == "input_audio_buffer.speech_stopped":
            assert depth > 0
            depth -= 1
            end_ms = event.get("audio_end_ms")
            if end_ms is not None:
                assert end_ms >= 0
        elif event.get("type") == "conversation.item.input_audio_transcription.completed":
            assert isinstance(event.get("transcript"), str) and event["transcript"]


@pytest.mark.parametrize("source", SOURCES)
async def test_every_caller_turn_is_acked(source):
    stream = await load_stream(*source)
    turns = sum(1 for e in stream if e.get("type") == "input_audio_buffer.speech_stopped")
    acks = sum(1 for e in stream if e.get("type") == "response.created")
    if turns:
        assert acks >= turns


async def test_every_contract_property_is_falsifiable_across_all_sources():
    ids = transcripts = turns = 0
    for param in SOURCES:
        events = await load_stream(*param.values[0])
        ids += len(function_call_ids(events))
        transcripts += sum(
            1 for e in events if e.get("type") == "conversation.item.input_audio_transcription.completed"
        )
        turns += sum(1 for e in events if e.get("type") == "input_audio_buffer.speech_stopped")

    thin = {
        p: n
        for p, n in {"function_call ids": ids, "caller transcripts": transcripts, "caller turns": turns}.items()
        if n < (2 if p == "function_call ids" else 1)
    }
    assert not thin
