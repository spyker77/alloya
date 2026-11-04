import asyncio
import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx2
import orjson
import pytest

from src.handlers.call_helpers.caller_turn_engine import CallerTurnEngine, ForwardCallerAudio
from src.handlers.call_helpers.telephony import livekit_bridge as lb

_WS_URL = "ws://media.host/api/webhook/call/abc/media-stream"
_STREAM_TOKEN = "tok"

pytestmark = pytest.mark.usefixtures("every_fake_participant_is_the_caller")


class _Frame:
    def __init__(self, data: bytes) -> None:
        self.frame = MagicMock(data=data)


class _FakeStream:
    def __init__(self, frames: list[_Frame], block: bool = False) -> None:
        self._frames = list(frames)
        self._block = block
        self._gate = asyncio.Event()
        self.aclose = AsyncMock()

    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(0)
        if self._frames:
            return self._frames.pop(0)
        if self._block:
            await self._gate.wait()
        raise StopAsyncIteration


class _FakeWS:
    def __init__(self, incoming: list[str] | None = None, send_raises_after: int | None = None) -> None:
        self.sent: list[str] = []
        self._incoming = list(incoming or [])
        self._send_raises_after = send_raises_after
        self._blocked = asyncio.Event()

    async def send(self, data: str) -> None:
        if self._send_raises_after is not None and len(self.sent) >= self._send_raises_after:
            raise RuntimeError("ws send boom")
        self.sent.append(data)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._incoming:
            await asyncio.sleep(0)
            return self._incoming.pop(0)
        await self._blocked.wait()
        raise StopAsyncIteration


class _QueuedStream(_FakeStream):
    def __init__(self, incoming: asyncio.Queue[_Frame]) -> None:
        super().__init__([])
        self._incoming = incoming

    async def __anext__(self):
        return await self._incoming.get()


class _QueuedWS(_FakeWS):
    def __init__(self, controls: asyncio.Queue[str]) -> None:
        super().__init__()
        self._controls = controls

    async def __anext__(self):
        return await self._controls.get()


async def _until(predicate):
    async with asyncio.timeout(1):
        while not predicate():
            await asyncio.sleep(0.005)


class _FakeRoom:
    def __init__(self, participants: dict) -> None:
        self._handlers: dict = {}
        self.remote_participants = participants
        self.local_participant = MagicMock(publish_track=AsyncMock())
        self.connect = AsyncMock()
        self.disconnect = AsyncMock()

    def on(self, event: str):
        def deco(fn):
            self._handlers[event] = fn
            return fn

        return deco

    def fire(self, event: str, *args) -> None:
        if event in self._handlers:
            self._handlers[event](*args)


def _fake_source() -> MagicMock:
    s = MagicMock()
    s.capture_frame = AsyncMock()
    s.clear_queue = MagicMock()
    s.wait_for_playout = AsyncMock()
    s.aclose = AsyncMock()
    s.queued_duration = 0.0
    return s


def _sip_participant() -> MagicMock:
    p = MagicMock()
    p.identity = "sip_caller"
    p.attributes = {lb.ATTR_CALLER: "+79991112233", lb.ATTR_CALLED: "+74951234567", lb.ATTR_CALL_ID: "call-1"}
    return p


@contextlib.asynccontextmanager
async def _acm(obj):
    yield obj


def _patch_sdk(monkeypatch, room: _FakeRoom, source: MagicMock, stream, ws: _FakeWS) -> _QueuedStream:
    monkeypatch.setattr(
        lb,
        "speech_gate_model",
        lambda: SimpleNamespace(probability=lambda window, state, rate: (1.0, state)),
    )
    monkeypatch.setattr(lb.rtc, "Room", lambda *a, **k: room)
    monkeypatch.setattr(lb.rtc, "AudioSource", lambda *a, **k: source)
    local_track = MagicMock()
    reference = _QueuedStream(asyncio.Queue())
    monkeypatch.setattr(lb.rtc, "LocalAudioTrack", MagicMock(create_audio_track=MagicMock(return_value=local_track)))
    monkeypatch.setattr(lb.rtc, "AudioStream", lambda track, **k: reference if track is local_track else stream)
    monkeypatch.setattr(lb.rtc, "AudioFrame", MagicMock())
    monkeypatch.setattr(lb.websockets, "connect", lambda *a, **k: _acm(ws))
    token = MagicMock()
    token.with_identity.return_value = token
    token.with_grants.return_value = token
    token.to_jwt.return_value = "jwt"
    monkeypatch.setattr(lb.api, "AccessToken", lambda *a, **k: token)
    monkeypatch.setattr(lb.api, "VideoGrants", lambda *a, **k: MagicMock())
    return reference


