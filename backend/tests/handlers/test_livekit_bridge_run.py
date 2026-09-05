import asyncio
import contextlib
from unittest.mock import AsyncMock, MagicMock

import httpx2
import orjson
import pytest

from src.handlers.call_helpers.telephony import livekit_bridge as lb

_WS_URL = "ws://media.host/api/webhook/call/abc/media-stream"
_STREAM_TOKEN = "tok"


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
            await self._gate.wait()  # never set -> room_to_ws parks so the ws-driven workers run until teardown
        raise StopAsyncIteration


class _FakeWS:
    def __init__(self, incoming: list[str] | None = None, send_raises_after: int | None = None) -> None:
        self.sent: list[str] = []
        self._incoming = list(incoming or [])
        self._send_raises_after = send_raises_after
        self._blocked = asyncio.Event()  # never set -> ws_to_room parks until cancelled at teardown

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


class _FakeRoom:
    def __init__(self, participants: dict) -> None:
        self._handlers: dict = {}
        self.remote_participants = participants
        self.local_participant = MagicMock(publish_track=AsyncMock(), publish_dtmf=AsyncMock())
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


def _gated_source() -> MagicMock:
    s = _fake_source()
    s.gate = asyncio.Event()

    async def capture(*args, **kwargs) -> None:
        await s.gate.wait()

    s.capture_frame = AsyncMock(side_effect=capture)
    return s


def _sip_participant() -> MagicMock:
    p = MagicMock()
    p.identity = "sip_caller"  # a transfer adds a SECOND sip peer, so the bridge tracks the caller by identity
    p.attributes = {lb.ATTR_CALLER: "+79991112233", lb.ATTR_CALLED: "+74951234567", lb.ATTR_CALL_ID: "call-1"}
    return p


@contextlib.asynccontextmanager
async def _acm(obj):
    yield obj


def _patch_sdk(monkeypatch, room: _FakeRoom, source: MagicMock, stream, ws: _FakeWS) -> None:
    monkeypatch.setattr(lb.rtc, "Room", lambda *a, **k: room)
    monkeypatch.setattr(lb.rtc, "AudioSource", lambda *a, **k: source)
    monkeypatch.setattr(lb.rtc, "LocalAudioTrack", MagicMock())
    monkeypatch.setattr(lb.rtc, "AudioStream", lambda *a, **k: stream)
    monkeypatch.setattr(lb.rtc, "AudioFrame", MagicMock())
    monkeypatch.setattr(lb.websockets, "connect", lambda *a, **k: _acm(ws))
    token = MagicMock()
    token.with_identity.return_value = token
    token.with_grants.return_value = token
    token.to_jwt.return_value = "jwt"
    monkeypatch.setattr(lb.api, "AccessToken", lambda *a, **k: token)
    monkeypatch.setattr(lb.api, "VideoGrants", lambda *a, **k: MagicMock())


@pytest.fixture(autouse=True)
def _every_fake_participant_is_the_caller(monkeypatch):
    monkeypatch.setattr(lb, "_is_sip_participant", lambda p: True)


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
    await asyncio.sleep(0)  # let run_bridge register its room handlers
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
    for _ in range(40):  # let the workers actually forward the frames before we cut the task
        await asyncio.sleep(0)

    with caplog.at_level("INFO"):
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert any("caller frames" in r.getMessage() for r in caplog.records)


async def test_releases_resources_on_sip_wait_timeout(monkeypatch):
    room = _FakeRoom({})  # no SIP participant ever joins
    source = _fake_source()
    ws = _FakeWS()
    _patch_sdk(monkeypatch, room, source, MagicMock(), ws)
    monkeypatch.setattr(lb, "SIP_WAIT_TIMEOUT", 0.05)

    await _run(room, fire_track=False, media_stream=lb.MediaStream(url=_WS_URL, token=_STREAM_TOKEN))

    source.aclose.assert_awaited()  # early return must still clean up
    room.disconnect.assert_awaited()


async def test_releases_resources_when_no_audio_track(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})  # caller present but never publishes audio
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

    await _run(room, fire_track=False, media_stream=None)  # media_stream=None -> webhook fetch runs -> rejects

    source.aclose.assert_awaited()
    room.disconnect.assert_awaited()


async def test_worker_crash_is_logged_not_swallowed(monkeypatch, caplog):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    stream = _FakeStream([_Frame(b"\x10\x00" * 160)])
    ws = _FakeWS(send_raises_after=1)  # start send ok; the first media send raises inside room_to_ws
    _patch_sdk(monkeypatch, room, source, stream, ws)

    with caplog.at_level("WARNING"):
        await _run(room, fire_track=True, media_stream=lb.MediaStream(url=_WS_URL, token=_STREAM_TOKEN))

    assert any("worker crashed" in r.getMessage() for r in caplog.records)
    stream.aclose.assert_awaited()  # crash still unwinds cleanly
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


