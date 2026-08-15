import asyncio
import os
from pathlib import Path

import orjson
import pytest
from livekit import api
from tests.e2e.fake_yandex import GREETING

from src.infrastructure.livekit import livekit_api

pytestmark = [pytest.mark.e2e, pytest.mark.liveevents]

TAPE = Path(__file__).parent / "tapes" / "live_events.json"
RECORDING = os.getenv("RECORD_LIVE_TAPE") == "1"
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
    "transcript_update": {"call_id", "message.speaker", "message.kind", "message.message", "timestamp"},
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
):
    async with dashboard_live_ws(seeded_workspace) as frames:

        def seen(kind: str) -> bool:
            return any(f.get("type") == kind for f in frames)

        assert await until(lambda: seen("active_calls"), 15)

        room = await dial_and_await_room(room="e2e-live-events")
        assert room

        assert await until(lambda: seen("transcript_update"), 60)

        await delete_room(room)
        assert await until(lambda: seen("call_ended"), 60)

        captured = [f for f in frames if f.get("type") in CONSUMED_PATHS]

    order = [f["type"] for f in captured]
    assert order.index("active_calls") < order.index("call_started") < order.index("call_ended")

    observed = shapes_by_type(captured)
    missing = {kind: sorted(paths - observed[kind]) for kind, paths in CONSUMED_PATHS.items() if paths - observed[kind]}
    assert not missing

    assert any(GREETING in f["message"]["message"] for f in captured if f["type"] == "transcript_update")

    if RECORDING:
        TAPE.parent.mkdir(parents=True, exist_ok=True)
        TAPE.write_bytes(orjson.dumps({"frames": captured}, option=orjson.OPT_INDENT_2))
        return

    assert TAPE.exists()
    taped = shapes_by_type(orjson.loads(TAPE.read_bytes())["frames"])
    drifted = {
        kind: sorted(observed[kind] ^ taped.get(kind, set()))
        for kind in observed
        if observed[kind] != taped.get(kind, set())
    }
    assert not drifted
