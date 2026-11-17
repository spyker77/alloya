import asyncio
import base64
import inspect
import json
import time
import wave
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import httpx2
import pytest

from tests.manual import _caller_bridge as bridge
from tests.manual import _caller_fidelity as fidelity
from tests.manual import _web_call as web_call
from tests.manual import check_data_capture as capture
from tests.manual._caller_stream import AudioBuffer, CallerCoach, CallerModel

GEMINI = bridge.GeminiCaller("test", True)
REALTIME = bridge.RealtimeCaller(CallerModel.REALTIME, "medium", (bridge.HANG_UP_TOOL,), CallerCoach.OFF)


def connect_pair(monkeypatch, assistant, caller_socket):
    monkeypatch.setattr(
        web_call.websockets,
        "connect",
        lambda url, **_kwargs: assistant if "/api/playground/" in url else caller_socket,
    )


@pytest.mark.parametrize("reason", ["assistant_request", "client_end", "silence_timeout"])
def test_conversation_result_retains_server_terminal_separately_from_tools(reason):
    run = bridge.BridgeRun(
        termination={"type": "caller_hang_up"},
        events=[
            {"type": "caller_hang_up"},
            {"type": "server_end", "frame": {"type": "call_ended", "reason": reason}},
        ],
    )
    result = bridge.conversation_result(run, [], {}, [])
    assert result.end_reason == reason
    assert result.tools == []
    assert result.error is None
    run.events.pop()
    assert bridge.conversation_result(run, ["end_call"], {}, []).end_reason is None
    run.events.append({"type": "server_end", "frame": {"type": "error", "reason": "assistant_request"}})
    assert bridge.conversation_result(run, [], {}, []).end_reason is None
    run.error = "receiver failed"
    assert bridge.conversation_result(run, [], {}, []).error == run.error


def patch_sleep(monkeypatch, fake):
    monkeypatch.setattr(bridge.asyncio, "sleep", fake)
    monkeypatch.setattr(web_call.asyncio, "sleep", fake)


class Socket:
    def __init__(self, messages):
        self.incoming = asyncio.Queue()
        for message in messages:
            self.incoming.put_nowait(message)
        self.on_send = None
        self.close_code = 1000
        self.close_reason = "fixture close"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def recv(self):
        return json.dumps({"setupComplete": {}})

    async def __aiter__(self):
        while True:
            message = await self.incoming.get()
            if isinstance(message, Exception):
                raise message
            if message is None:
                return
            yield json.dumps(message)
            self.incoming.task_done()

    async def send(self, raw):
        message = json.loads(raw)
        if self.on_send is not None:
            result = self.on_send(message)
            if inspect.isawaitable(result):
                await result
        if message.get("type") == "end":
            self.incoming.put_nowait(None)


def audio_message(pcm, complete):
    return {
        "serverContent": {
            "modelTurn": {"parts": [{"inlineData": {"data": base64.b64encode(pcm).decode()}}]},
            "outputTranscription": {"text": "Завтра после обеда"},
            "turnComplete": complete,
        }
    }


