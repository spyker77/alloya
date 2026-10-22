import asyncio
import base64
import contextlib
import itertools
import logging
import time
from dataclasses import dataclass
from unittest.mock import AsyncMock

import orjson
import pytest

from src.config import CONFIG
from src.enums.telephony import EndCallReasonEnum
from src.handlers.call_helpers.cascade import CASCADE_REPLY_TIMEOUT
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.lines import PROVIDER_STALLED_LINE, RECONNECT_BRIDGE_LINE
from tests.e2e.audio import INJECTED_VOICE_HZ, rms, speech_like_pcm
from tests.e2e.caller import CALLER_SPEECH_MS, WEB_SAMPLE_RATE, caller_speech_pcm, send_web_audio, send_web_silence
from tests.e2e.fake_speechkit import CHUNK_BYTES, DEFAULT_SAMPLE_RATE
from tests.e2e.fake_yandex import ANSWER
from tests.e2e.seed import OPENING_LINE
from tests.e2e.speaking_participant import speaking_participant
from tests.e2e.turn_tape import AUDIBLE_RMS, MARKER_RMS_FLOOR, audio_runs, tone_levels

pytestmark = [pytest.mark.e2e]
logger = logging.getLogger(__name__)

CALLER_SCRIPT = "сколько стоит стрижка"
GREETING_SECONDS = 10.0
GREETING_TAIL_SECONDS = 1.5
END_SECONDS = 5.0
RECOVERY_CLIP_SECONDS = 12.0
WEB_DELIVERY_JITTER_SECONDS = 1.0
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


async def _drive(ws, case: ShapeCase) -> tuple[list[str], dict, dict[str, list[tuple[float, bytes]]]]:
    heard: list[str] = []
    ended: dict = {}
    injected: dict[str, list[tuple[float, bytes]]] = {}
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
            elif message.get("type") == "audio" and message.get("injected"):
                injected.setdefault(message["item_id"], []).append(
                    (time.monotonic(), base64.b64decode(message["audio"], validate=True))
                )
            elif message.get("type") == "call_ended":
                ended.update(message)
                terminal.set()

    reader = asyncio.create_task(pump())
    try:
        if case.asks:
            await send_web_silence(ws, GREETING_SECONDS, greeted)
            assert heard
            await send_web_silence(ws, GREETING_TAIL_SECONDS, asyncio.Event())
            injected.clear()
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
    return heard, ended, injected


async def _until(ended: dict) -> None:
    while not ended:
        await asyncio.sleep(0.05)


def _assert_web_recovery_audio(frames: list[tuple[float, bytes]]) -> None:
    assert frames
    bytes_per_second = WEB_SAMPLE_RATE * 2
    assert sum(len(pcm) for _, pcm in frames) == int(RECOVERY_CLIP_SECONDS * bytes_per_second)
    assert all(0 < len(pcm) <= int(TIMEOUTS.INJECTED_CHUNK_SECONDS * bytes_per_second) for _, pcm in frames)
    assert all(rms(pcm) >= AUDIBLE_RMS for _, pcm in frames)
    assert all(before[0] <= after[0] for before, after in itertools.pairwise(frames))
    received_bytes = 0
    for at, pcm in frames:
        covered_until = (
            frames[0][0]
            + received_bytes / bytes_per_second
            + TIMEOUTS.INJECTED_PLAYBACK_LEAD
            + WEB_DELIVERY_JITTER_SECONDS
        )
        assert at <= covered_until, (at, covered_until, received_bytes)
        received_bytes += len(pcm)
    delivery_span = (
        frames[-1][0] - frames[0][0] + len(frames[-1][1]) / bytes_per_second + TIMEOUTS.INJECTED_PLAYBACK_LEAD
    )
    assert delivery_span >= RECOVERY_CLIP_SECONDS - WEB_DELIVERY_JITTER_SECONDS, delivery_span


@pytest.mark.webstall
async def test_web_recovery_audio_measurement_rejects_short_burst_and_silent_delivery(monkeypatch):
    pcm = speech_like_pcm(int(RECOVERY_CLIP_SECONDS * 1000), WEB_SAMPLE_RATE, INJECTED_VOICE_HZ)
    chunk = int(TIMEOUTS.INJECTED_CHUNK_SECONDS * WEB_SAMPLE_RATE * 2)
    frames = [
        (
            100.0 + max(0.0, offset / (WEB_SAMPLE_RATE * 2) - TIMEOUTS.INJECTED_PLAYBACK_LEAD),
            pcm[offset : offset + chunk],
        )
        for offset in range(0, len(pcm), chunk)
    ]

    @contextlib.asynccontextmanager
    async def web_call():
        yield None, None

    async def drive(ws, case):
        return (
            [PROVIDER_STALLED_LINE],
            {"reason": "assistant_request", "compensations": {"session_abandoned": 1}},
            {"injected_terminal": _captured},
        )

    monkeypatch.setitem(globals(), "_drive", drive)
    valid = (frames, [frames[0], *[(at + 0.8, data) for at, data in frames[1:]]])
    invalid = (
        [],
        frames[:-1],
        [(100.0, pcm)],
        [(100.0, data) for _, data in frames],
        [frames[0], *[(111.0, data) for _, data in frames[1:]]],
        [(at, bytes(len(data))) for at, data in frames],
        [*frames[:-1], (frames[-1][0], bytes(len(frames[-1][1])))],
    )
    for accepted, captures in ((True, valid), (False, invalid)):
        for _captured in captures:
            with contextlib.nullcontext() if accepted else pytest.raises(AssertionError):
                await test_the_measured_provider_shapes_never_leave_the_caller_in_silence(
                    CASES[0].values[0], web_call, AsyncMock(), AsyncMock()
                )


@pytest.mark.parametrize("case", CASES)
async def test_the_measured_provider_shapes_never_leave_the_caller_in_silence(
    case,
    web_call,
    provider_shape,
    speechkit_shape,
):
    if case.fault == "silent":
        await speechkit_shape(chunks=int(RECOVERY_CLIP_SECONDS * WEB_SAMPLE_RATE * 2 / CHUNK_BYTES), audio="speech")
    await provider_shape(fault=case.fault, fault_count=case.fault_count, script=CALLER_SCRIPT)
    async with web_call() as (_workspace_id, ws):
        heard, ended, injected = await _drive(ws, case)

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
        assert len(injected) == 1, tuple(injected)
        _assert_web_recovery_audio(next(iter(injected.values())))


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
