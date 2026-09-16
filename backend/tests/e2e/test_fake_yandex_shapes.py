import orjson
import pytest
from httpx import ASGITransport, AsyncClient
from tests.e2e.fake_yandex import (
    CANCELLED_STATUS_DETAILS,
    FakeYandexRealtime,
    FaultEnum,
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


def test_environment_defaults_still_shape_the_fake(monkeypatch):
    monkeypatch.setenv("FAKE_YANDEX_FAULT", "silent")
    monkeypatch.setenv("FAKE_YANDEX_AUDIO_MS", "30000")
    fake = FakeYandexRealtime(port=0)
    assert fake.fault == FaultEnum.SILENT
    assert fake.audio_ms == 30000
    assert fake.fault_count is None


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
    fake.configure(SessionShape.parse({}))
    assert fake.status()["answered"] == 0
    assert fake.status()["faulted"] == 0
    assert fake.scripts == []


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