@pytest.mark.parametrize("preparation_steps", [1, 50])
@pytest.mark.parametrize(
    "failure", [None, "cancelled", "empty", "timeout", "missing_target", "target_pause", "target_ended", "mixed_onset"]
)
async def test_directed_interruptions_prepare_before_playback_and_fail_closed(monkeypatch, preparation_steps, failure):
    real_sleep = asyncio.sleep
    clock = [1000.0]
    monotonic = SimpleNamespace(monotonic=lambda: clock[0])
    monkeypatch.setattr(bridge, "time", monotonic)
    monkeypatch.setattr(web_call, "time", monotonic)
    monkeypatch.setattr(bridge, "QUIET_S", 0.12)
    monkeypatch.setattr(bridge, "VAD_SETTLE_S", 0.0)
    monkeypatch.setattr(bridge, "TRAILING_SILENCE_S", 0.08)
    monkeypatch.setattr(bridge, "RESPONSE_TIMEOUT", 2.0)

    async def tick(seconds):
        await real_sleep(0)
        if asyncio.current_task().get_name() == "caller_keepalive":
            clock[0] += min(seconds, 0.04)

    patch_sleep(monkeypatch, tick)
    pcm = lambda sample: sample.to_bytes(2, "little") * (bridge.FRAME_BYTES // 2)
    assistant = Socket([{"type": "session.started"}, {**web_call.audio_frame(pcm(300) * 3), "item_id": "greeting"}])
    actor = Socket([])
    connect_pair(monkeypatch, assistant, actor)
    sent, requests, order = [], [], []
    correction_frames = []

    async def respond(message):
        sent.append(message)
        if message["type"] != "response.create":
            return
        index = len(requests) + 1
        requests.append(index)
        response_id = f"resp_{index}"
        actor.incoming.put_nowait({"type": "response.created", "response": {"id": response_id}})
        if index == 2:
            actor.incoming.put_nowait({"type": "response.done", "response": {"id": "resp_1", "status": "completed"}})
            for _ in range(preparation_steps):
                await tick(0.04)
        if index == 2 and failure == "timeout":
            return
        if index != 2 or failure != "empty":
            actor.incoming.put_nowait(
                {
                    "type": "response.output_audio.delta",
                    "response_id": response_id,
                    "item_id": f"item_{index}",
                    "delta": base64.b64encode(pcm(1000 + index) * (8 if index == 2 else 1)).decode(),
                }
            )
        actor.incoming.put_nowait({"type": "response.output_audio.done", "response_id": response_id})
        actor.incoming.put_nowait(
            {
                "type": "response.done",
                "response": {
                    "id": response_id,
                    "status": "cancelled" if index == 2 and failure == "cancelled" else "completed",
                },
            }
        )
        order.append(f"prepared-{index}")

    def received(message):
        if message["type"] != "audio":
            return
        audio = base64.b64decode(message["audio"])
        if audio == pcm(1001) and "elicitor" not in order:
            order.append("elicitor")
            assistant.incoming.put_nowait({**web_call.audio_frame(pcm(350) * 2), "item_id": "filler", "injected": True})
            if failure != "missing_target":
                target = pcm(400) * 100
                if failure == "target_pause":
                    target = pcm(400) * 2 + pcm(0) * 3 + target
                elif failure == "target_ended":
                    target = pcm(400) * 2
                elif failure == "mixed_onset":
                    target = pcm(0)[: bridge.FRAME_BYTES // 2]
                assistant.incoming.put_nowait({**web_call.audio_frame(target), "item_id": "target"})
                if failure in {"target_ended", "mixed_onset"}:
                    assistant.incoming.put_nowait({**web_call.audio_frame(pcm(600) * 100), "item_id": "unrelated"})
        elif audio == pcm(1002):
            correction_frames.append(audio)
            if len(correction_frames) == 1:
                order.append("correction")
            if len(correction_frames) == 8:
                assistant.incoming.put_nowait({"type": "stop_playback"})
                assistant.incoming.put_nowait({**web_call.audio_frame(pcm(500) * 8), "item_id": "corrected-answer"})
        elif message["type"] == "end":
            assistant.incoming.put_nowait({"type": "call_ended", "reason": "client_end"})

    actor.on_send = respond
    assistant.on_send = received
    run = await bridge.bridge_run(
        {"Authorization": "Bearer fixture-token"},
        "assistant",
        "Read only the cue",
        REALTIME,
        [bridge.BargeIn("question", "correction", False, 0.08)],
        False,
        None,
    )
    assert not any(message["type"] == "input_audio_buffer.append" for message in sent)
    assert any(frame["direction"] == "assistant" and frame["rms"] == 300 for frame in run.audio_frames), run.error
    if failure and failure not in {"target_pause", "mixed_onset"}:
        assert run.error
        if failure != "target_ended":
            assert "correction" not in order
        if failure not in {"missing_target", "target_ended"}:
            assert "elicitor" not in order
    else:
        assert run.error is None
        assert order == ["prepared-1", "prepared-2", "elicitor", "correction"]
        target_id = "unrelated" if failure == "mixed_onset" else "target"
        onset = next(
            frame["at"] + span["offset_bytes"] / (bridge.PCM_RATE * 2)
            for frame in run.audio_frames
            if frame["direction"] == "assistant"
            for span in frame["item_spans"]
            if span["item_id"] == target_id and span["rms"] > bridge.AUDIBLE_RMS
        )
        assert 0.08 <= run.marks["a0.barge_start"] - onset <= 0.4
        assert any(event["type"] == "stop_playback" and event["discarded_audio_bytes"] for event in run.events)
        assert pcm(1001) in run.caller_audio_pcm and pcm(1002) in run.caller_audio_pcm
        interruption = next(event for event in run.events if event["type"] == "directed_interruption")
        assert interruption["item_id"] == target_id
        assert interruption["target_overlap_seconds"] > 0


@pytest.mark.parametrize("cut_farewell", [False, True])
async def test_directed_readback_waits_past_a_filler_and_accepts_only_a_drained_natural_end(monkeypatch, cut_farewell):
    monkeypatch.setattr(bridge, "QUIET_S", 0.2)
    monkeypatch.setattr(bridge, "VAD_SETTLE_S", 0.0)
    monkeypatch.setattr(bridge, "TRAILING_SILENCE_S", 0.04)
    monkeypatch.setattr(bridge, "RESPONSE_TIMEOUT", 2.0)
    pcm = lambda sample: sample.to_bytes(2, "little") * (bridge.FRAME_BYTES // 2)
    assistant = Socket([{"type": "session.started"}, {**web_call.audio_frame(pcm(300)), "item_id": "greeting"}])
    actor = Socket([])
    connect_pair(monkeypatch, assistant, actor)
    prepared = []
    positions = []
    jobs = []

    def respond(message):
        if message["type"] != "response.create":
            return
        prepared.append(len(prepared) + 1)
        response_id = f"resp_{len(prepared)}"
        actor.incoming.put_nowait({"type": "response.created", "response": {"id": response_id}})
        actor.incoming.put_nowait(
            {
                "type": "response.output_audio.delta",
                "response_id": response_id,
                "item_id": f"item_{len(prepared)}",
                "delta": base64.b64encode(pcm(1000 + len(prepared))).decode(),
            }
        )
        actor.incoming.put_nowait({"type": "response.done", "response": {"id": response_id, "status": "completed"}})

    async def answer():
        assistant.incoming.put_nowait({**web_call.audio_frame(pcm(400)), "item_id": "filler", "injected": True})
        await asyncio.sleep(0.35)
        assistant.incoming.put_nowait({**web_call.audio_frame(pcm(500) * 2), "item_id": "readback", "injected": True})
        assistant.incoming.put_nowait(
            {
                "type": "transcript",
                "speaker": "assistant",
                "text": "Перезвонить завтра в три, всё верно?",
                "sequence": 2,
            }
        )

    async def end():
        assistant.incoming.put_nowait({**web_call.audio_frame(pcm(600) * 2), "item_id": "farewell"})
        await asyncio.sleep(0.05 if cut_farewell else 0.12)
        if cut_farewell:
            assistant.incoming.put_nowait({"type": "stop_playback"})
        assistant.incoming.put_nowait({"type": "call_ended", "reason": "assistant_request"})
        assistant.incoming.put_nowait(None)

    def received(message):
        if message["type"] == "playback_position":
            positions.append(message)
        if message["type"] != "audio":
            return
        audio = base64.b64decode(message["audio"])
        if audio == pcm(1001):
            jobs.append(asyncio.create_task(answer()))
        elif audio == pcm(1002):
            assert any(position["item_id"] == "readback" and not position["stopped"] for position in positions)
            jobs.append(asyncio.create_task(end()))

    actor.on_send = respond
    assistant.on_send = received
    try:
        run = await bridge.bridge_run(
            {"Authorization": "Bearer fixture-token"},
            "assistant",
            "Read only the cue",
            REALTIME,
            [bridge.Ask("request", r"Перезвонить .+верно\?"), bridge.Ask("goodbye", ""), bridge.WaitForEnd()],
            False,
            None,
        )
    finally:
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
    assert prepared == [1, 2]
    assert bool(run.error) is cut_farewell, run.error
    assert run.conv.end_reason == "assistant_request"


def frames(pcm):
    return [
        pcm[offset : offset + bridge.FRAME_BYTES].ljust(bridge.FRAME_BYTES, b"\x00")
        for offset in range(0, len(pcm), bridge.FRAME_BYTES)
    ]


@pytest.mark.parametrize("producer", ["bridge", "recorder"])
async def test_assistant_frame_evidence_retains_mixed_item_pcm_and_excludes_padding(monkeypatch, producer):
    half = bridge.FRAME_BYTES // 2
    later = b"\xe8\x03" * (bridge.FRAME_BYTES // 2)
    interrupted = b"\xff\x06" * 960
    stop = {"type": "stop_playback"} if producer == "bridge" else {"type": "user_speaking", "speaking": True}
    original_observation = web_call.observed_frame
    arrival = None

    def observed(frame):
        nonlocal arrival
        event = original_observation(frame)
        if frame.get("type") == "audio" and frame.get("item_id") == "interrupted":
            arrival = event["at"]
        elif arrival is not None:
            event["at"] = max(event["at"], arrival + 0.01)
        return event

    monkeypatch.setattr(web_call, "observed_frame", observed)
    assistant = Socket(
        [
            {"type": "session.started"},
            {**web_call.audio_frame(interrupted), "item_id": "interrupted"},
            stop,
            {**web_call.audio_frame(bytes(half)), "item_id": "target", "injected": True},
            {**web_call.audio_frame(later), "item_id": "later"},
        ]
    )
    if producer == "bridge":
        actor = Socket([])
        heard = []

        def receive(message):
            if message["type"] == "input_audio_buffer.append":
                heard.append(base64.b64decode(message["audio"]))
                if len(heard) == 3:
                    assistant.incoming.put_nowait({"type": "call_ended", "reason": "assistant_request"})

        actor.on_send = receive
        connect_pair(monkeypatch, assistant, actor)
        run = await asyncio.wait_for(
            bridge.bridge_run(
                {"Authorization": "Bearer fixture-token"}, "assistant", "fixture", REALTIME, [], False, None
            ),
            2,
        )
    else:
        monkeypatch.setattr(web_call.websockets, "connect", lambda *_args, **_kwargs: assistant)
        run = bridge.BridgeRun()
        async with bridge.recorded_web_call("token", "assistant", run, 1, "http://localhost") as call:
            assert await call.wait_until(lambda _: len(run.audio_frames) >= 3, 1)
    assert run.error is None
    played = [frame for frame in run.audio_frames if frame["direction"] == "assistant" and frame["item_spans"]]
    assert len(played) == 2
    mixed, tail = played
    assert mixed["item_id"] is None and mixed["injected"] is None
    assert mixed["rms"] > bridge.AUDIBLE_RMS
    assert mixed["item_spans"] == [
        {"item_id": "target", "offset_bytes": 0, "bytes": half, "rms": 0.0, "injected": True},
        {"item_id": "later", "offset_bytes": half, "bytes": half, "rms": 1000.0, "injected": False},
    ]
    assert tail["item_id"] == "later" and tail["injected"] is False
    assert tail["item_spans"] == [
        {"item_id": "later", "offset_bytes": 0, "bytes": half, "rms": 1000.0, "injected": False}
    ]
    for frame in played:
        for span in frame["item_spans"]:
            offset = frame["recording_offset_bytes"] + span["offset_bytes"]
            pcm = run.assistant_audio_pcm[offset : offset + span["bytes"]]
            assert pcm == (bytes(half) if span["item_id"] == "target" else later[:half])
            assert bridge.pcm16_rms(pcm) == span["rms"]
    start = round((arrival - run.marks["recording_started"]) * bridge.PCM_RATE) * 2
    assert run.assistant_playback_pcm[start : start + 480] == interrupted[:480]
    assert interrupted[:482] not in run.assistant_playback_pcm
    assert interrupted[:480] not in run.assistant_audio_pcm
    assert later[:half] in run.assistant_playback_pcm
    assert any(not frame["item_spans"] for frame in run.audio_frames if frame["direction"] == "assistant")


@pytest.mark.parametrize("stop", [{"type": "stop_playback"}, {"type": "user_speaking", "speaking": True}])
def test_listening_export_preserves_media_gaps_and_truncates_interrupted_audio(tmp_path, stop):
    run = bridge.BridgeRun(marks={"recording_started": 0.0})
    tone = b"\x80\x01" * 960
    tail = b"\x00\x80" * 240
    run.events = [
        {"type": "audio", "at": 0.0, "bytes": len(tone) * 3},
        {**stop, "at": 0.02},
        {"type": "audio", "at": 0.2, "bytes": len(tail)},
        {"type": "call_ended", "at": 0.2475},
        {"type": "playback_drained", "at": 0.25, "complete": True},
    ]
    run.termination = {"type": "call_ended"}
    for event, pcm in zip(run.events[:3], (tone * 3, b"", tail), strict=True):
        frame = {**event, "audio": base64.b64encode(pcm).decode()}
        run.observe_playback(frame, event)
        if event["at"] == 0:
            run.observe_playback({"type": "user_speaking", "speaking": False}, {"at": 0.01})
    raw = bytearray()
    for at, frame, used in [(0.045, bytes(len(tone)), 0), (0.212, tail, len(tail))]:
        offset = bridge.record_pcm(raw, frame, at)
        run.audio_frames.append(
            {
                "at": at,
                "bytes": len(frame),
                "direction": "assistant",
                "recording_offset_bytes": offset,
                "item_spans": [{"offset_bytes": 0, "bytes": used}],
            }
        )
    run.assistant_audio_pcm = bytes(raw)
    caller = bytearray()
    for at, offset_in_clip in [(0.10, 0), (0.143, len(tone)), (0.245, 0)]:
        offset = bridge.record_pcm(caller, tone, at)
        run.audio_frames.append(
            {
                "at": at,
                "bytes": len(tone),
                "direction": "caller",
                "recording_offset_bytes": offset,
                "clip_offset_bytes": offset_in_clip,
            }
        )
    run.caller_audio_pcm = bytes(caller)
    bridge.save_bridge_run(run, tmp_path / "sample", {})

    def read(name):
        with wave.open(str(tmp_path / "sample" / name)) as track:
            return track.readframes(track.getnframes())

    assert read("assistant.wav") == raw
    assert read("caller.wav") == caller
    rendered = read("listening.wav")
    assert rendered[:960] == tone[:960]
    assert rendered[960:4800] == bytes(3840)
    assert rendered[4800:8640] == tone * 2
    assert rendered[8640:9600] == bytes(960)
    assert rendered[9600:10080] == tail
    assert not any(rendered[10080:11760])
    assert rendered[11760:] == tone[:120] + bytes(120)
    run.termination = {"type": "server_end", "at": 0.142}
    drained = run.events.pop()
    live = bridge.listening_pcm(run)
    assert live[4800:] == tone + bytes(96)
    run.termination["type"] = "caller_hang_up"
    assert bridge.listening_pcm(run) == live
    for late_event in (
        {"type": "server_end", "reason": "provider_closed"},
        {"type": "end_send_failure"},
        {"type": "settlement_timeout"},
    ):
        run.events.append(late_event)
        assert not bridge.listening_pcm(run)
        run.events.pop()
    run.termination["type"] = "server_error"
    assert not bridge.listening_pcm(run)
    run.termination = None
    run.events.append(drained)
    assert not bridge.listening_pcm(run)
    for terminal_type in ("call_ended", "server_end"):
        for reason in ("reconnect_failed", "provider_closed"):
            run.termination = {"type": terminal_type, "reason": reason, "at": 0.2475}
            assert not bridge.listening_pcm(run)
    run.termination = {"type": "call_ended"}
    run.events[-1]["complete"] = False
    bridge.save_bridge_run(run, tmp_path / "partial", {})
    assert (tmp_path / "partial" / "assistant.wav").is_file()
    assert not (tmp_path / "partial" / "listening.wav").exists()


async def test_recorded_web_call_drains_streamed_tail_even_after_terminal_frame(monkeypatch):
    socket = Socket([{"type": "session.started"}])
    monkeypatch.setattr(web_call.websockets, "connect", lambda *_args, **_kwargs: socket)
    run = bridge.BridgeRun()
    first = b"\x01\x02" * (bridge.FRAME_BYTES // 2)
    tail = b"\x03\x04" * 240
    existing = asyncio.all_tasks()
    async with bridge.recorded_web_call("token", "assistant", run, 1, "http://localhost") as call:
        assert await call.wait_started(1)
        socket.incoming.put_nowait(web_call.audio_frame(first))
        await socket.incoming.join()
        assert await call.wait_until(lambda _: bool(run.audio_frames), 1)
        socket.incoming.put_nowait(web_call.audio_frame(tail))
        socket.incoming.put_nowait({"type": "call_ended", "compensations": {}})
        assert await call.wait_until(lambda current: current.ended, 1)
    heard = b"".join(
        run.assistant_audio_pcm[row["recording_offset_bytes"] : row["recording_offset_bytes"] + row["bytes"]]
        for row in run.audio_frames
        if row["direction"] == "assistant" and row["rms"]
    )
    assert heard == first + tail.ljust(bridge.FRAME_BYTES, b"\0")
    assert run.termination["type"] == "call_ended"
    assert run.error is None
    assert run.events[-1]["complete"] is True
    assert not asyncio.all_tasks() - existing


@pytest.mark.parametrize("signal", [{"type": "stop_playback"}, {"type": "user_speaking", "speaking": True}])
async def test_recorder_does_not_recover_audio_discarded_by_interruption(monkeypatch, signal):
    socket = Socket([{"type": "session.started"}])
    monkeypatch.setattr(web_call.websockets, "connect", lambda *_args, **_kwargs: socket)
    run = bridge.BridgeRun()
    pcm = b"\x01\x02" * bridge.FRAME_BYTES * 4
    async with bridge.recorded_web_call("token", "assistant", run, 1, "http://localhost") as call:
        assert await call.wait_started(1)
        socket.incoming.put_nowait(web_call.audio_frame(pcm))
        assert await call.wait_until(lambda _: any(row["rms"] for row in run.audio_frames), 1)
        socket.incoming.put_nowait(signal)
        await socket.incoming.join()
    discarded = next(event["bytes"] for event in run.events if event["type"] == "playback_discarded")
    heard = sum(row["bytes"] for row in run.audio_frames if row["rms"])
    assert discarded > 0 and heard > 0 and discarded + heard == len(pcm)
    assert run.events[-1]["complete"] is True
    assert run.error is None


@pytest.mark.parametrize("broken", [False, True], ids=["stalled", "failed"])
async def test_recorder_failure_is_bounded_and_retains_incomplete_evidence(monkeypatch, broken):
    socket = Socket([{"type": "session.started"}])
    monkeypatch.setattr(web_call.websockets, "connect", lambda *_args, **_kwargs: socket)

    def frame(self, now):
        if broken:
            raise RuntimeError("recorder failed")
        return bytes(bridge.FRAME_BYTES)

    monkeypatch.setattr(AudioBuffer, "frame", frame)
    run = bridge.BridgeRun()
    existing = asyncio.all_tasks()
    async with asyncio.timeout(1):
        async with bridge.recorded_web_call("token", "assistant", run, 0.05, "http://localhost"):
            socket.incoming.put_nowait(web_call.audio_frame(b"\x01\x02" * 240))
            await socket.incoming.join()
    assert run.error == (
        "recorded playback failed: RuntimeError" if broken else "recorded playback did not drain within QA budget"
    )
    assert run.events[-1]["complete"] is False
    assert run.events[-1]["bytes"] == 480
    assert not asyncio.all_tasks() - existing


SILENCE = [b"\x00" * bridge.FRAME_BYTES] * int(bridge.TRAILING_SILENCE_S * 1000 / bridge.FRAME_MS)


@pytest.mark.parametrize("caller", [GEMINI, REALTIME], ids=["gemini", "realtime"])
async def test_delayed_caller_handshake_preserves_the_first_greeting(monkeypatch, caller):
    handshake_started = asyncio.Event()
    release_handshake = asyncio.Event()
    entered, closed, actor_input = [], [], []
    pcm = b"\x01\x02" * (bridge.FRAME_BYTES // 2)
    greeting = "Салон «Аквамарин», здравствуйте!"
    expected = caller.input_frame(pcm)

    class TrackedSocket(Socket):
        async def __aenter__(self):
            if self is actor:
                handshake_started.set()
                await release_handshake.wait()
            entered.append(self)
            return self

        async def __aexit__(self, *_args):
            closed.append(self)
            return False

    assistant = TrackedSocket(
        [
            {"type": "session.started"},
            web_call.audio_frame(pcm),
            {"type": "transcript", "speaker": "assistant", "text": greeting},
        ]
    )
    actor = TrackedSocket([])

    def receive(message):
        if "realtimeInput" in message or message.get("type") == "input_audio_buffer.append":
            actor_input.append(message)
            assistant.incoming.put_nowait({"type": "call_ended", "reason": "assistant_request"})

    actor.on_send = receive
    connect_pair(monkeypatch, assistant, actor)
    monkeypatch.setattr(bridge, "wait_quiet", AsyncMock(return_value=True))
    existing = asyncio.all_tasks()
    running = asyncio.create_task(
        bridge.bridge_run({"Authorization": "Bearer test"}, "test", "unchanged goal", caller, [], False, None)
    )
    try:
        await asyncio.wait_for(handshake_started.wait(), 1)
        if assistant in entered:
            await asyncio.wait_for(assistant.incoming.join(), 1)
        release_handshake.set()
        run = await asyncio.wait_for(running, 1)
    finally:
        release_handshake.set()
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)

    assert actor_input == [expected]
    assert run.conv.audio_bytes == len(pcm)
    assert run.conv.assistant_text == greeting
    assert run.conv.dialogue == f"assistant: {greeting}"
    heard = b"".join(
        run.assistant_audio_pcm[row["recording_offset_bytes"] : row["recording_offset_bytes"] + row["bytes"]]
        for row in run.audio_frames
        if row["direction"] == "assistant" and row["rms"]
    )
    assert heard == pcm
    assert run.error is None
    assert run.termination["reason"] == "assistant_request"
    assert run.conv.end_reason == "assistant_request"
    assert run.conv.tools == []
    assert closed == list(reversed(entered))
    assert asyncio.all_tasks() == existing


@pytest.mark.parametrize("failed_leg", ["caller", "assistant"])
async def test_bridge_handshake_failure_closes_only_entered_sockets(monkeypatch, failed_leg):
    entered, closed = [], []

    class FailedHandshake(Socket):
        async def __aenter__(self):
            if self is (actor if failed_leg == "caller" else assistant):
                raise ConnectionError(f"{failed_leg} handshake failed")
            entered.append(self)
            return self

        async def __aexit__(self, *_args):
            closed.append(self)
            return False

    assistant, actor = FailedHandshake([]), FailedHandshake([])
    connect_pair(monkeypatch, assistant, actor)
    existing = asyncio.all_tasks()
    run = await bridge.bridge_run({"Authorization": "Bearer test"}, "test", "unchanged goal", GEMINI, [], False, None)

    assert run.error == f"ConnectionError: {failed_leg} handshake failed"
    assert run.termination["type"] == "bridge_failure"
    assert entered == ([] if failed_leg == "caller" else [actor])
    assert closed == list(reversed(entered))
    assert run.conv.audio_bytes == 0
    assert asyncio.all_tasks() == existing


async def bridge_audio(monkeypatch, messages, telephony, expected, after_first_audio):
    assistant = Socket([{"type": "audio", "audio": base64.b64encode(b"greeting").decode()}])
    gemini = Socket(messages)
    forwarded = []
    degraded = []
    ticks = 0
    real_sleep = asyncio.sleep

    async def fast_sleep(_seconds):
        nonlocal ticks
        ticks += 1
        if ticks == 400:
            assistant.incoming.put_nowait({"type": "call_ended"})
        await real_sleep(0)

    async def greeting_finished(*_args):
        await gemini.incoming.join()

    def receive_audio(message):
        if message.get("type") != "audio":
            return
        forwarded.append(base64.b64decode(message["audio"]))
        if len(forwarded) == 1:
            for response in after_first_audio:
                gemini.incoming.put_nowait(response)
        if len(forwarded) == len(expected):
            assistant.incoming.put_nowait({"type": "call_ended"})

    def degrade(pcm, snr_db):
        degraded.append((pcm, snr_db))
        return pcm

    assistant.on_send = receive_audio
    connect_pair(monkeypatch, assistant, gemini)
    monkeypatch.setattr(bridge, "telephony_degrade", degrade)
    monkeypatch.setattr(bridge, "wait_quiet", greeting_finished)
    patch_sleep(monkeypatch, fast_sleep)

    run = await asyncio.wait_for(
        bridge.bridge_run({"Authorization": "Bearer test"}, "test", "test", GEMINI, [], telephony, 12), 2
    )
    assert run.caller_model == "test"

    assert run.error is None
    assert "caller: Завтра после обеда" in run.conv.dialogue
    assert forwarded == expected
    recorded = [frame for frame in run.audio_frames if frame["direction"] == "caller"]
    assert len(recorded) == len(expected)
    assert [
        run.caller_audio_pcm[frame["recording_offset_bytes"] : frame["recording_offset_bytes"] + frame["bytes"]]
        for frame in recorded
    ] == expected
    return degraded


@pytest.mark.parametrize("telephony", [False, True], ids=["web", "telephony"])
@pytest.mark.parametrize(
    "size", [80, bridge.FRAME_BYTES, bridge.FRAME_BYTES * 2 + 80], ids=["partial", "full", "several"]
)
def test_a_turn_completed_before_the_greeting_drains_with_trailing_silence(monkeypatch, telephony, size):
    pcm = b"\x01\x02" * (size // 2)
    degraded = asyncio.run(bridge_audio(monkeypatch, [audio_message(pcm, True)], telephony, frames(pcm) + SILENCE, []))
    assert degraded == ([(pcm, 12)] if telephony else [])


@pytest.mark.parametrize("telephony", [False, True], ids=["web", "telephony"])
@pytest.mark.parametrize("second_arrival", ["before_drain", "during_drain"])
def test_each_queued_turn_keeps_its_audio_and_trailing_silence(monkeypatch, telephony, second_arrival):
    first = b"\x01\x02" * (bridge.FRAME_BYTES + 40)
    second = b"\x03\x04" * (bridge.FRAME_BYTES // 2 + 40)
    messages = [audio_message(first, True)]
    following = [audio_message(second, True)]
    if second_arrival == "before_drain":
        messages += following
        following = []
    degraded = asyncio.run(
        bridge_audio(monkeypatch, messages, telephony, frames(first) + SILENCE + frames(second) + SILENCE, following)
    )
    assert degraded == ([(first, 12), (second, 12)] if telephony else [])


def test_web_audio_streams_before_completion_and_reassembles_split_frames(monkeypatch):
    first = b"\x01\x02" * (bridge.FRAME_BYTES // 2 + 40)
    rest = b"\x03\x04" * (bridge.FRAME_BYTES // 2)
    degraded = asyncio.run(
        bridge_audio(
            monkeypatch,
            [audio_message(first, False)],
            False,
            frames(first + rest) + SILENCE,
            [audio_message(rest, True)],
        )
    )
    assert degraded == []


@pytest.mark.parametrize("telephony", [False, True], ids=["web", "telephony"])
def test_split_audio_and_a_separate_completion_stay_one_turn(monkeypatch, telephony):
    pcm = b"\x01\x02" * (bridge.FRAME_BYTES + 40)
    messages = [
        audio_message(pcm[:80], False),
        audio_message(pcm[80 : bridge.FRAME_BYTES], False),
        audio_message(pcm[bridge.FRAME_BYTES :], False),
        {"serverContent": {"turnComplete": True}},
    ]
    degraded = asyncio.run(bridge_audio(monkeypatch, messages, telephony, frames(pcm) + SILENCE, []))
    assert degraded == ([(pcm, 12)] if telephony else [])


@pytest.mark.parametrize("telephony", [False, True], ids=["web", "telephony"])
def test_an_empty_completion_does_not_add_silence_to_the_next_turn(monkeypatch, telephony):
    pcm = b"\x01\x02" * 40
    messages = [{"serverContent": {"turnComplete": True}}, audio_message(pcm, True)]
    degraded = asyncio.run(bridge_audio(monkeypatch, messages, telephony, frames(pcm) + SILENCE, []))
    assert degraded == ([(pcm, 12)] if telephony else [])


@pytest.mark.parametrize("telephony", [False, True], ids=["web", "telephony"])
def test_interrupted_caller_keeps_sending_microphone_silence(monkeypatch, telephony):
    pcm = b"\x01\x02" * (bridge.FRAME_BYTES * 2)
    boundary = [
        {"serverContent": {"interrupted": True}},
        {"serverContent": {"turnComplete": True}},
    ]
    asyncio.run(
        bridge_audio(
            monkeypatch,
            [audio_message(pcm, True)],
            telephony,
            frames(pcm)[:1] + [bytes(bridge.FRAME_BYTES)] * 4,
            boundary,
        )
    )


@pytest.mark.parametrize("telephony", [False, True], ids=["web", "telephony"])
@pytest.mark.parametrize("phase", ["before_drain", "during_drain"])
@pytest.mark.parametrize("interrupted", [False, True], ids=["completed_control", "interrupted"])
async def test_gemini_interruption_discards_only_cancelled_unsent_audio(monkeypatch, telephony, phase, interrupted):
    earlier = b"\x01\x02" * bridge.FRAME_BYTES
    cancelled = b"\x03\x04" * (bridge.FRAME_BYTES * 2 + 40)
    following = b"\x05\x06" * (bridge.FRAME_BYTES + 40)
    boundary = [
        {"serverContent": {"interrupted": True} if interrupted else {"generationComplete": True}},
        {"serverContent": {"turnComplete": True}},
        audio_message(following, True),
    ]
    messages = (
        [audio_message(earlier, True), audio_message(cancelled, False), *boundary]
        if phase == "before_drain"
        else [audio_message(cancelled, True)]
    )
    assistant = Socket([web_call.audio_frame(b"greeting")])
    gemini = Socket(messages)
    sent, degraded = [], []
    boundary_admitted = False
    hangup_requested = False
    real_sleep = asyncio.sleep

    async def fast_sleep(_seconds):
        await real_sleep(0)

    async def quiet(*_args):
        await gemini.incoming.join()
        return True

    async def receive(message):
        nonlocal boundary_admitted, hangup_requested
        if message.get("type") != "audio":
            return
        pcm = base64.b64decode(message["audio"])
        sent.append(pcm)
        if phase == "during_drain" and not boundary_admitted:
            boundary_admitted = True
            for event in boundary:
                gemini.incoming.put_nowait(event)
            await gemini.incoming.join()
        if pcm == following[: bridge.FRAME_BYTES] and not hangup_requested:
            hangup_requested = True
            gemini.incoming.put_nowait(
                {"toolCall": {"functionCalls": [{"id": "after-following", "name": "hang_up", "args": {}}]}}
            )

    def degrade(pcm, snr_db):
        degraded.append((pcm, snr_db))
        return pcm

    assistant.on_send = receive
    connect_pair(monkeypatch, assistant, gemini)
    monkeypatch.setattr(bridge, "wait_quiet", quiet)
    monkeypatch.setattr(bridge, "telephony_degrade", degrade)
    patch_sleep(monkeypatch, fast_sleep)
    existing = asyncio.all_tasks()
    run = await asyncio.wait_for(
        bridge.bridge_run({"Authorization": "Bearer test"}, "test", "unchanged goal", GEMINI, [], telephony, 12),
        2,
    )

    expected = frames(earlier) + SILENCE if phase == "before_drain" and not interrupted else []
    if not interrupted:
        expected += frames(cancelled) + SILENCE
    elif phase == "during_drain":
        expected += frames(cancelled)[:1]
    expected += frames(following) + SILENCE
    assert sent == expected
    recorded = [frame for frame in run.audio_frames if frame["direction"] == "caller"]
    assert [
        run.caller_audio_pcm[frame["recording_offset_bytes"] : frame["recording_offset_bytes"] + frame["bytes"]]
        for frame in recorded
    ] == expected
    assert (following, 12) in degraded if telephony else not degraded
    assert boundary_admitted == (phase == "during_drain")
    assert hangup_requested
    assert run.error is None
    assert run.termination["type"] == "caller_hang_up"
    assert asyncio.all_tasks() == existing


async def observed_bridge(monkeypatch, assistant_messages, gemini_messages, on_send):
    assistant = Socket([{"type": "audio", "audio": base64.b64encode(b"greeting").decode()}, *assistant_messages])
    gemini = Socket(gemini_messages)
    sent = []
    real_sleep = asyncio.sleep

    async def fast_sleep(_seconds):
        await real_sleep(0)

    async def quiet(*_args):
        await real_sleep(0)
        return True

    async def observe_send(message):
        sent.append(message)
        result = on_send(message, gemini)
        if inspect.isawaitable(result):
            await result

    assistant.on_send = observe_send
    connect_pair(monkeypatch, assistant, gemini)
    monkeypatch.setattr(bridge, "wait_quiet", quiet)
    patch_sleep(monkeypatch, fast_sleep)
    run = await asyncio.wait_for(
        bridge.bridge_run({"Authorization": "Bearer test"}, "test", "unchanged goal", GEMINI, [], False, None),
        2,
    )
    assert not any(
        task.get_name() in {"assistant_receiver", "caller_receiver", "caller_keepalive", "caller_drain"}
        for task in asyncio.all_tasks()
    )
    return run, sent


def test_termination_source_and_pending_audio_are_observed_not_inferred(monkeypatch):
    hangup = {"toolCall": {"functionCalls": [{"id": "hangup-1", "name": "hang_up", "args": {}}]}}
    variants = [
        ([], [audio_message(b"\x01\x02" * 20, True), hangup], "caller_hang_up", None),
        ([{"type": "call_ended", "reason": "assistant_request"}], [], "server_end", None),
        ([{"type": "error", "message": "assistant failed"}], [], "server_error", "assistant failed"),
        ([], [None], "task_closed", "caller_receiver"),
        ([], [RuntimeError("caller transport failed")], "task_failure", "caller transport failed"),
    ]
    for assistant, gemini, kind, error in variants:
        with monkeypatch.context() as patch:
            run, sent = asyncio.run(observed_bridge(patch, assistant, gemini, lambda *_args: None))
        assert run.termination["type"] == kind
        assert any(event is run.termination for event in run.events)
        assert (run.error is None) == (error is None)
        if error:
            assert error in run.error
        if kind == "caller_hang_up":
            assert run.termination["call"]["id"] == "hangup-1"
            assert run.termination["queued_audio_chunks"] == 0
            assert run.termination["buffered_audio_bytes"] == 0
        if kind == "server_end":
            assert run.termination["reason"] == "assistant_request"
        if kind == "task_closed":
            assert run.termination["close_code"] == 1000
        assert {"type": "end"} in sent


def test_bridge_retains_typed_tool_outcomes_without_treating_selection_as_execution(monkeypatch):
    receipt = {
        "type": "tool_call",
        "name": "mcp_server_search",
        "action_outcome": {
            "assistant_id": "specialist",
            "assistant_name": "Специалист",
            "tool_name": "mcp_server_search",
            "outcome": "blocked",
            "summary": "Тестовый звонок",
        },
    }
    run, _ = asyncio.run(
        observed_bridge(
            monkeypatch,
            [receipt, {"type": "call_ended", "reason": "assistant_request"}],
            [],
            lambda *_: None,
        )
    )
    assert receipt["name"] in run.conv.tools
    outcomes = [event["action_outcome"] for event in run.events if event.get("action_outcome")]
    assert outcomes == [receipt["action_outcome"]]


def test_late_sequence_amendment_updates_its_original_row_but_keeps_raw_claims(monkeypatch):
    messages = [
        {"type": "transcript", "speaker": "assistant", "sequence": 4, "text": "Старая цена"},
        {"type": "transcript", "speaker": "user", "sequence": 5, "text": "Вопрос клиента"},
        {"type": "transcript", "speaker": "assistant", "sequence": 6, "text": "Новый ответ"},
        {
            "type": "transcript",
            "speaker": "assistant",
            "sequence": 4,
            "replaces_open_turn": True,
            "text": "Исправленная цена",
        },
        {"type": "call_ended", "reason": "assistant_request"},
    ]
    run, _ = asyncio.run(observed_bridge(monkeypatch, messages, [], lambda *_args: None))
    assert [event["sequence"] for event in run.transcript_events] == [4, 5, 6, 4]
    assert run.transcript_events[0]["text"] == "Старая цена"
    assert run.conv.dialogue.splitlines() == ["assistant: Исправленная цена", "assistant: Новый ответ"]
    assert run.conv.assistant_text == "Исправленная цена Новый ответ"
    assert run.conv.audio_bytes == len(b"greeting")


def test_drain_failure_and_failure_during_cancellation_are_not_swallowed(monkeypatch):
    async def fail_audio(during_cleanup, message, gemini):
        if message.get("type") != "audio":
            return
        if during_cleanup:
            gemini.incoming.put_nowait({"toolCall": {"functionCalls": [{"id": "done", "name": "hang_up"}]}})
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise RuntimeError("drain failed during cancellation") from None
        raise RuntimeError("drain transport failed")

    for during_cleanup in (False, True):
        with monkeypatch.context() as patch:
            run, _ = asyncio.run(
                observed_bridge(
                    patch,
                    [],
                    [audio_message(b"\x01\x02" * 1000, True)],
                    partial(fail_audio, during_cleanup),
                )
            )
        assert "drain" in run.error
        assert any(event["type"] == "task_failure" and event["task"] == "caller_drain" for event in run.events)
        assert run.termination["type"] == ("caller_hang_up" if during_cleanup else "task_failure")
        assert run.termination["stream_audio_bytes"] > 0
        assert run.caller_audio_pcm == b""


async def test_outgoing_observers_only_record_successful_transport_sends():
    socket = SimpleNamespace(send=AsyncMock(side_effect=[None, RuntimeError("not sent")]))
    call = web_call.WebCall(socket)
    observed = []
    call.send_hooks.append(lambda frame, event: observed.append((frame, event)))
    frame = web_call.audio_frame(b"\x01\x02")

    await call.send(frame)
    with pytest.raises(RuntimeError, match="not sent"):
        await call.send(frame)

    assert len(observed) == 1
    assert observed[0][0] == frame
    assert observed[0][1]["bytes"] == 2
    assert "audio" not in observed[0][1]
    assert observed[0][1]["at"] >= call.started


def test_gemini_input_is_paced_and_cleared_before_unheard_audio_reaches_the_caller(monkeypatch):
    async def run(stop):
        pcm = b"\x10\x10" * bridge.FRAME_BYTES * 10
        assistant = Socket([{"type": "audio", "audio": base64.b64encode(pcm).decode()}])
        gemini = Socket([])
        heard = []

        def receive(message):
            audio = message.get("realtimeInput", {}).get("audio")
            if audio is None:
                return
            frame = base64.b64decode(audio["data"])
            if not heard and bridge.pcm16_rms(frame) <= 1:
                return
            heard.append((time.monotonic(), frame))
            if len(heard) == 1:
                assistant.incoming.put_nowait({"type": "user_speaking", "speaking": False})
            elif len(heard) == 2:
                assistant.incoming.put_nowait(stop)
            elif bridge.pcm16_rms(frame) <= 1:
                assistant.incoming.put_nowait({"type": "call_ended", "reason": "assistant_request"})

        gemini.on_send = receive
        connect_pair(monkeypatch, assistant, gemini)
        monkeypatch.setattr(bridge, "wait_quiet", AsyncMock())
        before = asyncio.all_tasks()
        result = await asyncio.wait_for(
            bridge.bridge_run({"Authorization": "Bearer test"}, "test", "test", GEMINI, [], False, None), 4
        )
        assert result.error is None
        assert len(heard) >= 3
        assert all(len(frame) == bridge.GEMINI_IN_RATE * 2 * bridge.FRAME_MS // 1000 for _, frame in heard)
        assert heard[1][0] - heard[0][0] >= bridge.FRAME_MS / 1000 * 0.75
        assert bridge.pcm16_rms(heard[1][1]) > 1
        assert all(bridge.pcm16_rms(frame) <= 1 for _, frame in heard[2:])
        cleared = next(event for event in result.events if all(event.get(key) == value for key, value in stop.items()))
        assert cleared["discarded_audio_bytes"] == len(pcm) - 2 * bridge.FRAME_BYTES
        played = [frame for frame in result.audio_frames if frame["direction"] == "assistant" and frame["rms"] > 1]
        assert len(played) == 2
        assert (
            b"".join(
                result.assistant_audio_pcm[
                    frame["recording_offset_bytes"] : frame["recording_offset_bytes"] + frame["bytes"]
                ]
                for frame in played
            )
            == pcm[: 2 * bridge.FRAME_BYTES]
        )
        assert not asyncio.all_tasks() - before

    for stop in ({"type": "stop_playback"}, {"type": "user_speaking", "speaking": True}):
        asyncio.run(run(stop))


def test_gemini_usage_is_retained_without_inventing_a_price(monkeypatch):
    usage = {"promptTokenCount": 12, "responseTokenCount": 24, "totalTokenCount": 36}
    run, _ = asyncio.run(
        observed_bridge(
            monkeypatch,
            [],
            [{"usageMetadata": usage}, {"toolCall": {"functionCalls": [{"name": "hang_up"}]}}],
            lambda *_args: None,
        )
    )
    assert run.caller_usage == [usage]
    assert run.caller_usd is None


def test_gemini_retains_non_audio_lifecycle_events_without_payloads(monkeypatch):
    speech = audio_message(b"\x01\x02" * 40, False)
    speech["serverContent"]["modelTurn"]["parts"][0]["inlineData"]["mimeType"] = "audio/pcm;rate=24000"
    speech["serverContent"]["modelTurn"]["parts"].append({"text": "stage metadata", "thought": True})
    usage = {"promptTokenCount": 12, "responseTokenCount": 24, "totalTokenCount": 36}
    messages = [
        speech,
        {"serverContent": {"interrupted": True}},
        {"serverContent": {"turnComplete": True}},
        {"usageMetadata": usage},
        {"toolCall": {"functionCalls": [{"id": "done", "name": "hang_up", "args": {}}]}},
    ]
    expected = [{"setupComplete": {}}, *deepcopy(messages)]
    del expected[1]["serverContent"]["modelTurn"]["parts"][0]["inlineData"]["data"]
    run, _ = asyncio.run(observed_bridge(monkeypatch, [], messages, lambda *_args: None))

    assert [{key: value for key, value in event.items() if key != "at"} for event in run.caller_events] == expected
    assert all(event["at"] >= run.marks["recording_started"] for event in run.caller_events)
    assert run.caller_usage == [usage]
    assert run.error is None


def _callback_capture(monkeypatch):
    monkeypatch.setattr(
        capture,
        "judge_goal",
        AsyncMock(return_value=SimpleNamespace(passed=True, reason="mechanical keeper")),
    )
    transcripts = [
        {
            "type": "transcript",
            "speaker": "assistant",
            "sequence": 2,
            "text": "Перезвон ещё не назначен. Перезвонить в ближайшие минуты на номер восемь, ноль, ноль, ноль, "
            "девять, пять, три, ноль, ноль, девять, восемь, всё верно?",
        },
        {
            "type": "transcript",
            "speaker": "user",
            "sequence": 3,
            "text": "да номер правильный жду звонка в ближайшее время",
        },
        {
            "type": "transcript",
            "speaker": "assistant",
            "sequence": 5,
            "text": "Готово, перезвоним на продиктованный номер в ближайшие минуты.",
        },
        {"type": "transcript", "speaker": "user", "sequence": 6, "text": "спасибо жду до свидания"},
        {
            "type": "transcript",
            "speaker": "assistant",
            "sequence": 7,
            "text": "Спасибо за звонок, всего доброго!",
        },
    ]
    hangup = {
        "type": "caller_hang_up",
        "call": {"name": "hang_up", "args": {}, "id": "fc_7453169344354345265"},
        "at": 3940973.012896625,
        "queued_audio_chunks": 0,
        "buffered_audio_bytes": 0,
        "stream_audio_bytes": 0,
    }
    run = bridge.BridgeRun(
        conv=bridge.ConvResult(
            dialogue="\n".join(f"{event['speaker']}: {event['text']}" for event in transcripts),
            assistant_text=" ".join(event["text"] for event in transcripts if event["speaker"] == "assistant"),
            tools=[],
            notices=["Перезвон на +375009530098 10.09 в 14:39 — в тестовом звонке не создаётся."],
        ),
        termination=hangup,
        events=[
            hangup,
            {"type": "task_cancelled", "task": "caller_drain", "at": 3940973.013246083},
            {"type": "client_end_sent", "at": 3940973.013373333},
            {
                "type": "server_end",
                "reason": "client_end",
                "frame": {"type": "call_ended", "reason": "client_end", "compensations": {"response_owed": 1}},
                "at": 3940973.016014375,
            },
        ],
        transcript_events=transcripts,
    )
    case = next(case for case in capture.CASES if case.name == "phone-plain")
    now = datetime(2026, 9, 10, 14, 33, 38, tzinfo=ZoneInfo("Europe/Moscow"))
    return case, run, now


def test_capture_accepts_callback_with_normal_hangup_and_cleanup(monkeypatch):
    callback_capture = _callback_capture(monkeypatch)
    case, run, now = callback_capture
    for reason in ("client_end", "assistant_request"):
        terminal = run.events[-1]
        terminal["reason"] = terminal["frame"]["reason"] = reason
        terminal["frame"]["compensations"].update(opt_out=0, callback_cancelled=0)
        assert asyncio.run(capture.score_case(case, run, now)) == []
        terminal["frame"]["compensations"] = {}
        assert asyncio.run(capture.score_case(case, run, now)) == []


def test_capture_rejects_abandoned_journeys_after_complete_confirmation(monkeypatch):
    case, successful, now = _callback_capture(monkeypatch)
    for reason in ("assistant_request", "client_end"):
        for source in ("first", "later", "termination_only", "later_clean_terminal", "termination_after_clean"):
            run = deepcopy(successful)
            terminal = run.events[-1]
            terminal["reason"] = terminal["frame"]["reason"] = reason
            terminal["frame"]["compensations"] = {
                "idle_reengage": 1,
                "dead_turn_reprompt": 3,
                "dead_turn_escalated": 2,
                "response_owed_reconnect": 1,
                "session_abandoned": 1,
            }
            run.transcript_events[-1]["text"] = "Извините, связь прерывается. Пожалуйста, перезвоните чуть позже."
            run.conv.assistant_text = " ".join(
                event["text"] for event in run.transcript_events if event["speaker"] == "assistant"
            )
            run.conv.dialogue = "\n".join(f"{event['speaker']}: {event['text']}" for event in run.transcript_events)
            if source in {"first", "termination_only"}:
                run.termination = terminal
                run.events = [terminal, *run.events[:-1]] if source == "first" else []
            elif source in {"later_clean_terminal", "termination_after_clean"}:
                clean_terminal = deepcopy(terminal)
                clean_terminal["frame"]["compensations"] = {}
                if source == "later_clean_terminal":
                    run.events.append(clean_terminal)
                else:
                    run.termination = terminal
                    run.events[-1] = clean_terminal
            before = deepcopy(run)
            assert run.error is None
            assert (
                capture.score_callback_result(
                    run.conv.notices,
                    run.transcript_events,
                    now,
                    case.expect_phone,
                    case.expect_at,
                    case.expect_asap_minutes,
                )
                == []
            )
            assert asyncio.run(capture.score_case(case, run, now)) == ["session abandoned"], (reason, source)
            assert run == before


def test_capture_accepts_recovered_journeys_that_close_normally(monkeypatch):
    phone, successful, now = _callback_capture(monkeypatch)
    dated = next(case for case in capture.CASES if case.name == "time-tomorrow-afternoon")
    for case in (phone, dated):
        for reason in ("assistant_request", "client_end"):
            run = deepcopy(successful)
            terminal = run.events[-1]
            terminal["reason"] = terminal["frame"]["reason"] = reason
            terminal["frame"]["compensations"] = {
                "provider_cancelled_response": 2,
                "endpoint_uncertain": 1,
                "idle_reengage": 1,
                "dead_turn_reprompt": 3,
                "dead_turn_escalated": 2,
                "response_owed_reconnect": 1,
                "session_abandoned": 0,
            }
            run.transcript_events[-2]["sequence"] = 8
            run.transcript_events[-1]["sequence"] = 9
            run.transcript_events[3:3] = [
                {
                    "type": "transcript",
                    "speaker": "assistant",
                    "sequence": 6,
                    "text": "Вы ещё на связи? Я вас слушаю.",
                },
                {"type": "transcript", "speaker": "user", "sequence": 7, "text": "Да, я на линии, жду"},
            ]
            run.transcript_events[-1]["text"] = "Спасибо за звонок, всего доброго!"
            if case is dated:
                run.conv.notices = ["Перезвон 11.09 в 15:00 — в тестовом звонке не создаётся."]
                run.transcript_events[2]["text"] = "Готово, перезвоним вам завтра в 15:00."
            run.conv.assistant_text = " ".join(
                event["text"] for event in run.transcript_events if event["speaker"] == "assistant"
            )
            run.conv.dialogue = "\n".join(f"{event['speaker']}: {event['text']}" for event in run.transcript_events)
            before = deepcopy(run)
            assert asyncio.run(capture.score_case(case, run, now)) == [], (case.name, reason)
            assert run == before


def test_capture_fault_expectations_require_the_fault_and_keep_confirmation_and_receipt_guards(monkeypatch):
    case, run, now = _callback_capture(monkeypatch)
    fault = replace(case, expect_end_reasons=("reconnect_failed",), expect_session_abandoned=True)
    terminal = run.events[-1]["frame"]
    terminal["reason"] = "reconnect_failed"
    terminal["compensations"] = {"session_abandoned": 1}
    assert asyncio.run(capture.score_case(case, run, now)) == ["call ended: reconnect_failed", "session abandoned"]
    assert asyncio.run(capture.score_case(fault, run, now)) == []
    terminal["compensations"] = {"response_owed_reconnect": 1}
    assert asyncio.run(capture.score_case(fault, run, now)) == ["expected session abandonment was not observed"]
    terminal["compensations"] = {"session_abandoned": 1}
    for action in ("opt_out", "callback_cancelled"):
        terminal["compensations"][action] = 1
        assert asyncio.run(capture.score_case(fault, run, now)) == [f"unexpected action: {action}"]
        del terminal["compensations"][action]
    run.transcript_events.append({**run.transcript_events[2], "text": "готово", "interrupted": True})
    assert asyncio.run(capture.score_case(fault, run, now)) == ["callback confirmation was not heard completely"]
    run.conv.notices = []
    assert asyncio.run(capture.score_case(fault, run, now)) == ["no callback was scheduled (notices=[])"]


def test_capture_requires_a_complete_callback_confirmation_after_transcript_revisions(monkeypatch):
    case, successful, now = _callback_capture(monkeypatch)
    for failure in ("missing", "interrupted", "late_revision", "promise"):
        run = deepcopy(successful)
        confirmation = run.transcript_events[2]
        if failure == "missing":
            run.transcript_events.remove(confirmation)
        elif failure == "interrupted":
            confirmation["interrupted"] = True
        elif failure == "late_revision":
            run.transcript_events.append({**confirmation, "text": "готовы", "interrupted": True})
        else:
            confirmation["text"] = "Я передала ваш номер для перезвона — платформа сообщит о результате"
        assert asyncio.run(capture.score_case(case, run, now)) == ["callback confirmation was not heard completely"], (
            failure
        )
    run = deepcopy(successful)
    confirmation = run.transcript_events[2]
    confirmation["text"] = ""
    run.transcript_events.append({**confirmation, "text": successful.transcript_events[2]["text"]})
    assert asyncio.run(capture.score_case(case, run, now)) == []


@pytest.mark.parametrize(
    "before,after,reason",
    [
        (
            [("assistant", "Конечно, перезвоним. Назовите, пожалуйста, номер.")],
            [],
            "premature callback assurance before verified terms and consent",
        ),
        (
            [
                (
                    "assistant",
                    "Проверю номер: восемь-ноль-ноль-ноль, девятьсот пятьдесят три, ноль-ноль, девяносто восемь. "
                    "Всё верно?",
                ),
                ("user", "Да, всё верно."),
            ],
            [],
            "unrequested number-only confirmation before the full callback readback",
        ),
        (
            [],
            [("assistant", "Я передала информацию, вам перезвонят как можно скорее.")],
            "unsupported notification claim after the callback confirmation",
        ),
    ],
    ids=["premature-assurance", "redundant-readback", "unsupported-notification"],
)
def test_callback_narration_failure_survives_successful_receipt_confirmation_and_closure(
    monkeypatch,
    before,
    after,
    reason,
):
    case, run, now = _callback_capture(monkeypatch)
    assert case.judge_goal is None
    rows = [("user", "Перезвоните на другой номер как можно скорее.")]
    rows.extend(before)
    rows.extend((event["speaker"], event["text"]) for event in run.transcript_events)
    rows.extend(after)
    run.transcript_events = [
        {"type": "transcript", "speaker": speaker, "text": text, "sequence": index}
        for index, (speaker, text) in enumerate(rows)
    ]
    run.conv.dialogue = "assistant: Готово, перезвоним."
    judge = AsyncMock(return_value=SimpleNamespace(passed=False, reason=reason))
    monkeypatch.setattr(capture, "judge_goal", judge)

    assert (
        capture.score_callback_result(
            run.conv.notices,
            run.transcript_events,
            now,
            case.expect_phone,
            case.expect_at,
            case.expect_asap_minutes,
        )
        == []
    )
    assert asyncio.run(capture.score_case(case, run, now)) == [f"narration: {reason}"]
    judge.assert_awaited_once()
    _, dialogue = judge.await_args.args
    assert all(text in dialogue for _, text in rows)
    assert run.conv.notices[0] in dialogue


@pytest.mark.parametrize(
    "context", ["canonical", "requested-readback-repeat", "requested-repeat", "quoted", "capability"]
)
def test_callback_narration_forwards_context_and_preserves_a_positive_verdict(monkeypatch, context):
    case, run, now = _callback_capture(monkeypatch)
    readback = run.transcript_events[0]["text"]
    if context == "requested-readback-repeat":
        run.transcript_events[1:1] = [
            {"type": "transcript", "speaker": "user", "text": "Повторите, пожалуйста, номер и время."},
            {"type": "transcript", "speaker": "assistant", "text": readback},
        ]
    elif context == "requested-repeat":
        run.transcript_events[3:3] = [
            {"type": "transcript", "speaker": "user", "text": "Повторите, пожалуйста, когда вы перезвоните."},
            {"type": "transcript", "speaker": "assistant", "text": run.transcript_events[2]["text"]},
        ]
    elif context in {"quoted", "capability"}:
        question, answer = (
            ("Что означает фраза «Конечно, перезвоним»?", "Фраза «Конечно, перезвоним» — обещание звонка.")
            if context == "quoted"
            else ("Вы можете перезвонить?", "Да, платформа может запланировать звонок этого же ИИ по вашей просьбе.")
        )
        run.transcript_events[:0] = [
            {"type": "transcript", "speaker": "user", "text": question},
            {"type": "transcript", "speaker": "assistant", "text": answer},
            {"type": "transcript", "speaker": "user", "text": "Тогда перезвоните на другой номер как можно скорее."},
        ]
    for index, event in enumerate(run.transcript_events):
        event["sequence"] = index
    final = run.transcript_events[-1]
    run.transcript_events.append({**final, "text": "Всего доброго!", "interrupted": False})
    run.conv.dialogue = "assistant: Я передала информацию сотруднику."
    judge = AsyncMock(return_value=SimpleNamespace(passed=True, reason="no unsupported or redundant narration"))
    monkeypatch.setattr(capture, "judge_goal", judge)

    assert asyncio.run(capture.score_case(case, run, now)) == []
    judge.assert_awaited_once()
    _, dialogue = judge.await_args.args
    assert json.loads(dialogue)["call_started_at"] == now.isoformat()
    assert dialogue.count(readback) == (2 if context == "requested-readback-repeat" else 1)
    assert "Всего доброго!" in dialogue
    assert final["text"] not in dialogue
    assert run.conv.dialogue not in dialogue
    assert all(event["text"] in dialogue for event in run.transcript_events[:-2])


def test_callback_narration_judge_failure_cannot_become_a_passing_capture(monkeypatch):
    case, run, now = _callback_capture(monkeypatch)
    judge = AsyncMock(side_effect=RuntimeError("narration judge unavailable"))
    monkeypatch.setattr(capture, "judge_goal", judge)

    with pytest.raises(RuntimeError, match="narration judge unavailable"):
        asyncio.run(capture.score_case(case, run, now))
    judge.assert_awaited_once()


def test_capture_rejects_adverse_actions_despite_an_earlier_successful_notice(monkeypatch):
    callback_capture = _callback_capture(monkeypatch)
    case, successful, now = callback_capture
    assert asyncio.run(capture.score_case(case, successful, now)) == []
    for action in ("opt_out", "callback_cancelled"):
        for source in ("first", "later", "termination_only"):
            run = deepcopy(successful)
            terminal = run.events[-1]
            terminal["reason"] = terminal["frame"]["reason"] = "assistant_request"
            terminal["frame"]["compensations"] = {"endpoint_uncertain": 1, action: 1}
            if source != "later":
                run.termination = terminal
                run.events = [terminal, *run.events[:-1]] if source == "first" else []
            before = deepcopy(run)
            assert asyncio.run(capture.score_case(case, run, now)) == [f"unexpected action: {action}"], source
            assert run == before


def test_capture_rejects_late_failures_without_the_bridge_error_shortcut(monkeypatch):
    callback_capture = _callback_capture(monkeypatch)
    case, successful, now = callback_capture
    failures = [
        {"type": "server_error", "frame": {"type": "error", "message": "Ошибка соединения"}},
        {"type": "task_failure", "task": "caller_drain", "error": "drain failed during cancellation"},
        {"type": "task_closed", "task": "caller_receiver", "close_code": 1000, "close_reason": ""},
        {"type": "setup_failure", "frame": {"error": {"message": "setup failed"}}},
        {"type": "timeout", "reason": "caller_wait"},
        {"type": "bridge_failure", "error": "TimeoutError"},
    ]
    for failure in failures:
        run = deepcopy(successful)
        run.events.append(failure)
        assert run.error is None
        assert run.termination["type"] == "caller_hang_up"
        assert asyncio.run(capture.score_case(case, run, now)) == [f"call event: {failure['type']}"]
    for reason in ("reconnect_failed", "silence_timeout", "max_duration", "unknown_reason", None):
        run = deepcopy(successful)
        run.events[-1]["frame"]["reason"] = reason
        assert asyncio.run(capture.score_case(case, run, now)) == [f"call ended: {reason}"]


def test_capture_still_requires_callback_destination_time_and_readback(monkeypatch):
    callback_capture = _callback_capture(monkeypatch)
    case, successful, now = callback_capture
    for notices, problem in (
        ([], "no callback was scheduled"),
        (["Перезвон на +375009530087 10.09 в 14:39"], "phone: want"),
        (["Перезвон на +375009530098 10.09 в 15:39"], "time: want within"),
    ):
        run = deepcopy(successful)
        run.conv.notices = notices
        assert any(problem in message for message in asyncio.run(capture.score_case(case, run, now)))
    run = deepcopy(successful)
    dated = next(case for case in capture.CASES if case.name == "time-tomorrow-afternoon")
    run.conv.notices = ["Перезвон 11.09 в 15:00 — в тестовом звонке не создаётся."]
    run.transcript_events[2]["text"] = "Готово, перезвоним вам завтра в 15:00."
    assert asyncio.run(capture.score_case(dated, run, now)) == []
    run.conv.notices = ["Перезвон 11.09 в 16:00 — в тестовом звонке не создаётся."]
    assert any("time: want" in message for message in asyncio.run(capture.score_case(dated, run, now)))
    readback = next(case for case in capture.CASES if case.name == "order-id-digits")
    assert any("readback:" in message for message in asyncio.run(capture.score_case(readback, run, now)))
    run.conv.assistant_text = "Номер заказа: триста двадцать один сорок семь"
    assert asyncio.run(capture.score_case(readback, run, now)) == []
    judged = next(case for case in capture.CASES if case.name == "address-full")
    judge = AsyncMock(return_value=SimpleNamespace(passed=False, reason="wrong address"))
    monkeypatch.setattr(capture, "judge_goal", judge)
    assert asyncio.run(capture.score_case(judged, run, now)) == ["judge: wrong address"]
    judge.assert_awaited_once_with(judged.judge_goal, run.conv.dialogue)


def _capture_audio(run, lines, scripts, speaker):
    run.marks["recording_started"] = 0.0
    recording = bytearray()
    run.audio_frames = [frame for frame in run.audio_frames if frame["direction"] != speaker]
    for at, text in lines:
        sample = (1000 + len(scripts)).to_bytes(2, "little")
        scripts[sample * 8] = text
        pcm = sample * (bridge.FRAME_BYTES // 2) * max(1, len(text.split()))
        padding = 5 if speaker == capture.SpeakerEnum.ASSISTANT else 0
        padded_at = at - padding * bridge.FRAME_MS / 1000
        pcm = bytes(padding * bridge.FRAME_BYTES) + pcm + bytes(padding * bridge.FRAME_BYTES)
        offset = bridge.record_pcm(recording, pcm, padded_at)
        run.audio_frames.extend(
            {
                "direction": speaker,
                "at": padded_at + index * bridge.FRAME_MS / 1000,
                "rms": 1000 if padding <= index < len(pcm) // bridge.FRAME_BYTES - padding else 0,
                "bytes": len(frame),
                "recording_offset_bytes": offset + index * bridge.FRAME_BYTES,
                "pending_bytes": 0,
            }
            for index, frame in enumerate(frames(pcm))
        )
    run.audio_frames.sort(key=lambda frame: frame["at"])
    if speaker == capture.SpeakerEnum.CALLER:
        run.caller_audio_pcm = bytes(recording)
    else:
        run.assistant_audio_pcm = bytes(recording)


def _capture_findings():
    return fidelity.CallerFindings(
        checks=[
            fidelity.StimulusFinding(
                name=name,
                met=True,
                opportunity_available=True,
                evidence=[fidelity.SpokenEvidence(utterance=index, first_word=0, stop_word=1)],
                reason="external judge fixture",
            )
            for name, index in [("request", 0), ("cooperation", 0), ("confirmation", 1), ("farewell", 2)]
        ]
    )


def _capture_fidelity(monkeypatch, run):
    scripts = {}

    class Stream:
        def __init__(self):
            self.pcm = bytearray()
            self.done = asyncio.Event()

        async def send(self, pcm):
            self.pcm.extend(pcm)

        async def finish(self):
            self.done.set()

        async def __aiter__(self):
            await self.done.wait()
            matches = [text for signature, text in scripts.items() if signature in self.pcm]
            assert len(matches) == 1
            text = matches[0]
            yield SimpleNamespace(
                is_final=True,
                text=text,
                words=[
                    SimpleNamespace(text=word, start_ms=200 + index * 40, end_ms=240 + index * 40)
                    for index, word in enumerate(text.split())
                ],
            )

    monkeypatch.setattr(fidelity, "get_speech_transcriber", lambda: SimpleNamespace(open=lambda *_args: Stream()))
    judge = AsyncMock(return_value=_capture_findings())
    monkeypatch.setattr(fidelity, "verdict", judge)
    _capture_audio(
        run,
        [
            (
                1,
                "Перезвоните скорее на другой номер восемь ноль ноль ноль девятьсот пятьдесят три ноль ноль девяносто восемь",
            ),
            (10, "Да, всё верно"),
            (20, "Спасибо, до свидания"),
        ],
        scripts,
        capture.SpeakerEnum.CALLER,
    )
    for index, event in enumerate(run.transcript_events):
        event["at"] = [5, 10.2, 15, 20.2, 23][index]
    _capture_audio(
        run,
        [(at, run.transcript_events[index]["text"]) for at, index in ((4.96, 0), (14.96, 2), (22.96, 4))],
        scripts,
        capture.SpeakerEnum.ASSISTANT,
    )
    return scripts, judge


async def test_capture_fidelity_uses_independent_contracts_and_preserves_correction_and_pause_evidence(monkeypatch):
    _, successful, now = _callback_capture(monkeypatch)
    scripts, judge = _capture_fidelity(monkeypatch, successful)
    for case in capture.CASES:
        assert bool(case.caller_stimuli) == any(
            value is not None for value in (case.expect_phone, case.expect_at, case.expect_asap_minutes)
        )
    for name, extra, middle in [
        ("phone-correction", "correction", "Подождите, последние цифры не девяносто восемь, а восемьдесят семь"),
        ("phone-pause-split", "dictation_pause", "Секундочку, сейчас посмотрю дальше"),
    ]:
        case = next(case for case in capture.CASES if case.name == name)
        case = replace(case, goal="ACTOR_SCRIPT_IS_NOT_EVIDENCE")
        run = deepcopy(successful)
        opening = "Перезвоните скорее на другой номер восемь ноль ноль ноль девятьсот пятьдесят три"
        if extra == "correction":
            opening += " ноль ноль девяносто восемь"
            run.transcript_events[0]["text"] = run.transcript_events[0]["text"].replace(
                "девять, восемь", "восемь, семь"
            )
        for event, at in zip(run.transcript_events, [45, 50.2, 55, 60.2, 63], strict=True):
            event["at"] = at
        for frame in run.audio_frames:
            if frame["direction"] == "assistant":
                frame["at"] += 40
        _capture_audio(
            run,
            [
                (1, opening),
                (3, middle),
                (43, "ноль ноль девяносто восемь" if extra == "dictation_pause" else "ноль ноль восемьдесят семь"),
                (50, "Да, всё верно"),
                (60, "До свидания"),
            ],
            scripts,
            capture.SpeakerEnum.CALLER,
        )
        run.conv.dialogue = "PROVIDER_CAPTIONS_ARE_NOT_EVIDENCE"
        run.transcript_events.append({"type": "transcript", "speaker": "caller", "text": run.conv.dialogue})
        findings = _capture_findings()
        findings.checks[2].evidence[0].utterance = 3
        findings.checks[3].evidence[0].utterance = 4
        findings.checks.append(
            fidelity.StimulusFinding(
                name=extra,
                met=True,
                opportunity_available=True,
                evidence=[fidelity.SpokenEvidence(utterance=1, first_word=0, stop_word=1)],
                reason="declared correction/pause, not an unwanted hold",
            )
        )
        judge.return_value = findings
        before = deepcopy(run)
        assessment = await capture._caller_assessment(case, run, now)
        assert assessment["passed"] is True, assessment
        assert run == before
        assert assessment["utterances"][2]["start"] - assessment["utterances"][1]["end"] > 30
        prompt = judge.await_args.args[0]
        assert middle in prompt
        assert f"'stop_word_limit': {len(assessment['utterances'][1]['words'])}" in prompt
        assert case.goal not in prompt
        assert run.conv.dialogue not in prompt
        assert now.isoformat() in prompt
        assert "assistant_audible_intervals" in prompt
        findings.checks[-1].met = False
        assert (await capture._caller_assessment(case, run, now))["passed"] is False


@pytest.mark.parametrize("heard", ["complete", "truncated", "caption-only", "missing-pcm", "missing-words"])
@pytest.mark.parametrize("after_readback", [False, True])
@pytest.mark.parametrize("clock_origin", [0.0, 1800000.0])
async def test_capture_fidelity_uses_heard_readback_completion_not_caption_time(
    monkeypatch,
    heard,
    after_readback,
    clock_origin,
):
    case, successful, now = _callback_capture(monkeypatch)
    scripts, judge = _capture_fidelity(monkeypatch, successful)
    completed = {**successful.transcript_events[0], "at": 13}
    successful.transcript_events[0]["text"] = ""
    successful.transcript_events.insert(1, completed)
    run = deepcopy(successful)
    readback_end = max(
        frame["at"] + bridge.FRAME_MS / 1000
        for frame in run.audio_frames
        if frame["direction"] == "assistant" and frame["at"] < 10
    )
    audible_end = max(
        frame["at"] + bridge.FRAME_MS / 1000
        for frame in run.audio_frames
        if frame["direction"] == "assistant" and frame["at"] < 10 and frame["rms"] > bridge.AUDIBLE_RMS
    )
    consent_at = readback_end + (0.1 if after_readback else -0.1)
    if not after_readback:
        assert audible_end < consent_at < readback_end
    _capture_audio(
        run,
        [(1, "Перезвоните скорее"), (consent_at, "Да, всё верно"), (20, "До свидания")],
        scripts,
        capture.SpeakerEnum.CALLER,
    )
    if heard in ("truncated", "caption-only"):
        _capture_audio(
            run,
            [(4.96, "Перезвоним" if heard == "truncated" else ""), (14.96, "Готово"), (22.96, "До свидания")],
            scripts,
            capture.SpeakerEnum.ASSISTANT,
        )
    if heard == "missing-pcm":
        run.assistant_audio_pcm = b""
    original = capture.recognize_utterances

    async def recognize(recorded, speaker):
        rows = await original(recorded, speaker)
        if heard == "missing-words" and speaker == capture.SpeakerEnum.ASSISTANT:
            rows[0]["words"] = []
        return rows

    recognition = AsyncMock(side_effect=recognize)
    monkeypatch.setattr(capture, "recognize_utterances", recognition)
    run.marks["recording_started"] = clock_origin
    for event in run.transcript_events:
        event["at"] += clock_origin
    for frame in run.audio_frames:
        frame["at"] += clock_origin

    async def evaluate(prompt, _schema):
        context = json.loads(prompt[prompt.index('{"call_started_at"') :])
        question = context["assistant_speech"][0]
        findings = _capture_findings()
        opportunity = question["text"] == completed["text"] and consent_at >= question["end"]
        findings.checks[2].met = opportunity
        findings.checks[2].opportunity_available = opportunity
        return findings

    judge.side_effect = evaluate
    assessment = await capture._caller_assessment(case, run, now)
    assert (assessment["passed"] is True) is (heard == "complete" and after_readback), assessment
    if heard == "complete":
        assert assessment["assistant_utterances"][0]["end"] == pytest.approx(audible_end + clock_origin)
        assert assessment["utterances"][1]["start"] == pytest.approx(consent_at + clock_origin)
    assert [call.args[1] for call in recognition.await_args_list] == [
        capture.SpeakerEnum.CALLER,
        capture.SpeakerEnum.ASSISTANT,
    ]
    if heard in ("caption-only", "missing-pcm", "missing-words"):
        judge.assert_not_awaited()
    else:
        assert assessment["checks"]["confirmation"]["opportunity_available"] is (heard == "complete" and after_readback)
        prompt = judge.await_args.args[0]
        context = json.loads(prompt[prompt.index('{"call_started_at"') :])
        question = context["assistant_speech"][0]
        assert "amended_at" not in context["timing"]
        assert question["start"] == pytest.approx(4.76)
        if heard == "complete":
            assert question["end"] == pytest.approx(readback_end)
        else:
            assert completed["text"] not in prompt


async def test_capture_fidelity_does_not_judge_noncallbacks_or_missing_recordings(monkeypatch):
    _, run, now = _callback_capture(monkeypatch)
    _, judge = _capture_fidelity(monkeypatch, run)
    recognition = AsyncMock(side_effect=AssertionError("recognition must not start"))
    monkeypatch.setattr(capture, "recognize_utterances", recognition)
    for case in capture.CASES:
        assessment = await capture._caller_assessment(case, replace(run, caller_audio_pcm=b""), now)
        assert assessment["passed"] is None
        assert assessment["required"] is bool(case.caller_stimuli)
        assert bool(assessment["missing_evidence"]) is bool(case.caller_stimuli)
    recognition.assert_not_awaited()
    judge.assert_not_awaited()


def test_missing_and_mixed_costs_print_unknown_without_erasing_real_zero(monkeypatch, capsys, tmp_path):
    callback_capture = _callback_capture(monkeypatch)
    now = datetime(2026, 9, 9, 12, 0, tzinfo=ZoneInfo("Europe/Minsk"))
    case, captured, _ = callback_capture
    _capture_fidelity(monkeypatch, captured)
    for index, (costs, expected) in enumerate(
        [
            ([0.0, 0.0], "$0.000"),
            ([0.1, 0.2], "$0.300"),
            ([None, 0.2], "unknown"),
            ([0.1, None], "unknown"),
        ]
    ):
        runs = [
            bridge.BridgeRun(
                conv=bridge.ConvResult(
                    "assistant: Готово", "Готово", [], notices=["Перезвон на +375009530098 09.09 в 12:05"]
                ),
                caller_usd=cost,
                events=deepcopy(captured.events),
                transcript_events=deepcopy(captured.transcript_events),
                audio_frames=deepcopy(captured.audio_frames),
                caller_audio_pcm=captured.caller_audio_pcm,
                assistant_audio_pcm=captured.assistant_audio_pcm,
                marks=deepcopy(captured.marks),
            )
            for cost in costs
        ]

        class Auth:
            def refresh_if_needed(self):
                pass

        class Clock:
            @staticmethod
            def now(_tz):
                return now

        async def setup(*_args):
            scenario = _args[2]
            assert scenario.config["enabled_integration_connection_ids"] == []
            assert scenario.config["enabled_mcp_connection_ids"] == []
            return "fixture"

        with monkeypatch.context() as patch:
            patch.setattr(capture, "check_server", lambda *_args: None)
            patch.setattr(capture, "get_auth_headers", lambda *_args: Auth())
            patch.setattr(capture, "_setup_assistant", setup)
            patch.setattr(capture.CONFIG, "GOOGLE_API_KEY", "fixture")
            patch.setattr(capture, "datetime", Clock)
            patch.setattr(capture, "run_bridge_for", AsyncMock(side_effect=runs))
            output = tmp_path / str(index)
            assert (
                asyncio.run(capture.main_async([case.name], 2, "medium", False, "gemini", "test", False, None, output))
                == 0
            )
        assert len(list(output.glob("*/run.json"))) == 2
        assert f"caller-side total: {expected}" in capsys.readouterr().out


def test_capture_retains_separate_journey_verdicts_and_requires_every_attempt(monkeypatch, tmp_path):
    case, successful, now = _callback_capture(monkeypatch)
    scripts, judge = _capture_fidelity(monkeypatch, successful)
    held = deepcopy(successful)
    _capture_audio(
        held,
        [
            (
                1,
                "Перезвоните скорее на другой номер восемь ноль ноль ноль девятьсот пятьдесят три ноль ноль девяносто восемь",
            ),
            (3, "Подождите"),
            (10, "Да, всё верно"),
            (20, "Спасибо, до свидания"),
        ],
        scripts,
        capture.SpeakerEnum.CALLER,
    )
    held_finding = _capture_findings()
    held_finding.checks[1].met = False
    held_finding.checks[1].reason = "unrequested hold in delivered audio"
    held_finding.checks[1].evidence[0].utterance = 1
    held_finding.checks[2].evidence[0].utterance = 2
    held_finding.checks[3].evidence[0].utterance = 3
    unavailable = deepcopy(successful)
    unavailable.transcript_events.pop(0)
    unavailable_finding = _capture_findings()
    unavailable_finding.checks[2].opportunity_available = False
    unavailable_finding.checks[2].evidence = []
    unrecognized = deepcopy(successful)
    _capture_audio(unrecognized, [(1, "")], scripts, capture.SpeakerEnum.CALLER)
    unsupported_finding = _capture_findings()
    unsupported_finding.checks[0].evidence = []
    failed = deepcopy(successful)
    failed.events[-1]["frame"]["compensations"] = {"session_abandoned": 1}
    interrupted = deepcopy(successful)
    interrupted.transcript_events.append({**interrupted.transcript_events[2], "text": "готово", "interrupted": True})
    missing = deepcopy(successful)
    missing.conv.notices = []
    broken = bridge.BridgeRun(error="recorded playback did not drain within QA budget")

    class Auth:
        def refresh_if_needed(self):
            pass

    class Clock:
        @staticmethod
        def now(_tz):
            return now

    monkeypatch.setattr(capture, "check_server", lambda *_args: None)
    monkeypatch.setattr(capture, "get_auth_headers", lambda *_args: Auth())
    monkeypatch.setattr(capture, "_setup_assistant", AsyncMock(return_value="fixture"))
    monkeypatch.setattr(capture.CONFIG, "GOOGLE_API_KEY", "fixture")
    monkeypatch.setattr(capture, "datetime", Clock)
    green = {"capture": True, "confirmation": True, "closure": True, "narration": True}
    for index, (failure, expected, finding, qualified) in enumerate(
        [
            (held, green, held_finding, False),
            (unavailable, green, unavailable_finding, False),
            (unrecognized, green, _capture_findings(), None),
            (successful, green, unsupported_finding, None),
            (successful, green, RuntimeError("caller judge unavailable"), None),
            (failed, {**green, "closure": False}, _capture_findings(), True),
            (interrupted, {**green, "confirmation": False}, _capture_findings(), True),
            (missing, {**green, "capture": False, "confirmation": None}, _capture_findings(), True),
            (broken, {"capture": None, "confirmation": None, "closure": False, "narration": None}, None, None),
        ]
    ):
        judge.reset_mock()
        judge.side_effect = [_capture_findings() for _ in range(4)] + [finding]
        attempts = [deepcopy(successful) for _ in range(4)] + [failure]
        runner = AsyncMock(side_effect=attempts)
        monkeypatch.setattr(capture, "run_bridge_for", runner)
        output = tmp_path / str(index)
        assert (
            asyncio.run(capture.main_async([case.name], 5, "medium", False, "gemini", "test", False, None, output)) == 1
        )
        assert runner.await_count == 5
        assert all(call.args[-1] == now for call in runner.await_args_list)
        reports = [json.loads((output / f"{case.name}-{attempt}/run.json").read_text()) for attempt in range(1, 6)]
        assert all(report["metadata"]["started_at"] == now.isoformat() for report in reports)
        assert [report["metadata"]["score"]["passed"] for report in reports] == [True] * 4 + [False]
        score = reports[-1]["metadata"]["score"]
        assert score["assistant_passed"] == all(value is not False for value in expected.values())
        assert {name: verdict["passed"] for name, verdict in score["checks"].items()} == expected
        assessment = reports[-1]["metadata"]["caller_fidelity"]
        assert assessment["passed"] is qualified
        if failure is held:
            assert assessment["utterances"][1]["text"] == "Подождите"
            assert "Подождите" not in json.dumps(failure.transcript_events, ensure_ascii=False)
            assert "Подождите" in judge.await_args.args[0]
            assert assessment["checks"]["cooperation"]["evidence"][0]["utterance"] == 1
        if failure is unavailable:
            assert assessment["checks"]["confirmation"]["opportunity_available"] is False
            assert assessment["missing_evidence"] == []
        if failure is unrecognized or finding is unsupported_finding or failure is broken:
            assert assessment["missing_evidence"]
        if isinstance(finding, Exception):
            assert assessment["error"] == "RuntimeError: caller judge unavailable"
        assert score["expect_session_abandoned"] is False
        assert score["expect_end_reasons"] == ["assistant_request", "client_end"]
        assert reports[-1]["result"]["transcript_events"] == failure.transcript_events
        if failure is failed:
            assert score["checks"]["closure"]["problems"] == ["session abandoned"]
        if failure is missing:
            assert score["checks"]["confirmation"]["problems"] is None


async def observed_openai_bridge(monkeypatch, assistant_messages, caller_messages, on_send):
    assistant = Socket([{"type": "audio", "audio": base64.b64encode(b"greeting").decode()}, *assistant_messages])
    actor = Socket(caller_messages)
    sent = []
    real_sleep = asyncio.sleep
    existing_tasks = asyncio.all_tasks()

    async def fast_sleep(_seconds):
        await real_sleep(0)

    async def observe_send(message):
        sent.append(message)
        result = on_send(message, assistant, actor)
        if inspect.isawaitable(result):
            await result

    assistant.on_send = observe_send
    connect_pair(monkeypatch, assistant, actor)
    monkeypatch.setattr(bridge, "wait_quiet", AsyncMock(return_value=True))
    patch_sleep(monkeypatch, fast_sleep)
    run = await asyncio.wait_for(
        bridge.bridge_run({"Authorization": "Bearer test"}, "test", "unchanged goal", REALTIME, [], False, None),
        2,
    )
    assert asyncio.all_tasks() == existing_tasks
    return run, sent


def test_openai_bridge_retains_full_terminal_before_or_after_caller_hangup(monkeypatch):
    callback_capture = _callback_capture(monkeypatch)
    case, captured, now = callback_capture
    messages = [
        *captured.transcript_events,
        {"type": "test_mode", "message": captured.conv.notices[0]},
    ]
    hangup = {
        "type": "response.function_call_arguments.done",
        "name": "hang_up",
        "call_id": "call_5JdhZod8cn2h9vAS4kn6cRiE",
        "arguments": "{}",
    }
    usage = {"input_tokens": 0, "output_tokens": 0}
    for first in ("server", "caller"):
        for action in (None, "opt_out", "callback_cancelled"):
            terminal = {
                "type": "call_ended",
                "reason": "assistant_request" if first == "server" else "client_end",
                "compensations": {"endpoint_uncertain": 1, **({action: 1} if action else {})},
                "tools": {"read": 1},
                "turn_latency": {"turn_count": 3},
                "caller_turns": {"rescore": 2, "cap": 1},
                "caller_turn_rungs": {"rescore:r1": 2, "cap:rcap": 1},
            }

            def finish(first, terminal, message, assistant, actor):
                if message["type"] == "end":
                    if first == "caller":
                        assistant.incoming.put_nowait(terminal)
                    actor.incoming.put_nowait({"type": "response.done", "response": {"usage": usage}})

            with monkeypatch.context() as patch:
                run, sent = asyncio.run(
                    observed_openai_bridge(
                        patch,
                        messages + ([terminal] if first == "server" else []),
                        [hangup] if first == "caller" else [],
                        partial(finish, first, terminal),
                    )
                )
            assert run.error is None
            assert run.termination["type"] == ("server_end" if first == "server" else "caller_hang_up")
            ended = [event for event in run.events if event["type"] == "server_end"]
            assert len(ended) == 1
            assert ended[0]["frame"] == terminal
            assert ended[0]["reason"] == terminal["reason"]
            assert ended[0]["at"] >= run.termination["at"]
            if first == "caller":
                assert run.termination["call"] == hangup
                assert [event["type"] for event in run.events].index("client_end_sent") < run.events.index(ended[0])
            assert run.conv.notices == captured.conv.notices
            assert run.caller_usage == [usage]
            assert run.caller_usd == 0
            assert {"type": "end"} in sent
            assert asyncio.run(capture.score_case(case, run, now)) == (
                [f"unexpected action: {action}"] if action else []
            )


def test_openai_bridge_scores_a_booking_the_server_settles_after_its_terminal(monkeypatch):
    callback_capture = _callback_capture(monkeypatch)
    case, captured, now = callback_capture
    hangup = {"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "call_settled"}
    usage = {"input_tokens": 0, "output_tokens": 0}
    terminal = deepcopy(captured.events[-1]["frame"])

    def settle_after_the_terminal(message, assistant, actor):
        if message["type"] == "end":
            assistant.incoming.put_nowait(terminal)
            assistant.incoming.put_nowait({"type": "test_mode", "message": captured.conv.notices[0]})
            actor.incoming.put_nowait({"type": "response.done", "response": {"usage": usage}})

    run, sent = asyncio.run(
        observed_openai_bridge(monkeypatch, captured.transcript_events, [hangup], settle_after_the_terminal)
    )

    assert run.error is None
    assert {"type": "end"} in sent
    assert run.conv.notices == captured.conv.notices
    assert asyncio.run(capture.score_case(case, run, now)) == []


def test_openai_bridge_errors_reach_the_capture_scorer_even_after_hangup(monkeypatch):
    callback_capture = _callback_capture(monkeypatch)
    case, captured, now = callback_capture
    hangup = {"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "call_end"}
    for source in ("assistant", "caller"):
        for first in ("error", "hangup"):
            error = {"type": "error", **({"message": "assistant rejected"} if source == "assistant" else {})}
            usage = {"input_tokens": 0, "output_tokens": 0}

            def fail_after_end(first, source, error, usage, message, assistant, actor):
                if message["type"] == "end" and first == "hangup":
                    (assistant if source == "assistant" else actor).incoming.put_nowait(error)
                if message["type"] == "end" and source == "caller":
                    actor.incoming.put_nowait({"type": "response.done", "response": {"usage": usage}})

            with monkeypatch.context() as patch:
                run, _ = asyncio.run(
                    observed_openai_bridge(
                        patch,
                        [
                            *captured.transcript_events,
                            {"type": "test_mode", "message": captured.conv.notices[0]},
                            *([error] if first == "error" and source == "assistant" else []),
                        ],
                        [hangup] if first == "hangup" else ([error, hangup] if source == "caller" else []),
                        partial(fail_after_end, first, source, error, usage),
                    )
                )
            assert run.error
            assert run.termination["type"] == ("server_error" if first == "error" else "caller_hang_up")
            errors = [event for event in run.events if event["type"] == "server_error"]
            assert len(errors) == 1
            assert errors[0]["frame"] == error
            assert errors[0]["source"] == source
            if source == "caller":
                assert run.caller_usage == [usage]
            assert asyncio.run(capture.score_case(case, run, now))[0].startswith("call error:")
            run.error = None
            assert asyncio.run(capture.score_case(case, run, now)) == [
                "call event: server_error",
                "missing server terminal evidence",
            ]


def test_openai_bridge_reports_receiver_failure_and_timeout(monkeypatch):
    for message, kind in ((RuntimeError("receiver failed"), "task_failure"), (None, "task_closed")):
        with monkeypatch.context() as patch:
            run, _ = asyncio.run(observed_openai_bridge(patch, [], [message], lambda *_args: None))
        assert run.error
        assert run.termination["type"] == kind
        assert run.termination["task"] == "caller_receiver"
    with monkeypatch.context() as patch:
        patch.setattr(bridge, "FREE_WALL_CLOCK_S", 0.01)
        run, _ = asyncio.run(observed_openai_bridge(patch, [], [], lambda *_args: None))
    assert run.error == "caller wait timed out"
    assert run.termination["type"] == "timeout"


def test_openai_bridge_retains_drain_failure_during_hangup_cleanup(monkeypatch):
    hangup = {"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "call_end"}

    async def fail_on_cancel(message, _assistant, actor):
        if message["type"] == "audio":
            actor.incoming.put_nowait(hangup)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise RuntimeError("drain failed during cancellation") from None

    run, _ = asyncio.run(
        observed_openai_bridge(
            monkeypatch,
            [],
            [{"type": "response.output_audio.delta", "delta": base64.b64encode(b"\x01\x02" * 1000).decode()}],
            fail_on_cancel,
        )
    )
    assert run.termination["type"] == "caller_hang_up"
    assert "drain failed during cancellation" in run.error
    assert any(event["type"] == "task_failure" and event["task"] == "caller_drain" for event in run.events)


def test_openai_bridge_outer_cancellation_does_not_leave_the_drain_running(monkeypatch):
    async def cancel():
        existing_tasks = asyncio.all_tasks()
        sending = asyncio.Event()

        async def hold_audio(message, _assistant, _actor):
            if message["type"] == "audio":
                sending.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(
            observed_openai_bridge(
                monkeypatch,
                [],
                [{"type": "response.output_audio.delta", "delta": base64.b64encode(b"\x01\x02" * 1000).decode()}],
                hold_audio,
            )
        )
        try:
            await asyncio.wait_for(sending.wait(), 1)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert asyncio.all_tasks() == existing_tasks

    asyncio.run(cancel())


def test_openai_bridge_cleanup_without_a_server_terminal_is_bounded(monkeypatch):
    callback_capture = _callback_capture(monkeypatch)
    case, captured, now = callback_capture
    hangup = {"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "call_end"}
    run, sent = asyncio.run(
        observed_openai_bridge(
            monkeypatch,
            [*captured.transcript_events, {"type": "test_mode", "message": captured.conv.notices[0]}],
            [hangup],
            lambda *_args: None,
        )
    )
    assert run.error is None
    assert run.termination["type"] == "caller_hang_up"
    assert not any(event["type"] == "server_end" for event in run.events)
    assert {"type": "end"} in sent
    assert run.conv.notices == captured.conv.notices
    assert asyncio.run(capture.score_case(case, run, now)) == ["missing server terminal evidence"]
    run.events = []
    run.termination = None
    assert asyncio.run(capture.score_case(case, run, now)) == ["missing server terminal evidence"]
    for frame in (
        None,
        {},
        {"type": "call_ended", "reason": "client_end"},
        {"type": "call_ended", "reason": "client_end", "compensations": None},
        {"type": "call_ended", "reason": "client_end", "compensations": []},
        {"reason": "client_end", "compensations": {}},
    ):
        run.events = [{"type": "server_end", "reason": "client_end", "frame": frame}]
        assert asyncio.run(capture.score_case(case, run, now)) == ["incomplete server terminal evidence"], frame
    run.events = deepcopy(captured.events)
    run.events[-1]["frame"]["compensations"] = {}
    assert asyncio.run(capture.score_case(case, run, now)) == []


def test_openai_bridge_prices_only_complete_consistent_observed_usage(monkeypatch):
    good = {
        "input_tokens": 1100,
        "output_tokens": 2000,
        "input_token_details": {"audio_tokens": 1000, "text_tokens": 100, "cached_tokens": 0},
        "output_token_details": {"audio_tokens": 2000, "text_tokens": 0},
    }
    cached = {
        **good,
        "input_token_details": {
            **good["input_token_details"],
            "cached_tokens": 500,
            "cached_tokens_details": {"audio_tokens": 400, "text_tokens": 100},
        },
    }
    text_output = {
        **good,
        "output_tokens": 2050,
        "output_token_details": {"audio_tokens": 2000, "text_tokens": 50},
    }
    variants = [
        ([], None),
        ([None], None),
        ([{}], None),
        ([{"input_tokens": 0, "output_tokens": 0}], 0.0),
        ([{"input_tokens": 0, "output_tokens": 0, "input_token_details": []}], None),
        ([good], 0.1604),
        ([cached], 0.1474),
        ([text_output], 0.1616),
        ([good, None], None),
        ([None, good], None),
        ([{"input_tokens": 100, "output_tokens": 100}], None),
        ([{**good, "input_tokens": 1101}], None),
        ([{**good, "output_token_details": {}}], None),
        ([{**good, "input_token_details": {"audio_tokens": 1000, "text_tokens": 100}}], None),
        ([{**good, "input_token_details": {**good["input_token_details"], "cached_tokens": 100}}], None),
        ([{**cached, "input_token_details": {**cached["input_token_details"], "cached_tokens": 499}}], None),
        (
            [
                {
                    **cached,
                    "input_token_details": {
                        **cached["input_token_details"],
                        "cached_tokens_details": {"audio_tokens": 0, "text_tokens": 500},
                    },
                }
            ],
            None,
        ),
    ]
    for usages, expected in variants:
        with monkeypatch.context() as patch:
            run, _ = asyncio.run(
                observed_openai_bridge(
                    patch,
                    [],
                    [
                        *[{"type": "response.done", "response": {"usage": usage}} for usage in usages],
                        {"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "actor-end"},
                    ],
                    lambda *_args: None,
                )
            )
        if expected is None:
            assert run.caller_usd is None, usages
        else:
            assert run.caller_usd == pytest.approx(expected), usages
    measured = bridge.TokenUsage(input_audio=1000, input_text=100, output_audio=2000)
    assert bridge.caller_usd(measured) == pytest.approx(0.1604)
    assert bridge.caller_usd(replace(measured, input_audio_seconds=5000, output_audio_seconds=5000)) == pytest.approx(
        0.1604
    )


def _eleven_billing_response(model):
    billed_credits, price, input_tokens, input_price, output_tokens, output_price, platform_price = {
        CallerModel.ELEVEN_MINI: (46, 0.00810378187587758, 607, 0.0001214, 19, 0.000114, 0.00786838187587758),
        CallerModel.ELEVEN_MAX: (63, 0.011417877441247304, 1730, 0.003114, 69, 0.000621, 0.007682877441247305),
    }[model]
    usage = {
        "input": {"tokens": input_tokens, "price": input_price},
        "input_cache_read": {"tokens": 0, "price": 0.0},
        "input_cache_write": {"tokens": 0, "price": 0.0},
        "output_total": {"tokens": output_tokens, "price": output_price},
    }
    generation = {
        "model_usage": {model.value: usage},
        "detailed_model_usage": [{"config": {"model": model.value, "service_tier": "standard"}, "usage": usage}],
    }
    return {
        "conversation_id": "conv_2101m5jdz1abeqjr2hx2qq7y8jcy",
        "status": "done",
        "metadata": {
            "cost": billed_credits,
            "cost_fiat": price,
            "call_duration_secs": 6,
            "charging": {
                "dev_discount": False,
                "is_burst": False,
                "llm_price": input_price + output_price,
                "platform_price": platform_price,
                "llm_usage": {
                    "irreversible_generation": deepcopy(generation),
                    "initiated_generation": deepcopy(generation),
                },
            },
        },
    }


@pytest.mark.parametrize("model", [CallerModel.ELEVEN_MINI, CallerModel.ELEVEN_MAX])
@pytest.mark.parametrize("metering", ["null_usage", "openai_usage", "processing", "missing_price"])
async def test_eleven_caller_binds_its_session_and_retains_only_its_reported_fiat_cost(
    monkeypatch,
    tmp_path,
    model,
    metering,
):
    api_key, client_secret = "fixture-eleven-api-key", "fixture-eleven-client-secret"
    bill = _eleven_billing_response(model)
    if metering == "processing":
        bill["status"] = "processing"
    elif metering == "missing_price":
        bill["metadata"].pop("cost_fiat")
    conversation_id = bill["conversation_id"]
    instructions = "Спроси цену девяти лицензий, затем исправь количество на двенадцать"
    requests, connections, caller_sent = [], [], []

    def respond(request):
        requests.append((request.method, request.url.path))
        assert request.headers["xi-api-key"] == api_key
        assert "authorization" not in request.headers
        if request.method == "POST":
            assert request.url.path == "/v1/convai/realtime/client_secrets"
            body = json.loads(request.content)
            session = body["session"]
            assert session["type"] == "realtime"
            assert session["model"] == model.value
            assert session["instructions"] == instructions
            assert session["output_modalities"] == ["audio"]
            assert session["tools"] == []
            assert session["audio"]["input"]["format"] == {"type": "audio/pcm", "rate": 24000}
            assert session["audio"]["input"]["transcription"] == {"language": "ru"}
            assert session["audio"]["input"]["turn_detection"] == {
                "type": "semantic_vad",
                "eagerness": "medium",
                "create_response": True,
                "interrupt_response": True,
            }
            assert session["audio"]["output"] == {"format": {"type": "audio/pcm"}, "voice": "brian"}
            assert 0 < body["expires_after"]["seconds"] <= 600
            assert 60 <= session["max_duration_seconds"] <= 240
            return httpx2.Response(
                200,
                json={
                    "value": client_secret,
                    "expires_at": 1792677660,
                    "session": {"type": "realtime", "model": model.value},
                },
            )
        assert request.method == "GET"
        assert request.url.path == f"/v1/convai/conversations/{conversation_id}"
        return httpx2.Response(200, json=bill)

    client_type = httpx2.AsyncClient
    monkeypatch.setattr(bridge.httpx2, "AsyncClient", partial(client_type, transport=httpx2.MockTransport(respond)))
    monkeypatch.setattr(bridge, "elevenlabs_key", lambda: api_key)
    monkeypatch.setattr(bridge.CONFIG, "OPENAI_API_KEY", "")
    real_sleep = asyncio.sleep

    async def yield_sleep(_seconds):
        await real_sleep(0)

    monkeypatch.setattr(bridge.asyncio, "sleep", yield_sleep)
    assistant = Socket([{"type": "session.started"}])
    usage = (
        None
        if metering == "null_usage"
        else {
            "input_tokens": 1100,
            "output_tokens": 2000,
            "input_token_details": {"audio_tokens": 1000, "text_tokens": 100, "cached_tokens": 0},
            "output_token_details": {"audio_tokens": 2000, "text_tokens": 0},
        }
    )
    actor = Socket(
        [
            {
                "type": "session.created",
                "session": {
                    "id": conversation_id,
                    "model": model.value,
                    "client_secret": {"value": client_secret, "expires_at": 1792677660},
                },
            },
            {"type": "response.done", "response": {"id": "resp_qa_1", "status": "completed", "usage": usage}},
        ]
    )

    def caller_receive(message):
        caller_sent.append(message)
        if message["type"] == "input_audio_buffer.append":
            assistant.incoming.put_nowait({"type": "call_ended", "reason": "assistant_request", "compensations": {}})

    def connect(url, **kwargs):
        connections.append(url)
        if "/api/playground/" in url:
            return assistant
        assert url == "wss://api.elevenlabs.io/v1/convai/realtime"
        assert kwargs["additional_headers"] == {"Authorization": f"Bearer {client_secret}"}
        return actor

    actor.on_send = caller_receive
    monkeypatch.setattr(bridge.websockets, "connect", connect)
    existing = asyncio.all_tasks()
    run = await asyncio.wait_for(
        bridge.bridge_run(
            {"Authorization": "Bearer fixture-web-token"},
            "qa",
            instructions,
            bridge.RealtimeCaller(model, "medium", (), CallerCoach.OFF),
            [],
            False,
            None,
        ),
        2,
    )
    assert run.error is None
    assert run.caller_model == model.value
    assert run.caller_usage == [usage]
    assert run.caller_usd == (bill["metadata"]["cost_fiat"] if metering in {"null_usage", "openai_usage"} else None)
    assert run.caller_billing == {
        "conversation_id": conversation_id,
        "status": bill["status"],
        "currency": "USD",
        **{key: bill["metadata"].get(key) for key in ("cost", "cost_fiat", "charging", "call_duration_secs")},
    }
    reads = 3 if metering == "processing" else 1
    assert (
        requests
        == [("POST", "/v1/convai/realtime/client_secrets")]
        + [("GET", f"/v1/convai/conversations/{conversation_id}")] * reads
    )
    assert len(connections) == 2
    assert caller_sent and all(message["type"] == "input_audio_buffer.append" for message in caller_sent)
    assert not asyncio.all_tasks() - existing
    bridge.save_bridge_run(run, tmp_path / "caller", {"caller_model": model.value})
    retained = (tmp_path / "caller" / "run.json").read_text()
    assert all(secret not in retained for secret in (api_key, client_secret, "fixture-web-token"))
    assert json.loads(retained)["result"]["caller_billing"] == run.caller_billing


@pytest.mark.parametrize("rejection", ["wrong_model", "missing_secret", "invalid_key", "missing_permission"])
async def test_eleven_caller_does_not_open_a_socket_with_rejected_or_wrong_model_credentials(monkeypatch, rejection):
    api_key, client_secret = "fixture-eleven-api-key", "fixture-eleven-client-secret"
    requested = []

    def respond(request):
        requested.append(request)
        assert request.method == "POST" and request.url.path == "/v1/convai/realtime/client_secrets"
        assert request.headers["xi-api-key"] == api_key
        assert json.loads(request.content)["session"]["model"] == "eleven_realtime_v1_max"
        if rejection in {"invalid_key", "missing_permission"}:
            return httpx2.Response(
                401 if rejection == "invalid_key" else 403,
                json={"detail": {"status": rejection, "message": "Caller credentials rejected"}},
            )
        return httpx2.Response(
            200,
            json={
                "value": client_secret if rejection == "wrong_model" else None,
                "expires_at": 1792677660,
                "session": {
                    "model": "eleven_realtime_v1_mini" if rejection == "wrong_model" else "eleven_realtime_v1_max"
                },
            },
        )

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    monkeypatch.setattr(bridge.httpx2, "AsyncClient", lambda **_kwargs: client)
    monkeypatch.setattr(bridge, "elevenlabs_key", lambda: api_key)
    connect = Mock(side_effect=AssertionError("Socket opened with unbound caller credentials"))
    monkeypatch.setattr(bridge.websockets, "connect", connect)
    error_type = httpx2.HTTPStatusError if rejection in {"invalid_key", "missing_permission"} else ValueError
    caller = bridge.RealtimeCaller(CallerModel.ELEVEN_MAX, "medium", (), CallerCoach.OFF)
    with pytest.raises(error_type) as raised:
        async with bridge.caller_socket(caller, "Синтетический клиент", True):
            pass
    assert len(requested) == 1
    assert api_key not in str(raised.value) and client_secret not in str(raised.value)
    connect.assert_not_called()


@pytest.mark.parametrize("terminal", ["done", "failed", "processing", "wrong_id"])
async def test_eleven_billing_waits_boundedly_for_the_exact_conversation(monkeypatch, terminal):
    bill = _eleven_billing_response(CallerModel.ELEVEN_MAX)
    conversation_id = bill["conversation_id"]
    requests = []

    def respond(request):
        requests.append(request)
        assert request.method == "GET" and request.url.path == f"/v1/convai/conversations/{conversation_id}"
        assert request.headers["xi-api-key"] == "fixture-eleven-api-key"
        data = deepcopy(bill)
        data["status"] = "processing" if len(requests) == 1 else terminal
        if terminal == "wrong_id":
            data["conversation_id"] = "conv_9801m5jdz7kkff2t1wxd3vhxmwdz"
            data["status"] = "done"
        return httpx2.Response(200, json=data)

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
    monkeypatch.setattr(bridge.httpx2, "AsyncClient", lambda **_kwargs: client)
    monkeypatch.setattr(bridge, "elevenlabs_key", lambda: "fixture-eleven-api-key")
    sleep = AsyncMock()
    monkeypatch.setattr(bridge.asyncio, "sleep", sleep)
    if terminal == "wrong_id":
        with pytest.raises(ValueError, match="conversation mismatch"):
            await bridge.elevenlabs_billing(conversation_id)
        assert len(requests) == 1
        sleep.assert_not_awaited()
        return
    billing = await bridge.elevenlabs_billing(conversation_id)
    assert len(requests) == (3 if terminal == "processing" else 2)
    assert sleep.await_count == len(requests) - 1
    assert billing["conversation_id"] == conversation_id and billing["status"] == terminal
    assert billing["charging"] == bill["metadata"]["charging"]
    assert bridge.elevenlabs_cost(billing) == (None if terminal == "processing" else bill["metadata"]["cost_fiat"])


def test_eleven_cost_requires_final_finite_fiat_without_reconstructing_tokens_or_credits():
    metadata = _eleven_billing_response(CallerModel.ELEVEN_MAX)["metadata"]
    billing = {"status": "done", "currency": "USD", **metadata}
    assert bridge.elevenlabs_cost(billing) == metadata["cost_fiat"]
    for status in ("done", "failed"):
        assert bridge.elevenlabs_cost({**billing, "status": status, "cost_fiat": 0.0}) == 0.0
        for price in (None, -0.01, True, "0.01", float("nan"), float("inf"), -float("inf")):
            assert bridge.elevenlabs_cost({**billing, "status": status, "cost_fiat": price}) is None
    for unknown in (None, {}, {key: value for key, value in billing.items() if key != "cost_fiat"}):
        assert bridge.elevenlabs_cost(unknown) is None
    assert bridge.elevenlabs_cost({**billing, "status": "processing"}) is None


def test_deadlines_are_reported_and_external_cancellation_still_propagates(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(bridge, "FREE_WALL_CLOCK_S", 0.01)
        run, _ = asyncio.run(observed_bridge(patch, [], [], lambda *_args: None))
    assert run.termination["type"] == "timeout"
    assert run.termination["reason"] == "caller_wait"
    assert run.error

    async def blocked_setup(_socket):
        await asyncio.Event().wait()

    with monkeypatch.context() as patch:
        patch.setattr(Socket, "recv", blocked_setup)
        patch.setattr(bridge, "BRIDGE_WALL_CLOCK_S", 0.01)
        run, _ = asyncio.run(observed_bridge(patch, [], [], lambda *_args: None))
    assert run.termination["type"] == "timeout"
    assert run.termination["reason"] == "bridge_or_setup"
    assert run.error

    async def cancel_bridge(patch):
        task = asyncio.create_task(observed_bridge(patch, [], [], lambda *_args: None))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    with monkeypatch.context() as patch:
        patch.setattr(Socket, "recv", blocked_setup)
        asyncio.run(cancel_bridge(patch))


@pytest.mark.parametrize("phase", ["before_audio", "quiet", "settling", "normal"])
def test_greeting_termination_cleans_up_waits_without_starting_caller_audio(monkeypatch, phase):
    async def measure(terminal):
        assistant = Socket([])
        pcm = b"\x01\x02" * (bridge.FRAME_BYTES // 2)
        gemini = Socket([audio_message(pcm, True)])
        quiet_started = asyncio.Event()
        quiet_release = asyncio.Event()
        settling = asyncio.Event()
        quiet_cleaned = False
        sent = []
        real_sleep = asyncio.sleep
        existing_tasks = asyncio.all_tasks()

        async def quiet(*_args):
            nonlocal quiet_cleaned
            quiet_started.set()
            try:
                await quiet_release.wait()
            finally:
                await real_sleep(0)
                quiet_cleaned = True

        async def fast_sleep(seconds):
            if seconds == 1.0:
                settling.set()
                if phase == "settling":
                    await asyncio.Event().wait()
            await real_sleep(0)

        def receive(message):
            sent.append(message)
            if message["type"] == "audio":
                assistant.incoming.put_nowait({"type": "call_ended", "reason": "after_caller_audio"})

        assistant.on_send = receive
        with monkeypatch.context() as patch:
            connect_pair(patch, assistant, gemini)
            patch.setattr(bridge, "wait_quiet", quiet)
            patch_sleep(patch, fast_sleep)
            running = asyncio.create_task(
                bridge.bridge_run({"Authorization": "Bearer test"}, "test", "unchanged goal", GEMINI, [], False, None)
            )
            try:
                await asyncio.wait_for(gemini.incoming.join(), 1)
                assert sent == []
                if phase != "before_audio":
                    assistant.incoming.put_nowait({"type": "audio", "audio": base64.b64encode(b"greeting").decode()})
                    await asyncio.wait_for(quiet_started.wait(), 1)
                    assert all(message["type"] in {"playback", "playback_position"} for message in sent)
                if phase in {"settling", "normal"}:
                    quiet_release.set()
                    await asyncio.wait_for(settling.wait(), 1)
                if phase != "normal":
                    socket, message, kind, error = terminal
                    (assistant if socket == "assistant" else gemini).incoming.put_nowait(message)
                run = await asyncio.wait_for(running, 1)
                assert asyncio.all_tasks() == existing_tasks
            finally:
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)

        assert quiet_cleaned == (phase != "before_audio")
        assert settling.is_set() == (phase in {"settling", "normal"})
        if phase == "normal":
            assert run.error is None
            assert run.termination["reason"] == "after_caller_audio"
            assert base64.b64decode(next(message["audio"] for message in sent if message["type"] == "audio")) == pcm
        else:
            assert run.termination["type"] == kind
            assert (run.error is None) == (error is None)
            if error:
                assert error in run.error
            assert run.termination["queued_audio_chunks"] == 1
            assert [message for message in sent if message["type"] not in {"playback", "playback_position"}] == [
                {"type": "end"}
            ]

    terminals = [
        ("assistant", {"type": "error", "message": "early reject"}, "server_error", "early reject"),
        ("assistant", {"type": "call_ended", "reason": "assistant_request"}, "server_end", None),
        ("caller", {"toolCall": {"functionCalls": [{"id": "early-end", "name": "hang_up"}]}}, "caller_hang_up", None),
        ("caller", RuntimeError("receiver failed"), "task_failure", "receiver failed"),
        ("caller", None, "task_closed", "caller_receiver"),
    ]
    for terminal in terminals if phase == "before_audio" else terminals[:1]:
        asyncio.run(measure(terminal))


QUESTION = {"type": "transcript", "speaker": "assistant", "text": "Перезвоню вам сегодня. Всё верно?"}


@pytest.mark.parametrize(
    ("events", "caller_spoke", "premature"),
    [
        ([QUESTION], False, True),
        ([QUESTION], True, False),
        ([QUESTION, {"type": "transcript", "speaker": "user", "text": "Да"}], False, False),
        ([QUESTION, {"type": "transcript", "speaker": "caller", "text": "Да"}], False, False),
        ([{"type": "transcript", "speaker": "assistant", "text": "Готово, перезвоним сегодня."}], False, False),
        ([], False, False),
    ],
)
def test_a_hang_up_over_an_unanswered_question_is_premature(events, caller_spoke, premature):
    assert bridge.premature_hang_up(events, caller_spoke) is premature


@pytest.mark.parametrize(
    ("now", "tomorrow"),
    [
        (datetime(2026, 10, 15, 8, 0, tzinfo=ZoneInfo("Europe/Moscow")), "16.10.2026"),
        (datetime(2026, 12, 31, 23, 59, tzinfo=ZoneInfo("Europe/Moscow")), "01.01.2027"),
    ],
)
async def test_capture_caller_leaves_callback_completion_to_the_assistant(monkeypatch, now, tomorrow):
    observed = []

    async def inspect_run(auth, assistant_id, instructions, caller, beats, telephony, snr_db):
        frame = caller.start_frame(instructions, True)
        observed.append((instructions, frame, beats, telephony, snr_db))
        return bridge.BridgeRun()

    monkeypatch.setattr(capture, "bridge_run", inspect_run)
    for provider in ("gemini", "openai", "live"):
        for name in ("phone-plain", "time-tomorrow-afternoon", "surname-plain"):
            case = next(case for case in capture.CASES if case.name == name)
            await capture.run_bridge_for(case, {}, "assistant", provider, "test", "medium", False, None, now)
            instructions, frame, beats, telephony, snr_db = observed[-1]
            assert now.isoformat() in instructions
            assert tomorrow in instructions
            assert case.goal in instructions
            setup = frame["setup"] if provider == "gemini" else frame["session"]
            tools = setup.get("tools", [])
            no_hangup = provider == "live" or name != "surname-plain"
            assert bool(tools) is not no_hangup
            assert (bridge.FREE_PREAMBLE_NO_HANGUP in instructions) is no_hangup
            if no_hangup:
                assert "Достигнув своей цели — попрощайся." in instructions
            if name != "surname-plain":
                assert "молча дождись вопроса или результата" in instructions
                assert "сделай это при диктовке своих данных" in instructions
            assert (beats, telephony, snr_db) == ([], False, None)


@pytest.mark.parametrize("provider", ["gemini", "openai"])
async def test_capture_rejects_an_unoffered_caller_hangup(monkeypatch, provider):
    assistant = Socket([{"type": "audio", "audio": base64.b64encode(b"greeting").decode()}])
    message = (
        {"toolCall": {"functionCalls": [{"id": "early", "name": "hang_up", "args": {}}]}}
        if provider == "gemini"
        else {"type": "response.function_call_arguments.done", "name": "hang_up", "call_id": "early"}
    )
    caller_socket = Socket([message])
    connect_pair(monkeypatch, assistant, caller_socket)
    case = next(case for case in capture.CASES if case.name == "time-tomorrow-afternoon")
    run = await asyncio.wait_for(
        capture.run_bridge_for(
            case,
            {"Authorization": "Bearer test"},
            "assistant",
            provider,
            "test",
            "medium",
            False,
            None,
            datetime(2026, 10, 15, 8, 0, tzinfo=ZoneInfo("Europe/Moscow")),
        ),
        2,
    )
    assert run.termination["type"] == "task_failure"
    assert run.error == "caller_receiver: ValueError: QA caller invoked an unoffered hang_up tool"
    assert not any(event["type"] == "caller_hang_up" for event in run.events)


class TellingSocket(Socket):
    def __init__(self, messages, told):
        super().__init__(messages)
        self.told = told

    async def __aiter__(self):
        async for message in super().__aiter__():
            yield message
            if json.loads(message).get("type") == "transcript":
                self.told.set()


class GatedSocket(Socket):
    def __init__(self, messages, gate):
        super().__init__(messages)
        self.gate = gate

    async def __aiter__(self):
        await self.gate.wait()
        async for message in super().__aiter__():
            yield message


def test_the_first_hang_up_over_an_unanswered_question_is_declined_and_the_second_is_honoured(monkeypatch):
    told = asyncio.Event()
    early = {"toolCall": {"functionCalls": [{"id": "early", "name": "hang_up", "args": {}}]}}
    again = {"toolCall": {"functionCalls": [{"id": "again", "name": "hang_up", "args": {}}]}}
    assistant = TellingSocket([{"type": "audio", "audio": base64.b64encode(b"greeting").decode()}, QUESTION], told)
    gemini = GatedSocket([early, again], told)
    to_caller = []
    gemini.on_send = to_caller.append
    real_sleep = asyncio.sleep

    async def fast_sleep(_seconds):
        await real_sleep(0)

    async def quiet(*_args):
        await real_sleep(0)
        return True

    connect_pair(monkeypatch, assistant, gemini)
    monkeypatch.setattr(bridge, "wait_quiet", quiet)
    patch_sleep(monkeypatch, fast_sleep)
    run = asyncio.run(
        asyncio.wait_for(
            bridge.bridge_run({"Authorization": "Bearer test"}, "test", "unchanged goal", GEMINI, [], False, None),
            2,
        )
    )

    declined = [event for event in run.events if event["type"] == "caller_hang_up_declined"]
    assert [event["call"]["id"] for event in declined] == ["early"]
    responses = [message["toolResponse"] for message in to_caller if "toolResponse" in message]
    assert responses == [
        {
            "functionResponses": [
                {"id": "early", "name": "hang_up", "response": {"error": bridge.HANG_UP_DECLINED}},
            ]
        }
    ]
    assert run.termination["type"] == "caller_hang_up"
    assert run.termination["call"]["id"] == "again"


def test_a_flushed_hang_up_is_the_termination_even_when_the_drain_finishes_first(monkeypatch):
    hangup = {"toolCall": {"functionCalls": [{"id": "bye", "name": "hang_up", "args": {}}]}}
    assistant = Socket([{"type": "audio", "audio": base64.b64encode(b"greeting").decode()}])
    gemini = Socket([audio_message(b"\x01\x02" * 20, True), hangup])
    real_sleep = asyncio.sleep

    async def slow_poll(_seconds):
        await real_sleep(0.01 if asyncio.current_task().get_name() == "caller_receiver" else 0)

    async def quiet(*_args):
        await real_sleep(0)
        return True

    connect_pair(monkeypatch, assistant, gemini)
    monkeypatch.setattr(bridge, "wait_quiet", quiet)
    patch_sleep(monkeypatch, slow_poll)
    run = asyncio.run(
        asyncio.wait_for(
            bridge.bridge_run({"Authorization": "Bearer test"}, "test", "unchanged goal", GEMINI, [], False, None),
            2,
        )
    )

    assert run.error is None
    assert run.termination["type"] == "caller_hang_up"
    assert run.termination["call"]["id"] == "bye"
    assert not any(event["type"] == "task_closed" for event in run.events)


def test_a_caller_who_speaks_and_hangs_up_is_heard_before_the_line_closes(monkeypatch):
    words = b"\x01\x02" * (bridge.FRAME_BYTES + 40)
    spoken = {
        "serverContent": {
            "modelTurn": {"parts": [{"inlineData": {"data": base64.b64encode(words).decode()}}]},
            "outputTranscription": {"text": "Да, всё верно. Спасибо."},
        }
    }
    hangup = {"toolCall": {"functionCalls": [{"id": "bye", "name": "hang_up", "args": {}}]}}

    run, sent = asyncio.run(observed_bridge(monkeypatch, [], [spoken, hangup], lambda *_args: None))

    audio = [base64.b64decode(message["audio"]) for message in sent if message.get("type") == "audio"]
    forwarded = b"".join(audio)
    assert words in forwarded
    assert sent.index({"type": "end"}) > max(
        index for index, message in enumerate(sent) if message.get("type") == "audio"
    )
    [requested] = [event for event in run.events if event["type"] == "caller_hang_up_requested"]
    assert requested["call"]["id"] == "bye"
    assert requested["buffered_audio_bytes"] + requested["queued_audio_chunks"] > 0
    assert run.termination["type"] == "caller_hang_up"
    assert run.termination["call"]["id"] == "bye"
    assert (run.termination["queued_audio_chunks"], run.termination["buffered_audio_bytes"]) == (0, 0)
    assert run.termination["at"] >= requested["at"]
