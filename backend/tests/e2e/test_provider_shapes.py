import asyncio
import contextlib
import logging
from dataclasses import dataclass

import orjson
import pytest

from src.handlers.call_helpers.cascade import CASCADE_REPLY_TIMEOUT
from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.lines import PROVIDER_STALLED_LINE, RECONNECT_BRIDGE_LINE
from src.handlers.call_helpers.response_debt import MAX_CANCELLED_REDRIVES
from tests.e2e.caller import CALLER_SPEECH_MS, WEB_SAMPLE_RATE, caller_speech_pcm, send_web_audio, send_web_silence
from tests.e2e.fake_yandex import ANSWER

pytestmark = [pytest.mark.e2e]
logger = logging.getLogger(__name__)

CALLER_SCRIPT = "сколько стоит стрижка"
GREETING_SECONDS = 10.0
GREETING_TAIL_SECONDS = 1.5
END_SECONDS = 5.0
NATIVE_STALL_TIMEOUT_S = (LIMITS.MAX_CONSECUTIVE_RECONNECTS + 1) * (
    (MAX_CANCELLED_REDRIVES + 2) * CASCADE_REPLY_TIMEOUT + TIMEOUTS.PROVIDER_QUIET_DEADLINE
) + 20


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
            listen_seconds=NATIVE_STALL_TIMEOUT_S,
            terminal_lines=(PROVIDER_STALLED_LINE,),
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


async def _drive(ws, case: ShapeCase) -> tuple[list[str], dict]:
    heard: list[str] = []
    ended: dict = {}
    terminal = asyncio.Event()
    greeted = asyncio.Event()

    async def pump() -> None:
        async for raw in ws:
            message = orjson.loads(raw)
            if message.get("type") == "transcript" and message.get("speaker") == "assistant":
                text = message.get("text", "")
                heard.append(text)
                greeted.set()
                if any(line in text for line in case.terminal_lines):
                    terminal.set()
            elif message.get("type") == "call_ended":
                ended.update(message)
                terminal.set()

    reader = asyncio.create_task(pump())
    try:
        if case.asks:
            await send_web_silence(ws, GREETING_SECONDS, greeted)
            assert heard
            await send_web_silence(ws, GREETING_TAIL_SECONDS, asyncio.Event())
            await send_web_audio(ws, caller_speech_pcm(CALLER_SPEECH_MS, WEB_SAMPLE_RATE))
        await send_web_silence(ws, case.listen_seconds, terminal)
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

    for line in case.expect_heard:
        assert any(line in text for text in heard), (line, heard)
    assert not any(line in text for text in heard for line in case.forbid_heard)
    compensations = ended.get("compensations") or {}
    for key, count in case.expect_compensations.items():
        assert compensations.get(key) == count
    for key in case.forbid_compensations:
        assert key not in compensations


STALLED_LINE_TIMEOUT_S = int(NATIVE_STALL_TIMEOUT_S)


@pytest.mark.stall
async def test_a_provider_that_goes_quiet_never_leaves_the_caller_in_silence(
    seeded_workspace,
    dial_and_await_room,
    call_assistant_transcripts,
    provider_shape,
):
    await provider_shape(fault="silent", script="1")
    room = await dial_and_await_room(room="e2e-silent")
    assert room

    seen: list[str] = []
    for _ in range(STALLED_LINE_TIMEOUT_S):
        seen = await call_assistant_transcripts(seeded_workspace, room)
        if any(PROVIDER_STALLED_LINE in t for t in seen):
            break
        await asyncio.sleep(1)
    logger.info(f"stall tape: room={room} assistant said {seen!r}")

    assert any(RECONNECT_BRIDGE_LINE in t for t in seen)
    assert any(PROVIDER_STALLED_LINE in t for t in seen)