async def _run(room: _FakeRoom, *, fire_track: bool, **kwargs):
    task = asyncio.create_task(
        lb.run_bridge(
            "room-1",
            "ws://lk",
            "key",
            "secret",
            **kwargs,
        )
    )
    await asyncio.sleep(0)
    if fire_track:
        track = MagicMock(kind=lb.rtc.TrackKind.KIND_AUDIO)
        room.fire("track_subscribed", track, MagicMock(), object())
    await asyncio.wait_for(task, timeout=2)


async def test_forwards_media_then_releases_every_resource(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    stream = _FakeStream([_Frame(b"\x10\x00" * 160), _Frame(b"\x20\x00" * 160)])
    ws = _FakeWS()
    _patch_sdk(monkeypatch, room, source, stream, ws)

    await _run(room, fire_track=True, media_stream=lb.MediaStream(url=_WS_URL, token=_STREAM_TOKEN))

    assert orjson.loads(ws.sent[0]) == {
        "event": "start",
        "stream_id": "room-1",
        "voice_events": True,
        "echo_free_input": False,
        "reference_voice": True,
    }
    assert sum("media" in orjson.loads(s) for s in ws.sent) == 2
    stream.aclose.assert_awaited()
    source.aclose.assert_awaited()
    room.disconnect.assert_awaited()


async def test_teardown_reports_how_many_caller_frames_crossed_the_sip_boundary(monkeypatch, caplog):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    stream = _FakeStream([_Frame(b"\x10\x00" * 160), _Frame(b"\x20\x00" * 160), _Frame(b"\x30\x00" * 160)])
    ws = _FakeWS()
    _patch_sdk(monkeypatch, room, source, stream, ws)

    with caplog.at_level("INFO"):
        await _run(room, fire_track=True, media_stream=lb.MediaStream(url=_WS_URL, token=_STREAM_TOKEN))

    reported = [r.getMessage() for r in caplog.records if "caller frames" in r.getMessage()]
    assert reported
    assert "forwarded 3 caller frames" in reported[0]


async def test_the_frame_count_survives_a_CANCELLED_teardown(monkeypatch, caplog):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    stream = _FakeStream([_Frame(b"\x10\x00" * 160), _Frame(b"\x20\x00" * 160)], block=True)
    ws = _FakeWS()
    _patch_sdk(monkeypatch, room, source, stream, ws)

    task = asyncio.create_task(
        lb.run_bridge(
            "room-1",
            "ws://lk",
            "key",
            "secret",
            media_stream=lb.MediaStream(url=_WS_URL, token=_STREAM_TOKEN),
        )
    )
    await asyncio.sleep(0)
    room.fire("track_subscribed", MagicMock(kind=lb.rtc.TrackKind.KIND_AUDIO), MagicMock(), object())
    for _ in range(40):
        await asyncio.sleep(0)

    with caplog.at_level("INFO"):
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert any("caller frames" in r.getMessage() for r in caplog.records)


async def test_releases_resources_on_sip_wait_timeout(monkeypatch):
    room = _FakeRoom({})
    source = _fake_source()
    ws = _FakeWS()
    _patch_sdk(monkeypatch, room, source, MagicMock(), ws)
    monkeypatch.setattr(lb, "SIP_WAIT_TIMEOUT", 0.05)

    await _run(room, fire_track=False, media_stream=lb.MediaStream(url=_WS_URL, token=_STREAM_TOKEN))

    source.aclose.assert_awaited()
    room.disconnect.assert_awaited()


async def test_releases_resources_when_no_audio_track(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    ws = _FakeWS()
    _patch_sdk(monkeypatch, room, source, MagicMock(), ws)
    monkeypatch.setattr(lb, "SIP_WAIT_TIMEOUT", 0.05)

    await _run(room, fire_track=False, media_stream=lb.MediaStream(url=_WS_URL, token=_STREAM_TOKEN))

    source.aclose.assert_awaited()
    room.disconnect.assert_awaited()


async def test_releases_resources_on_webhook_rejection(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    ws = _FakeWS()
    _patch_sdk(monkeypatch, room, source, MagicMock(), ws)
    resp = MagicMock(status_code=503)

    async def _reject(*a, **k):
        raise httpx2.HTTPStatusError("rejected", request=MagicMock(), response=resp)

    monkeypatch.setattr(lb, "fetch_media_stream", _reject)

    await _run(room, fire_track=False, media_stream=None)

    source.aclose.assert_awaited()
    room.disconnect.assert_awaited()


async def test_worker_crash_is_logged_not_swallowed(monkeypatch, caplog):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    stream = _FakeStream([_Frame(b"\x10\x00" * 160)])
    ws = _FakeWS(send_raises_after=1)
    _patch_sdk(monkeypatch, room, source, stream, ws)

    with caplog.at_level("WARNING"):
        await _run(room, fire_track=True, media_stream=lb.MediaStream(url=_WS_URL, token=_STREAM_TOKEN))

    assert any("worker crashed" in r.getMessage() for r in caplog.records)
    stream.aclose.assert_awaited()
    room.disconnect.assert_awaited()


async def _start(room: _FakeRoom) -> asyncio.Task:
    task = asyncio.create_task(
        lb.run_bridge(
            "room-1",
            "ws://lk",
            "key",
            "secret",
            media_stream=lb.MediaStream(url=_WS_URL, token=_STREAM_TOKEN),
        )
    )
    await asyncio.sleep(0)
    room.fire("track_subscribed", MagicMock(kind=lb.rtc.TrackKind.KIND_AUDIO), MagicMock(), object())
    return task


async def _hangup(room: _FakeRoom, task: asyncio.Task) -> None:
    caller = room.remote_participants.pop("sip", None) or MagicMock()
    room.fire("participant_disconnected", caller)
    await asyncio.wait_for(task, timeout=2)


async def test_missing_speech_gate_cannot_advertise_reference_voice(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    ws = _FakeWS()
    _patch_sdk(monkeypatch, room, _fake_source(), _FakeStream([], block=True), ws)
    monkeypatch.setattr(lb, "speech_gate_model", lambda: None)

    with pytest.raises(RuntimeError, match="requires the speech gate model"):
        await _run(room, fire_track=True, media_stream=lb.MediaStream(_WS_URL, _STREAM_TOKEN))

    assert ws.sent == []
    room.disconnect.assert_awaited_once()


async def test_ws_media_is_captured_into_room(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    payload = lb.encode_media_for_ws(b"\x10\x00" * 160, lb.TRACK_CALLER)["media"]["payload"]
    ws = _FakeWS(incoming=[orjson.dumps({"event": "media", "media": {"payload": payload}}).decode()])
    _patch_sdk(monkeypatch, room, source, _FakeStream([], block=True), ws)

    task = await _start(room)
    await asyncio.sleep(0.05)
    await _hangup(room, task)

    source.capture_frame.assert_awaited()
    forwarded = [call.args[0] for call in lb.rtc.AudioFrame.call_args_list if call.args]
    assert lb.ulaw2lin(lb.lin2ulaw(b"\x10\x00" * 160)) in forwarded


async def test_own_playout_and_clear_preserve_caller_frames_before_suppression(monkeypatch):
    incoming = asyncio.Queue()
    controls = asyncio.Queue()
    original = []
    observed = []
    output = b"\x45\x00" * 160

    class Suppressor:
        def process_with_voice(self, pcm):
            original.append(pcm)
            return output, [False, False]

    references = []

    class Gate:
        def reference(self, pcm):
            references.append(pcm)

        def observe(self, pcm):
            observed.append(pcm)
            return False

    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    source.queued_duration = 1.0
    ws = _QueuedWS(controls)
    reference = _patch_sdk(monkeypatch, room, source, _QueuedStream(incoming), ws)
    monkeypatch.setattr(lb, "build_noise_suppressor", Suppressor)
    monkeypatch.setattr(lb, "CallerPresence", Gate)
    task = await _start(room)
    frames = [b"\x21\x00" * 160, b"\x32\x00" * 160]
    try:
        payload = lb.encode_media_for_ws(b"\x65\x00" * 160, lb.TRACK_CALLER)
        await controls.put(orjson.dumps({"event": "media", "media": payload["media"]}).decode())
        await _until(lambda: source.capture_frame.await_count == 1)
        assert references == []
        await reference._incoming.put(_Frame(b"\x10\x00" * 160))
        await _until(lambda: len(references) == 1)
        await _until(lambda: any(orjson.loads(row).get("event") == "playout" for row in ws.sent))
        await incoming.put(_Frame(frames[0]))
        await _until(lambda: len(original) == 1)
        await controls.put(orjson.dumps({"event": "clear"}).decode())
        await _until(lambda: source.clear_queue.call_count == 1)
        await reference._incoming.put(_Frame(b"\x11\x00" * 160))
        await _until(lambda: len(references) == 2)
        source.queued_duration = 0
        await _until(lambda: lb.playout_event(False) in [orjson.loads(row) for row in ws.sent])
        await incoming.put(_Frame(frames[1]))
        await _until(lambda: len(original) == 2)
    finally:
        await _hangup(room, task)

    reference.aclose.assert_awaited()
    assert references == [b"\x10\x00" * 160, b"\x11\x00" * 160]
    assert original == observed == frames
    wire = [orjson.loads(row) for row in ws.sent]
    assert wire[0]["echo_free_input"] is False
    assert [row for row in wire if "media" in row] == [lb.encode_media_for_ws(output, lb.TRACK_CALLER)] * 2
    assert [row for row in wire if row.get("event") == "playout"] == [lb.playout_event(True), lb.playout_event(False)]


@pytest.mark.parametrize("playout_ends_first", [False, True])
async def test_own_playout_cannot_latch_voice_activity_or_discard_the_caller_tail(monkeypatch, playout_ends_first):
    incoming = asyncio.Queue()
    controls = asyncio.Queue()
    processed = []

    class Suppressor:
        def process_with_voice(self, pcm):
            processed.append(pcm)
            return pcm, [any(pcm)] * 2

    class Gate:
        open = True

        def observe(self, pcm):
            return self.open and any(pcm)

    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    source.queued_duration = 1.0
    ws = _QueuedWS(controls)
    gate = Gate()
    _patch_sdk(monkeypatch, room, source, _QueuedStream(incoming), ws)
    monkeypatch.setattr(lb, "build_noise_suppressor", Suppressor)
    monkeypatch.setattr(lb, "CallerPresence", lambda: gate)
    task = await _start(room)
    frames = []

    def wire():
        return [orjson.loads(row) for row in ws.sent]

    async def feed(level, count):
        for _ in range(count):
            frame = bytes([level, 0]) * 160
            frames.append(frame)
            await incoming.put(_Frame(frame))
        await _until(lambda: len(processed) == len(frames))

    try:
        payload = lb.encode_media_for_ws(b"\x65\x00" * 160, lb.TRACK_CALLER)
        await controls.put(orjson.dumps({"event": "media", "media": payload["media"]}).decode())
        await _until(lambda: lb.playout_event(True) in wire())
        await feed(0, 2)
        await feed(31, 3)
        assert lb.voice_event(True) in wire()
        if playout_ends_first:
            source.queued_duration = 0.0
            await _until(lambda: lb.playout_event(False) in wire())
        gate.open = False
        await feed(15, 5)
        assert lb.voice_event(False) not in wire()
        if not playout_ends_first:
            source.queued_duration = 0.0
            await _until(lambda: lb.playout_event(False) in wire())
        gate.open = True
        await feed(7, 3)
        assert sum(row == lb.voice_event(True) for row in wire()) == 1
        await feed(0, 5)
    finally:
        await _hangup(room, task)

    assert processed == frames
    source.clear_queue.assert_not_called()
    rows = wire()
    assert rows.index(lb.playout_event(False)) < rows.index(lb.voice_event(False))
    clock = [0.0]
    engine = CallerTurnEngine(clock=lambda: clock[0], echo_free_input=False, reference_voice=False)
    forwarded = []
    for row in wire():
        intents = []
        if row.get("event") == "playout":
            if row["active"]:
                engine.playout_started()
            else:
                intents = engine.playout_finished()
        elif "media" in row:
            clock[0] += 0.02
            intents = engine.caller_audio(lb.decode_media_from_ws(row), lb.SAMPLE_RATE)
        elif row.get("event") == "voice":
            intents = engine.voice_started() if row["speaking"] else engine.voice_ended()
        elif row.get("event") == "voice_pending":
            intents = engine.silence_began()
        for intent in intents:
            if isinstance(intent, ForwardCallerAudio):
                forwarded.extend(intent.frames)
    assert b"".join(forwarded) == b"".join(lb.ulaw2lin(lb.lin2ulaw(frame)) for frame in frames)


@pytest.mark.parametrize("reset", [False, True])
async def test_echo_cannot_resume_caller_after_an_acoustic_pause(monkeypatch, reset):
    incoming, controls = asyncio.Queue(), asyncio.Queue()
    processed = []

    class Suppressor:
        def process_with_voice(self, pcm):
            processed.append(pcm)
            return pcm, [any(pcm)] * 2

    class Gate:
        def observe(self, pcm):
            return pcm[0] == 31

    room = _FakeRoom({"sip": _sip_participant()})
    ws = _QueuedWS(controls)
    _patch_sdk(monkeypatch, room, _fake_source(), _QueuedStream(incoming), ws)
    monkeypatch.setattr(lb, "build_noise_suppressor", Suppressor)
    monkeypatch.setattr(lb, "CallerPresence", Gate)
    task = await _start(room)
    frames = []

    def wire():
        return [orjson.loads(row) for row in ws.sent]

    async def feed(level, count):
        for _ in range(count):
            frame = bytes([level, 0]) * 160
            frames.append(frame)
            await incoming.put(_Frame(frame))
        await _until(lambda: len(processed) == len(frames))

    try:
        await feed(0, 2)
        await feed(31, 3)
        await feed(7, 8)
        assert lb.silence_began_event() not in wire()
        await feed(0, 3)
        assert lb.silence_began_event() in wire()
        if reset:
            await controls.put(orjson.dumps({"event": "reset_vad"}).decode())
            await _until(controls.empty)
        await feed(15, 8)
        assert sum(row == lb.voice_event(True) for row in wire()) == 1
        await feed(31, 3)
        assert sum(row == lb.voice_event(True) for row in wire()) == 2
        await feed(7, 8)
        await feed(0, 5)
    finally:
        await _hangup(room, task)

    assert processed == frames
    assert [row for row in wire() if "media" in row] == [
        lb.encode_media_for_ws(frame, lb.TRACK_CALLER) for frame in frames
    ]


async def test_non_echo_noise_cannot_open_or_hold_a_caller_turn(monkeypatch):
    incoming, controls = asyncio.Queue(), asyncio.Queue()
    processed = []

    class Suppressor:
        def process_with_voice(self, pcm):
            processed.append(pcm)
            return pcm, [pcm[0] in (31, 7)] * 2

    class Presence:
        def observe(self, pcm):
            return True

    class Gate:
        open = False

        def __init__(self, *args):
            pass

        def observe(self, pcm):
            self.open = pcm[0] == 31

    room = _FakeRoom({"sip": _sip_participant()})
    ws = _QueuedWS(controls)
    _patch_sdk(monkeypatch, room, _fake_source(), _QueuedStream(incoming), ws)
    monkeypatch.setattr(lb, "build_noise_suppressor", Suppressor)
    monkeypatch.setattr(lb, "CallerPresence", Presence)
    monkeypatch.setattr(lb, "SpeechGate", Gate)
    task = await _start(room)
    frames = []

    def voice_events():
        return [row for raw in ws.sent if (row := orjson.loads(raw)).get("event") == "voice"]

    async def feed(level, count):
        for _ in range(count):
            frame = bytes([level, 0]) * 160
            frames.append(frame)
            await incoming.put(_Frame(frame))
        await _until(lambda: len(processed) == len(frames))

    try:
        await feed(15, 8)
        assert voice_events() == []
        await feed(31, 3)
        await feed(7, 8)
        assert voice_events() == [lb.voice_event(True)]
        await feed(15, 8)
        assert voice_events() == [lb.voice_event(True), lb.voice_event(False)]
        await controls.put(orjson.dumps({"event": "reset_vad"}).decode())
        await _until(controls.empty)
        await feed(15, 8)
        assert voice_events() == [lb.voice_event(True), lb.voice_event(False)]
        await feed(31, 3)
        await feed(15, 8)
        assert voice_events() == [lb.voice_event(True), lb.voice_event(False)] * 2
    finally:
        await _hangup(room, task)

    assert processed == frames
    assert [row for raw in ws.sent if "media" in (row := orjson.loads(raw))] == [
        lb.encode_media_for_ws(frame, lb.TRACK_CALLER) for frame in frames
    ]


def test_the_rejection_asset_is_committed_playable_pcm():
    pcm = lb.rejection_pcm()

    assert pcm is not None
    assert len(pcm) % 2 == 0
    seconds = len(pcm) / 2 / lb.SAMPLE_RATE
    assert 2.0 < seconds < 15.0


async def test_ws_clear_flushes_playout_on_bargein(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    ws = _FakeWS(incoming=[orjson.dumps({"event": "clear"}).decode()])
    _patch_sdk(monkeypatch, room, source, _FakeStream([], block=True), ws)

    task = await _start(room)
    await asyncio.sleep(0.05)
    await _hangup(room, task)

    source.clear_queue.assert_called()


async def test_ws_clear_overtakes_audio_already_queued_for_playout(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    controls = asyncio.Queue()
    ws = _QueuedWS(controls)
    _patch_sdk(monkeypatch, room, source, _FakeStream([], block=True), ws)
    monkeypatch.setattr(lb.rtc, "AudioFrame", lambda data, *args: SimpleNamespace(data=data))
    capturing = asyncio.Event()
    resume = asyncio.Event()
    played = bytearray()
    chunks = []
    frame_bytes = lb.SAMPLE_RATE * lb.FRAME_MS // 1000 * 2

    async def capture(frame):
        data = frame.data
        chunks.append(data)
        if not capturing.is_set():
            played.extend(data[:frame_bytes])
            capturing.set()
            await resume.wait()
            played.extend(data[frame_bytes:])
        else:
            played.extend(data)

    source.capture_frame.side_effect = capture
    source.clear_queue.side_effect = played.clear

    async def media(pcm):
        wire = lb.encode_media_for_ws(pcm, lb.TRACK_CALLER)
        await controls.put(orjson.dumps({"event": "media", **wire}).decode())
        return lb.decode_media_from_ws(wire)

    task = await _start(room)
    try:
        await media(b"\x10\x00" * 8000)
        await capturing.wait()
        await media(b"\x20\x00" * 320)
        await controls.put(orjson.dumps({"event": "clear"}).decode())
        await _until(lambda: source.clear_queue.called)
        current = await media(b"\x30\x00" * 487)
        await controls.put(orjson.dumps({"event": "mark", "mark": {"name": "current"}}).decode())
        resume.set()
        await _until(lambda: lb.mark_echo_event("current") in [orjson.loads(row) for row in ws.sent])
        assert bytes(played) == current
        assert all(len(chunk) <= frame_bytes for chunk in chunks)
    finally:
        resume.set()
        await _hangup(room, task)


async def test_ws_mark_is_echoed_after_playout(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    controls = asyncio.Queue()
    ws = _QueuedWS(controls)
    _patch_sdk(monkeypatch, room, source, _FakeStream([], block=True), ws)
    draining = asyncio.Event()
    drained = asyncio.Event()

    async def wait_for_playout():
        draining.set()
        await drained.wait()

    source.wait_for_playout.side_effect = wait_for_playout

    task = await _start(room)
    try:
        await controls.put(orjson.dumps({"event": "mark", "mark": {"name": "old"}}).decode())
        await draining.wait()
        assert lb.mark_echo_event("old") not in [orjson.loads(row) for row in ws.sent]
        await controls.put(orjson.dumps({"event": "clear"}).decode())
        await _until(lambda: source.clear_queue.called)
        await controls.put(orjson.dumps({"event": "mark", "mark": {"name": "current"}}).decode())
        drained.set()
        await _until(lambda: lb.mark_echo_event("current") in [orjson.loads(row) for row in ws.sent])
        assert lb.mark_echo_event("old") not in [orjson.loads(row) for row in ws.sent]
    finally:
        drained.set()
        await _hangup(room, task)


async def test_sip_dtmf_is_forwarded_to_ws(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    ws = _FakeWS()
    _patch_sdk(monkeypatch, room, source, _FakeStream([], block=True), ws)

    task = await _start(room)
    room.fire("sip_dtmf_received", MagicMock(digit="7"))
    await asyncio.sleep(0.05)
    await _hangup(room, task)

    assert any(orjson.loads(s) == {"event": "dtmf", "digit": "7"} for s in ws.sent)


def _answer(room, identity: str) -> MagicMock:
    operator = MagicMock()
    operator.identity = identity
    room.fire("track_subscribed", MagicMock(kind=lb.rtc.TrackKind.KIND_AUDIO), MagicMock(), operator)
    return operator


async def test_operator_leaving_ends_the_call_rather_than_stranding_the_caller(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    _patch_sdk(monkeypatch, room, _fake_source(), _FakeStream([]), _FakeWS())
    terminated: list[str] = []
    monkeypatch.setattr(
        lb.LiveKitControlClient,
        "terminate_call",
        AsyncMock(side_effect=lambda room_name: terminated.append(room_name) or True),
    )
    task = await _start(room)

    operator = _answer(room, "transfer-+74951234567")
    room.fire("participant_disconnected", operator)

    await asyncio.wait_for(task, timeout=2)

    assert terminated


async def test_a_caller_who_hung_up_first_is_not_terminated_again(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    _patch_sdk(monkeypatch, room, _fake_source(), _FakeStream([]), _FakeWS())
    terminated: list[str] = []
    monkeypatch.setattr(
        lb.LiveKitControlClient,
        "terminate_call",
        AsyncMock(side_effect=lambda room_name: terminated.append(room_name) or True),
    )
    task = await _start(room)

    caller = room.remote_participants.pop("sip")
    room.fire("participant_disconnected", caller)

    await asyncio.wait_for(task, timeout=2)

    assert terminated == []


async def test_a_transfer_nobody_answered_leaves_the_caller_with_the_assistant(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    _patch_sdk(monkeypatch, room, _fake_source(), _FakeStream([], block=True), _FakeWS())
    task = await _start(room)

    never_answered = MagicMock()
    never_answered.identity = "transfer-+74951234567"
    room.fire("participant_disconnected", never_answered)
    await asyncio.sleep(0.05)

    assert not task.done()
    await _hangup(room, task)


async def test_bridge_leaves_once_the_last_human_is_gone(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    _patch_sdk(monkeypatch, room, _fake_source(), _FakeStream([], block=True), _FakeWS())
    task = await _start(room)

    operator = _answer(room, "transfer-+74951234567")
    room.remote_participants.clear()
    room.fire("participant_disconnected", operator)

    await asyncio.wait_for(task, timeout=2)


def test_media_encoding_tags_the_caller_by_default():
    assert lb.encode_media_for_ws(b"\x10\x00" * 160, lb.TRACK_CALLER)["media"]["track"] == "caller"


def test_media_encoding_tags_the_operator_explicitly():
    assert lb.encode_media_for_ws(b"\x10\x00" * 160, lb.TRACK_OPERATOR)["media"]["track"] == "operator"


async def test_a_live_transfer_survives_the_bridge_crashing(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    _patch_sdk(monkeypatch, room, _fake_source(), _FakeStream([]), _FakeWS())
    terminated: list[str] = []
    monkeypatch.setattr(
        lb.LiveKitControlClient,
        "terminate_call",
        AsyncMock(side_effect=lambda room_name: terminated.append(room_name) or True),
    )
    task = await _start(room)

    operator = _answer(room, "transfer-+74951234567")
    room.remote_participants["transfer-+74951234567"] = operator
    caller = room.remote_participants["sip"]
    room.fire("participant_disconnected", caller)

    await asyncio.wait_for(task, timeout=2)

    assert terminated == []
