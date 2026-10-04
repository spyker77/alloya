import asyncio
import hashlib
import logging
import os
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import httpx2
import orjson
import pytest
from livekit import api

from src.infrastructure.livekit import livekit_api
from tests.e2e.conftest import APP_BASE_URL, login
from tests.e2e.fake_yandex import GREETING
from tests.e2e.seed import WEB_CALLER_PASSWORD, seed_dashboard_user

logger = logging.getLogger(__name__)

pytestmark = [pytest.mark.e2e, pytest.mark.liveevents]

TAPE = Path(__file__).parent / "tapes" / "live_events.json"
BACKEND = Path(__file__).resolve().parents[2]
RECORDING = os.getenv("RECORD_LIVE_TAPE") == "1"
WHISPER_TEXT = "Уточните, когда клиенту удобно перезвонить"
CAPTURE_SOURCES = (
    "src/main.py",
    "src/middleware.py",
    "src/api/calls.py",
    "src/services/live.py",
    "src/handlers/call.py",
    "src/handlers/call_helpers/control_plane.py",
    "src/handlers/call_helpers/cascade.py",
    "src/handlers/call_helpers/realtime_provider.py",
    "src/handlers/call_helpers/messages.py",
    "src/schemas/live_events.py",
    "src/schemas/call.py",
    "src/models/message.py",
    "tests/e2e/conftest.py",
    "tests/e2e/seed.py",
    "tests/e2e/fake_yandex.py",
    "tests/e2e/fake_speechkit.py",
    "tests/e2e/test_live_events.py",
)
CONSUMED_PATHS = {
    "active_calls": {"calls", "timestamp"},
    "call_started": {
        "call_id",
        "data.called_number",
        "data.direction",
        "data.status",
        "data.started_at",
        "timestamp",
    },
    "transcript_update": {
        "call_id",
        "message.speaker",
        "message.kind",
        "message.interrupted",
        "message.message",
        "message.sequence",
        "message.created_at",
        "message.updated_at",
        "message.action_outcome",
        "message.audio_offset_ms",
        "message.replaces_open_turn",
        "timestamp",
    },
    "whisper_availability": {"call_id", "available", "timestamp"},
    "call_ended": {"call_id", "data.status", "data.duration", "timestamp"},
}


def key_paths(value, prefix: str = "") -> set[str]:
    paths: set[str] = set()
    if isinstance(value, dict):
        for key, nested in value.items():
            path = f"{prefix}{key}"
            paths.add(path)
            paths |= key_paths(nested, f"{path}.")
    return paths


def shapes_by_type(frames: list[dict]) -> dict[str, set[str]]:
    shapes: dict[str, set[str]] = {}
    for frame in frames:
        shapes.setdefault(frame["type"], set()).update(key_paths(frame))
    return shapes


def capture_source_hashes() -> dict[str, str]:
    return {name: hashlib.sha256((BACKEND / name).read_bytes()).hexdigest() for name in CAPTURE_SOURCES}


def assert_persisted_whisper(messages: list[dict], live_message: dict) -> None:
    whispers = [message for message in messages if message["kind"] == "whisper"]
    assert len(whispers) == 1, whispers
    assert whispers[0] == {
        "speaker": "system",
        "kind": "whisper",
        "content": WHISPER_TEXT,
        "sequence": live_message["sequence"],
        "created_at": live_message["created_at"],
        "updated_at": live_message["updated_at"],
        "audio_offset_ms": live_message["audio_offset_ms"],
        "action_outcome": None,
        "interrupted": False,
    }


async def delete_room(room: str) -> None:
    lk = livekit_api()
    try:
        await lk.room.delete_room(api.DeleteRoomRequest(room=room))
    finally:
        await lk.aclose()


async def until(predicate, timeout: float) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(1)
    return predicate()


