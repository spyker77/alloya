import asyncio
import base64
import contextlib
import logging
import time
from dataclasses import dataclass

import orjson
import pytest
from tests.e2e.caller import CALLER_SPEECH_MS, caller_speech_pcm
from tests.e2e.fake_yandex import ANSWER

from src.handlers.call_helpers.lines import PROVIDER_STALLED_LINE, RECONNECT_BRIDGE_LINE

pytestmark = [pytest.mark.e2e]
logger = logging.getLogger(__name__)

RATE = 24000
FRAME_MS = 20
FRAME_BYTES = RATE * FRAME_MS // 1000 * 2
SILENCE_FRAME = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
CALLER_SCRIPT = "сколько стоит стрижка"
GREETING_SECONDS = 10.0
GREETING_TAIL_SECONDS = 1.5
END_SECONDS = 5.0


@dataclass(frozen=True)
class ShapeCase:
    fault: str
    fault_count: int | None
    asks: bool
    listen_seconds: float
    terminal_lines: tuple[str, ...]
    expect_heard: tuple[str, ...]
    forbid_heard: tuple[str, ...]
    expect_compensations: dict[str, int]
    forbid_compensations: tuple[str, ...]


CASES = [
    pytest.param(
        ShapeCase(
            fault="silent",
            fault_count=None,
            asks=False,
            listen_seconds=30.0,
            terminal_lines=(RECONNECT_BRIDGE_LINE, PROVIDER_STALLED_LINE),
            expect_heard=(RECONNECT_BRIDGE_LINE, PROVIDER_STALLED_LINE),
            forbid_heard=(),
            expect_compensations={},
            forbid_compensations=(),
        ),
        id="silent",
        marks=pytest.mark.webstall,
    ),
    pytest.param(
        ShapeCase(
            fault="cancelled",
            fault_count=2,
            asks=True,
            listen_seconds=25.0,
            terminal_lines=(ANSWER, PROVIDER_STALLED_LINE),
            expect_heard=(ANSWER,),
            forbid_heard=(PROVIDER_STALLED_LINE,),
            expect_compensations={"provider_cancelled_response": 2},
            forbid_compensations=("response_owed_reconnect",),
        ),
        id="cancelled-twice",
        marks=pytest.mark.shapes,
    ),
    pytest.param(
        ShapeCase(
            fault="empty_completion",
            fault_count=2,
            asks=True,
            listen_seconds=25.0,
            terminal_lines=(ANSWER, PROVIDER_STALLED_LINE),
            expect_heard=(ANSWER,),
            forbid_heard=(),
            expect_compensations={"dead_turn_escalated": 1, "response_owed_reconnect": 1},
            forbid_compensations=(),
        ),
        id="empty-twice",
        marks=pytest.mark.shapes,
    ),
]


def caller_speech_frames() -> list[str]:
    pcm = caller_speech_pcm(CALLER_SPEECH_MS, RATE)
    return [base64.b64encode(pcm[start : start + FRAME_BYTES]).decode() for start in range(0, len(pcm), FRAME_BYTES)]


async def _send_silence(ws, seconds: float, until) -> None:
    deadline = time.monotonic() + seconds
    while not until() and time.monotonic() < deadline:
        await ws.send(orjson.dumps({"type": "audio", "audio": SILENCE_FRAME}).decode())
        await asyncio.sleep(FRAME_MS / 1000)


async def _drive(ws, case: ShapeCase) -> tuple[list[str], dict]:
    heard: list[str] = []
    ended: dict = {}
    terminal = asyncio.Event()

    async def pump() -> None:
        async for raw in ws:
            message = orjson.loads(raw)
            if message.get("type") == "transcript" and message.get("speaker") == "assistant":
                text = message.get("text", "")
                heard.append(text)
                if any(line in text for line in case.terminal_lines):
                    terminal.set()
            elif message.get("type") == "call_ended":
                ended.update(message)
                terminal.set()

    reader = asyncio.create_task(pump())
    try:
        if case.asks:
            await _send_silence(ws, GREETING_SECONDS, lambda: bool(heard))
            assert heard
            await _send_silence(ws, GREETING_TAIL_SECONDS, lambda: False)
            for frame in caller_speech_frames():
                await ws.send(orjson.dumps({"type": "audio", "audio": frame}).decode())
                await asyncio.sleep(FRAME_MS / 1000)
        await _send_silence(ws, case.listen_seconds, terminal.is_set)
        if not ended:
            await ws.send(orjson.dumps({"type": "end"}).decode())
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(_until(ended), END_SECONDS)
    finally:
        reader.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reader
    return heard, ended


async def _until(ended: dict) -> None:
    while not ended:
        await asyncio.sleep(0.05)


@pytest.mark.parametrize("case", CASES)
async def test_the_measured_provider_shapes_never_leave_the_caller_in_silence(case, web_call, provider_shape):
    await provider_shape(fault=case.fault, fault_count=case.fault_count, script=CALLER_SCRIPT)
    async with web_call() as (_workspace_id, ws):
        heard, ended = await _drive(ws, case)

    assert any(line in text for text in heard for line in case.expect_heard)
    assert not any(line in text for text in heard for line in case.forbid_heard)
    compensations = ended.get("compensations") or {}
    for key, count in case.expect_compensations.items():
        assert compensations.get(key) == count
    for key in case.forbid_compensations:
        assert key not in compensations


STALLED_LINE_TIMEOUT_S = 60


@pytest.mark.parametrize(
    "fault",
    [
        pytest.param("silent", id="silent", marks=pytest.mark.stall),
        pytest.param("ack_then_silent", id="ack-then-silent", marks=pytest.mark.acksilent),
    ],
)
async def test_a_provider_that_goes_quiet_never_leaves_the_caller_in_silence(
    fault,
    seeded_workspace,
    dial_and_await_room,
    call_assistant_transcripts,
    provider_shape,
):
    await provider_shape(fault=fault, script="1")
    room = await dial_and_await_room(room=f"e2e-{fault.replace('_', '-')}")
    assert room

    seen: list[str] = []
    for _ in range(STALLED_LINE_TIMEOUT_S):
        seen = await call_assistant_transcripts(seeded_workspace, room)
        if any(PROVIDER_STALLED_LINE in t for t in seen):
            break
        await asyncio.sleep(1)
    logger.info(f"stall tape: fault={fault} room={room} assistant said {seen!r}")

    assert any(RECONNECT_BRIDGE_LINE in t for t in seen)
    assert any(PROVIDER_STALLED_LINE in t for t in seen)
