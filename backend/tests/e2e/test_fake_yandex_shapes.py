import asyncio
from unittest.mock import AsyncMock

import orjson
import pytest
import websockets
from httpx import ASGITransport, AsyncClient

from tests.e2e.fake_yandex import (
    CANCELLED_STATUS_DETAILS,
    FakeYandexRealtime,
    SessionShape,
    build_introspection_app,
)


class _Socket:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.closed = False

    async def send(self, raw: str) -> None:
        self.sent.append(orjson.loads(raw))

    async def close(self) -> None:
        self.closed = True


def _fake(**shape) -> FakeYandexRealtime:
    fake = FakeYandexRealtime(port=0)
    fake.configure(SessionShape.parse(shape))
    return fake


def _done(events: list[dict]) -> list[dict]:
    return [event["response"] for event in events if event["type"] == "response.done"]


def test_shape_parsing_validates_faults_counts_and_fields(monkeypatch):
    monkeypatch.delenv("FAKE_YANDEX_FAULT", raising=False)
    assert SessionShape.parse({}).fault == ""
    assert SessionShape.parse({"fault": "cancelled", "fault_count": "2"}).fault_count == 2
    with pytest.raises(ValueError):
        SessionShape.parse({"fault": "meteor"})
    with pytest.raises(ValueError):
        SessionShape.parse({"fault": "silent", "fault_count": 0})
    with pytest.raises(ValueError):
        SessionShape.parse({"volume": 11})
    assert SessionShape.parse({"cumulative": 1, "stream_ms": "20"}) == SessionShape(cumulative=True, stream_ms=20)
    assert SessionShape.parse({"implicit_commit": 0}).implicit_commit is False
    with pytest.raises(ValueError):
        SessionShape.parse({"wordless": "meteor"})
    with pytest.raises(ValueError):
        SessionShape.parse({"stream_ms": -1})
    assert SessionShape.parse({"native_search": "narrated", "search_ms": "40"}) == SessionShape(
        native_search="narrated",
        search_ms=40,
    )
    with pytest.raises(ValueError):
        SessionShape.parse({"native_search": "meteor"})
    with pytest.raises(ValueError):
        SessionShape.parse({"search_ms": -1})


async def test_a_cancelled_shape_cancels_the_configured_responses_then_answers():
    fake = _fake(fault="cancelled", fault_count=2)
    ws = _Socket()
    for _ in range(3):
        await fake._respond(ws, True)
    done = _done(ws.sent)
    assert [response["status"] for response in done] == ["cancelled", "cancelled", "completed"]
    assert done[0]["status_details"] == CANCELLED_STATUS_DETAILS
    assert done[0]["output"] == []
    assert done[2]["output"][0]["content"][0]["transcript"]
    assert fake.status()["faulted"] == 2


async def test_an_empty_completion_shape_completes_with_no_output_then_answers():
    fake = _fake(fault="empty_completion", fault_count=1)
    ws = _Socket()
    await fake._respond(ws, True)
    await fake._respond(ws, True)
    done = _done(ws.sent)
    assert [response["status"] for response in done] == ["completed", "completed"]
    assert done[0]["output"] == []
    assert done[1]["output"]
    assert [event["type"] for event in ws.sent[:2]] == ["response.created", "response.done"]


@pytest.mark.parametrize("fault", ["cancelled", "empty_completion"])
async def test_caller_turn_shapes_never_touch_the_greeting(fault):
    fake = _fake(fault=fault, fault_count=1)
    ws = _Socket()
    await fake._respond(ws, False)
    await fake._respond(ws, True)
    done = _done(ws.sent)
    assert done[0]["status"] == "completed" and done[0]["output"]
    assert done[1]["output"] == []
    assert fake.status()["faulted"] == 1


async def test_faults_without_a_count_stay_permanent():
    fake = _fake(fault="silent")
    ws = _Socket()
    for _ in range(3):
        await fake._respond(ws, True)
    assert ws.sent == []


