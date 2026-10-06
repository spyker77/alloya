import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass

import orjson
import pytest

from src.config import CONFIG
from src.enums.telephony import EndCallReasonEnum
from src.handlers.call_helpers.cascade import CASCADE_REPLY_TIMEOUT
from src.handlers.call_helpers.lines import PROVIDER_STALLED_LINE, RECONNECT_BRIDGE_LINE
from tests.e2e.audio import INJECTED_VOICE_HZ
from tests.e2e.caller import CALLER_SPEECH_MS, WEB_SAMPLE_RATE, caller_speech_pcm, send_web_audio, send_web_silence
from tests.e2e.fake_speechkit import CHUNK_BYTES, DEFAULT_SAMPLE_RATE
from tests.e2e.fake_yandex import ANSWER
from tests.e2e.seed import OPENING_LINE
from tests.e2e.speaking_participant import speaking_participant
from tests.e2e.turn_tape import MARKER_RMS_FLOOR, audio_runs, tone_levels

pytestmark = [pytest.mark.e2e]
logger = logging.getLogger(__name__)

CALLER_SCRIPT = "сколько стоит стрижка"
GREETING_SECONDS = 10.0
GREETING_TAIL_SECONDS = 1.5
END_SECONDS = 5.0
RECOVERY_CLIP_SECONDS = 12.0
NATIVE_STALL_TIMEOUT_S = CASCADE_REPLY_TIMEOUT + RECOVERY_CLIP_SECONDS + END_SECONDS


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
            asks=True,
            listen_seconds=NATIVE_STALL_TIMEOUT_S,
            terminal_lines=(PROVIDER_STALLED_LINE,),
            expect_heard=(PROVIDER_STALLED_LINE,),
            forbid_heard=(RECONNECT_BRIDGE_LINE,),
            expect_compensations={"session_abandoned": 1},
            forbid_compensations=("response_owed_reconnect", "provider_cancelled_response"),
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
        if not ended and any(PROVIDER_STALLED_LINE in text for text in heard):
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(_until(ended), END_SECONDS)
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
    if case.fault == "silent":
        assert ended.get("reason") == "assistant_request", ended


STALLED_LINE_TIMEOUT_S = int(NATIVE_STALL_TIMEOUT_S)


@pytest.mark.stall
async def test_a_provider_that_goes_quiet_never_leaves_the_caller_in_silence(
    seeded_stalled_workspace,
    dial_and_await_room,
    call_assistant_transcripts,
    assistant_timeline,
    provider_shape,
    speechkit_shape,
    finalized_call,
):
    await speechkit_shape(chunks=int(RECOVERY_CLIP_SECONDS * DEFAULT_SAMPLE_RATE * 2 / CHUNK_BYTES), audio="speech")
    await provider_shape(fault="silent", script="1")
    room = await dial_and_await_room(room="e2e-silent")
    assert room

    seen: list[str] = []
    wall0, mono0 = time.time(), time.monotonic()
    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        "e2e-silent",
        "stall-observer",
    ) as say:
        for _ in range(int(RECOVERY_CLIP_SECONDS + GREETING_SECONDS)):
            seen = await call_assistant_transcripts(seeded_stalled_workspace, room)
            if OPENING_LINE in seen:
                break
            await asyncio.sleep(1)
        assert OPENING_LINE in seen
        await say.pcm(caller_speech_pcm(CALLER_SPEECH_MS, DEFAULT_SAMPLE_RATE))
        for _ in range(STALLED_LINE_TIMEOUT_S):
            seen = await call_assistant_transcripts(seeded_stalled_workspace, room)
            if any(PROVIDER_STALLED_LINE in t for t in seen):
                break
            await asyncio.sleep(1)
        levels = tone_levels(say.line.heard_pcm, INJECTED_VOICE_HZ)
        timeline = await assistant_timeline(seeded_stalled_workspace, room)
        for expected in (PROVIDER_STALLED_LINE,):
            created = next(at for text, at in timeline if expected in text)
            start = mono0 + created.timestamp() - wall0
            heard = audio_runs(
                [(at, level) for at, level in levels if start - 0.5 <= at <= start + RECOVERY_CLIP_SECONDS + 0.5],
                floor=MARKER_RMS_FLOOR,
            )
            played = max((end - begin for begin, end in heard), default=0.0)
            assert played >= RECOVERY_CLIP_SECONDS - 1.0, (expected, played, heard)
    logger.info(f"stall tape: room={room} assistant said {seen!r}")

    assert not any(RECONNECT_BRIDGE_LINE in t for t in seen)
    assert any(PROVIDER_STALLED_LINE in t for t in seen)
    call = await finalized_call(seeded_stalled_workspace, lambda c: c.call_sid == room, END_SECONDS)
    assert call.end_call_reason == EndCallReasonEnum.ASSISTANT_REQUEST