async def test_a_real_call_emits_the_live_frames_the_dashboard_store_consumes(
    seeded_workspace,
    dashboard_live_ws,
    dial_and_await_room,
    provider_shape,
):
    await provider_shape(script="1")
    source_hashes = capture_source_hashes()
    token = await login(await seed_dashboard_user(seeded_workspace), WEB_CALLER_PASSWORD)
    request_id = str(uuid4())
    request = {"request_id": request_id, "text": WHISPER_TEXT}
    async with (
        dashboard_live_ws(seeded_workspace) as frames,
        httpx2.AsyncClient(base_url=APP_BASE_URL, headers={"Authorization": f"Bearer {token}"}, timeout=15) as client,
    ):

        def seen(kind: str) -> bool:
            return any(f.get("type") == kind for f in frames)

        assert await until(lambda: seen("active_calls"), 15)

        room = await dial_and_await_room(room="e2e-live-events")
        assert room

        try:
            assert await until(
                lambda: any(
                    frame.get("type") == "transcript_update" and GREETING in frame["message"]["message"]
                    for frame in frames
                ),
                60,
            )
            started = [frame for frame in frames if frame.get("type") == "call_started"]
            assert len(started) == 1, started
            call_id = started[0]["call_id"]
            whisper_url = f"/api/calls/{call_id}/whisper"

            availability = await client.get(whisper_url)
            assert availability.status_code == 200, availability.text
            assert availability.json() == {"available": True}

            receipt = await client.post(whisper_url, json=request)
            assert receipt.status_code == 200, receipt.text
            assert receipt.json() == {"request_id": request_id, "status": "delivered"}
            replay = await client.post(whisper_url, json=request)
            assert replay.status_code == 200, replay.text
            assert replay.json() == receipt.json()

            def whispers() -> list[dict]:
                return [
                    frame["message"]
                    for frame in frames
                    if frame.get("type") == "transcript_update"
                    and frame["call_id"] == call_id
                    and frame["message"]["kind"] == "whisper"
                ]

            assert await until(lambda: bool(whispers()), 15)
            assert len(whispers()) == 1, whispers()
            live_whisper = whispers()[0]
            assert live_whisper["speaker"] == "system"
            assert live_whisper["message"] == WHISPER_TEXT
            assert live_whisper["replaces_open_turn"] is False
            detail = await client.get(f"/api/calls/{call_id}")
            assert detail.status_code == 200, detail.text
            assert_persisted_whisper(detail.json()["messages"], live_whisper)
        finally:
            await delete_room(room)

        assert await until(lambda: seen("call_ended"), 60)
        availability = await client.get(whisper_url)
        assert availability.status_code == 200, availability.text
        assert availability.json() == {"available": False}
        refused = await client.post(whisper_url, json={**request, "request_id": str(uuid4())})
        assert refused.status_code == 400, refused.text
        assert refused.json() == {
            "error": {
                "code": "bad_request",
                "message": "Подсказка доступна только для активных звонков",
            }
        }
        detail = await client.get(f"/api/calls/{call_id}")
        assert detail.status_code == 200, detail.text
        assert_persisted_whisper(detail.json()["messages"], live_whisper)
        assert len(whispers()) == 1, whispers()

        captured = [f for f in frames if f.get("type") in CONSUMED_PATHS]

    order = [f["type"] for f in captured]
    assert (
        order.index("active_calls")
        < order.index("call_started")
        < order.index("transcript_update")
        < order.index("call_ended")
    )
    assert all(frame["call_id"] == call_id for frame in captured if "call_id" in frame)
    available = [frame["available"] for frame in captured if frame["type"] == "whisper_availability"]
    assert available and all(type(value) is bool for value in available), available
    assert True in available and available[-1] is False, available

    observed = shapes_by_type(captured)
    missing = {
        kind: sorted(paths - observed.get(kind, set()))
        for kind, paths in CONSUMED_PATHS.items()
        if paths - observed.get(kind, set())
    }
    assert not missing
    for frame in captured:
        assert CONSUMED_PATHS[frame["type"]] <= key_paths(frame), frame
        assert datetime.fromisoformat(frame["timestamp"]).utcoffset() is not None

    assert any(GREETING in f["message"]["message"] for f in captured if f["type"] == "transcript_update")
    assert all(
        type(f["message"]["sequence"]) is int and f["message"]["sequence"] >= 0
        for f in captured
        if f["type"] == "transcript_update"
    )
    assert all(
        datetime.fromisoformat(f["message"][field]).utcoffset() is not None
        for f in captured
        if f["type"] == "transcript_update"
        for field in ("created_at", "updated_at")
    )

    assert capture_source_hashes() == source_hashes
    evidence = orjson.dumps(
        {
            "frames": captured,
            "capture": {
                "source_sha256": source_hashes,
                "request": request,
                "receipt": receipt.json(),
                "replay": replay.json(),
                "persisted_whisper": [m for m in detail.json()["messages"] if m["kind"] == "whisper"],
                "after_hangup": {"availability": availability.json(), "refusal": refused.json()},
            },
        },
        option=orjson.OPT_INDENT_2,
    )
    capture_path = BACKEND / "output" / f"live-events-{request_id}.json"
    capture_path.parent.mkdir(parents=True, exist_ok=True)
    capture_path.write_bytes(evidence)
    logger.info("Live-event capture: %s; sha256=%s", capture_path, hashlib.sha256(evidence).hexdigest())

    if RECORDING:
        TAPE.parent.mkdir(parents=True, exist_ok=True)
        TAPE.write_bytes(evidence)
        return

    assert TAPE.exists()
    taped = shapes_by_type(orjson.loads(TAPE.read_bytes())["frames"])
    drifted = {
        kind: sorted(observed.get(kind, set()) ^ taped.get(kind, set()))
        for kind in observed.keys() | taped.keys()
        if observed.get(kind, set()) != taped.get(kind, set())
    }
    assert not drifted