async def test_configure_resets_call_progress():
    fake = _fake(script="1")
    ws = _Socket()
    await fake._respond(ws, True)
    assert fake.status()["answered"] == 1
    await fake._transcribe(ws, "Вопрос", True)
    assert fake.status()["transcripts"][-1]["text"] == ws.sent[-1]["transcript"]
    fake.configure(SessionShape.parse({}))
    assert fake.status()["answered"] == 0
    assert fake.status()["faulted"] == 0
    assert fake.scripts == []
    assert fake.status()["transcripts"] == []


@pytest.mark.parametrize("change", ["unchanged", "same_shape", "empty", "consumed", "manual", "tool"])
async def test_delayed_caller_keeps_its_configuration_and_rechecks_admission(monkeypatch, change):
    fake = _fake(script="1")
    ws = _Socket()
    paused = asyncio.Event()
    resume = asyncio.Event()

    async def settle(_seconds):
        paused.set()
        await resume.wait()

    monkeypatch.setattr(asyncio, "sleep", settle)
    monkeypatch.setattr(fake, "_respond", AsyncMock())
    task = asyncio.create_task(fake._maybe_voice_caller(ws))
    await paused.wait()
    match change:
        case "unchanged":
            pass
        case "same_shape":
            fake.configure(fake.shape)
        case "empty":
            fake.configure(SessionShape())
        case "consumed":
            fake._script_idx = len(fake.scripts)
        case "manual":
            fake.manual_turns = True
        case "tool":
            fake._awaiting_tool_result = True
        case _:
            pytest.fail(change)
    expected_index = fake._script_idx + int(change == "unchanged")
    resume.set()
    await task

    assert fake._script_idx == expected_index
    if change == "unchanged":
        assert ws.sent[-1]["transcript"] == fake.scripts[0]
        fake._respond.assert_awaited_once_with(ws, True)
    else:
        assert ws.sent == []
        fake._respond.assert_not_awaited()


async def test_the_control_endpoint_applies_reports_and_rejects_shapes():
    fake = FakeYandexRealtime(port=0)
    transport = ASGITransport(app=build_introspection_app(fake))
    async with AsyncClient(transport=transport, base_url="http://fake") as client:
        applied = await client.post("/shape", json={"fault": "cancelled", "fault_count": 2, "script": "1"})
        assert applied.status_code == 200
        assert applied.json()["shape"]["fault"] == "cancelled"
        assert fake.fault_count == 2 and fake.scripts
        rejected = await client.post("/shape", json={"fault": "meteor"})
        assert rejected.status_code == 400
        assert fake.fault == "cancelled"
        current = await client.get("/shape")
        assert current.json()["shape"]["fault_count"] == 2
        reset = await client.post("/shape", json={})
        assert reset.json()["shape"]["fault"] == ""


class _ClosingSocket(_Socket):
    async def send(self, raw: str) -> None:
        if len(self.sent) == 3:
            raise websockets.ConnectionClosedError(None, None)
        await super().send(raw)


async def test_a_streaming_reply_whose_socket_closes_ends_quietly():
    fake = _fake(stream_ms=1, audio_ms=200)
    fake.manual_turns = True
    fake._script_idx = 1
    ws = _ClosingSocket()

    await fake._requested_reply(ws)

    assert [event["type"] for event in ws.sent] == ["response.created", *["response.output_text.delta"] * 2]
    assert fake._voice_task is None


@pytest.mark.parametrize(
    ("content", "sent", "closed"),
    [
        ({"type": "input_text", "text": "Здравствуйте!"}, ["conversation.item.created"], False),
        ({"type": "output_text", "text": "Здравствуйте!"}, ["error"], False),
        ({"type": "output_audio", "transcript": "Здравствуйте!"}, ["error"], False),
        ({"type": "text", "text": "Здравствуйте!"}, [], True),
    ],
    ids=["input_text", "output_text", "output_audio", "text"],
)
async def test_an_assistant_item_is_accepted_only_as_input_text_as_yandex_does(content, sent, closed):
    fake = _fake()
    ws = _Socket()

    await fake._accept_conversation_item(ws, {"type": "message", "role": "assistant", "content": [content]})

    assert [event["type"] for event in ws.sent] == sent
    assert ws.closed is closed