async def test_ws_media_is_captured_into_room(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    payload = lb.encode_media_for_ws(b"\x10\x00" * 160, lb.TRACK_CALLER)["media"]["payload"]
    ws = _FakeWS(incoming=[orjson.dumps({"event": "media", "media": {"payload": payload}}).decode()])
    _patch_sdk(monkeypatch, room, source, _FakeStream([], block=True), ws)

    task = await _start(room)
    await asyncio.sleep(0.05)  # let ws_to_room decode the media and push it to the room
    await _hangup(room, task)

    source.capture_frame.assert_awaited()
    forwarded = [call.args[0] for call in lb.rtc.AudioFrame.call_args_list if call.args]
    assert lb.ulaw2lin(lb.lin2ulaw(b"\x10\x00" * 160)) in forwarded


def test_the_rejection_asset_is_committed_playable_pcm():
    pcm = lb.rejection_pcm()

    assert pcm is not None  # a refused caller must hear the apology — the asset ships with the code
    assert len(pcm) % 2 == 0  # PCM16
    seconds = len(pcm) / 2 / lb.SAMPLE_RATE
    assert 2.0 < seconds < 15.0  # a spoken sentence, not a truncated stub and not a runaway blob


async def test_ws_send_dtmf_publishes_tones_with_rfc_codes(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    ws = _FakeWS(incoming=[orjson.dumps({"event": "send_dtmf", "digits": "1x*#9"}).decode()])
    _patch_sdk(monkeypatch, room, source, _FakeStream([], block=True), ws)

    task = await _start(room)
    await asyncio.sleep(1.2)  # four valid tones with the inter-tone gap between them
    await _hangup(room, task)

    published = [c.kwargs for c in room.local_participant.publish_dtmf.await_args_list]
    assert published == [
        {"code": 1, "digit": "1"},
        {"code": 10, "digit": "*"},
        {"code": 11, "digit": "#"},
        {"code": 9, "digit": "9"},
    ]  # the junk «x» is dropped, never guessed


async def test_slow_dtmf_publication_never_makes_the_reader_deaf_to_clear(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    publishing = asyncio.Event()

    async def blocked_publish(**_kwargs):
        publishing.set()
        await asyncio.Event().wait()

    room.local_participant.publish_dtmf.side_effect = blocked_publish
    ws = _FakeWS(
        incoming=[
            orjson.dumps({"event": "send_dtmf", "digits": "12345"}).decode(),
            orjson.dumps({"event": "clear"}).decode(),
        ]
    )
    _patch_sdk(monkeypatch, room, source, _FakeStream([], block=True), ws)

    task = await _start(room)
    await asyncio.wait_for(publishing.wait(), timeout=0.5)
    await asyncio.sleep(0)

    source.clear_queue.assert_called_once()
    await _hangup(room, task)


async def test_ws_clear_flushes_playout_on_bargein(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    ws = _FakeWS(incoming=[orjson.dumps({"event": "clear"}).decode()])
    _patch_sdk(monkeypatch, room, source, _FakeStream([], block=True), ws)

    task = await _start(room)
    await asyncio.sleep(0.05)
    await _hangup(room, task)

    source.clear_queue.assert_called()  # barge-in dropped the queued TTS audio


async def test_ws_clear_overtakes_audio_already_queued_for_playout(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _gated_source()
    payload = lb.encode_media_for_ws(b"\x10\x00" * 160, lb.TRACK_CALLER)["media"]["payload"]
    media = orjson.dumps({"event": "media", "media": {"payload": payload}}).decode()
    ws = _FakeWS(incoming=[media] * 8 + [orjson.dumps({"event": "clear"}).decode()])
    _patch_sdk(monkeypatch, room, source, _FakeStream([], block=True), ws)

    task = await _start(room)
    await asyncio.sleep(0.05)

    source.clear_queue.assert_called()

    source.gate.set()
    await _hangup(room, task)

    assert source.capture_frame.await_count == 1


async def test_ws_mark_is_echoed_after_playout(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    ws = _FakeWS(incoming=[orjson.dumps({"event": "mark", "mark": {"name": "responsePart"}}).decode()])
    _patch_sdk(monkeypatch, room, source, _FakeStream([], block=True), ws)

    task = await _start(room)
    await asyncio.sleep(0.05)
    await _hangup(room, task)

    source.wait_for_playout.assert_awaited()  # echo waits for the audio to finish playing out
    assert any(orjson.loads(s) == {"event": "mark", "name": "responsePart"} for s in ws.sent)


async def test_sip_dtmf_is_forwarded_to_ws(monkeypatch):
    room = _FakeRoom({"sip": _sip_participant()})
    source = _fake_source()
    ws = _FakeWS()
    _patch_sdk(monkeypatch, room, source, _FakeStream([], block=True), ws)

    task = await _start(room)
    room.fire("sip_dtmf_received", MagicMock(digit="7"))  # IVR keypress -> call.py's dtmf_handler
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

    operator = _answer(room, "transfer-+74951234567")  # _start already published the caller track
    room.fire("participant_disconnected", operator)  # caller still present in remote_participants

    await asyncio.wait_for(task, timeout=2)

    assert terminated, "the bridge exited while the caller was still on the SIP leg — nothing released it"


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
    room.remote_participants.clear()  # caller already dropped; operator hangs up last
    room.fire("participant_disconnected", operator)

    await asyncio.wait_for(task, timeout=2)  # empty room -> teardown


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
