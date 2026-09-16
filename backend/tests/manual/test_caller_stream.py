import asyncio
import base64
import json
import sys
from unittest.mock import AsyncMock

import numpy as np
import pytest
from tests.manual import check_data_capture as capture
from tests.manual import check_turn_taking as tapes
from tests.manual import probe_realtime_caller as bridge
from tests.manual._caller_stream import (
    FRAME_BYTES,
    MAX_BUFFER_BYTES,
    PCM_RATE,
    AudioBuffer,
    CallerModel,
    StreamingPhoneAudio,
    live_caller_cost,
    live_session_start,
    live_transcript_events,
)


@pytest.mark.parametrize("scenario_name", ["actor", "think_pause", "clip_hesitant_open_verb"])
@pytest.mark.parametrize(
    "events,expected,clip_expected",
    [
        ([(1.5, "user_off"), (4.0, "audio")], "PASS", "PASS"),
        ([(1.5, "audio"), (4.0, "audio")], "FAIL", "FAIL"),
        ([], "NO-REPLY", "NO-REPLY"),
        ([(0.5, "audio")], "NO-REPLY", "FAIL"),
        ([(0.5, "audio"), (4.0, "audio")], "PASS", "FAIL"),
    ],
)
def test_pause_scorers_require_an_answer_without_mistaking_acoustic_silence_for_a_turn(
    scenario_name,
    events,
    expected,
    clip_expected,
):
    marks = {"a0.speech_start": 0.2, "a0.gap_start": 1.0, "a0.gap_end": 2.0, "a0.speech_end": 3.0}
    if scenario_name == "actor":
        scenario = next(case for case in bridge.BEAT_SCENARIOS if case.name == "think_pause")
        metric, value = scenario.stresses, bridge._score_beat(scenario.stresses, events, marks)
    else:
        tape = next(case for case in tapes.TAPES if case.label == scenario_name)
        metric, value = tapes._score(tape, events, marks, [])
    assert tapes._verdict(metric, value) == (clip_expected if scenario_name == "clip_hesitant_open_verb" else expected)


def test_pause_text_scoring_requires_a_reply_and_rejects_an_unheard_interim_answer():
    tape = next(case for case in tapes.TAPES if case.label == "think_pause_text")
    marks = {"a0.gap_start": 1.0, "a0.speech_end": 3.0}
    for events, texts, expected in [
        ([], [], "NO-REPLY"),
        ([], [(1.5, "assistant", "Уточните услугу")], "FAIL"),
        ([(4.0, "audio")], [(4.0, "assistant", "Маникюр стоит 1500 рублей")], "PASS"),
    ]:
        assert tapes._verdict(*tapes._score(tape, events, marks, texts)) == expected


def test_each_actor_beat_has_a_shared_tape_verdict():
    marks = {"a0.speech_end": 3.0, "a0.gap_start": 1.0, "a0.gap_end": 2.0, "a0.barge_start": 3.5}
    events = [(4.0, "audio"), (4.2, "audio"), (4.1, "user_on")]
    for scenario in bridge.BEAT_SCENARIOS:
        value = bridge._score_beat(scenario.stresses, events, marks)
        verdict = tapes._verdict(scenario.stresses, value)
        assert verdict == "PASS", scenario.name


def test_streaming_codec_preserves_samples_and_is_not_an_utterance_buffer():
    samples = np.arange(PCM_RATE)
    pcm = (12000 * np.sin(samples * 2 * np.pi * 440 / PCM_RATE)).astype(np.int16).tobytes()
    stream = StreamingPhoneAudio(None, 7)
    chunks = [stream.process(pcm[offset : offset + FRAME_BYTES], False) for offset in range(0, len(pcm), FRAME_BYTES)]
    assert any(chunks[:3])
    chunks.append(stream.process(b"", True))
    whole = StreamingPhoneAudio(None, 7).process(pcm, True)
    assert b"".join(chunks) == whole
    assert len(whole) == len(pcm)
    for frequency, maximum, minimum in [(6000, 100, 0), (440, 15000, 8000)]:
        tone = (12000 * np.sin(samples * 2 * np.pi * frequency / PCM_RATE)).astype(np.int16).tobytes()
        output = np.frombuffer(StreamingPhoneAudio(None, 7).process(tone, True), dtype=np.int16).astype(float)
        assert minimum <= np.sqrt(np.mean(output[1000:-1000] ** 2)) < maximum


def test_noise_is_reproducible_per_session_and_does_not_generate_speech_from_silence():
    pcm = np.full(960, 4000, dtype=np.int16).tobytes()
    assert StreamingPhoneAudio(12, 7).process(pcm, True) == StreamingPhoneAudio(12, 7).process(pcm, True)
    assert StreamingPhoneAudio(12, 7).process(pcm, True) != StreamingPhoneAudio(12, 8).process(pcm, True)
    assert not any(StreamingPhoneAudio(12, 7).process(bytes(FRAME_BYTES), True))


def test_audio_buffer_preserves_order_tail_and_bounds_backlog():
    buffer = AudioBuffer()
    pcm = b"\x01\x02" * (FRAME_BYTES + 20)
    for offset in range(0, len(pcm), 14):
        buffer.append(pcm[offset : offset + 14])
    assert buffer.frame() + buffer.frame() + buffer.frame() == pcm.ljust(FRAME_BYTES * 3, b"\0")
    assert buffer.frame() == bytes(FRAME_BYTES)
    with pytest.raises(ValueError):
        buffer.append(b"a")
    with pytest.raises(BufferError):
        buffer.append(bytes(MAX_BUFFER_BYTES + 2))
    assert not buffer.pending
    buffer.append(b"\x01\x02")
    assert buffer.clear() == 2
    assert buffer.frame() == bytes(FRAME_BYTES)


def test_live_usage_is_final_cumulative_seconds_not_tokens_or_summed_snapshots():
    updates = [{"type": "session.usage.updated", "usage": {"seconds": n}} for n in (0, 12, 30)]
    assert live_caller_cost(updates) is None
    assert live_caller_cost([*updates, {"type": "session.closed", "usage": {"seconds": 60}}]) == 0.05
    for invalid in (None, -1, True, float("nan"), float("inf"), 20, "60"):
        assert live_caller_cost([*updates, {"type": "session.closed", "usage": {"seconds": invalid}}]) is None
    assert live_caller_cost([{"type": "session.closed", "usage": {"seconds": 0}}]) == 0
    assert live_caller_cost([{"type": "response.event"}, {"type": "session.closed", "usage": {"seconds": 60}}]) is None


def test_live_fragments_keep_exact_text_and_timeline_without_claiming_completed_turns():
    events = [
        {"type": "session.output_transcript.delta", "delta": delta, "start_ms": start, "end_ms": end, "at": at}
        for delta, start, end, at in [("Мне", 100, 300, 5.1), (" нужно", 300, 500, 5.2), (" нужно", 700, 900, 5.4)]
    ]
    rows = live_transcript_events(events)
    assert "".join(row["text"] for row in rows) == "Мне нужно нужно"
    assert all(row["fragment"] and "sequence" not in row for row in rows)
    assert [(row["start_ms"], row["end_ms"]) for row in rows] == [(100, 300), (300, 500), (700, 900)]
    session = live_session_start("Синтетический клиент", "cedar")["session"]
    assert session["instructions"] == "Синтетический клиент"
    assert session["store"] is False
    assert session["delegation"] == {"type": "client"}
    assert session["model"] == CallerModel.LIVE


class Socket:
    def __init__(self, messages):
        self.messages = asyncio.Queue()
        for message in messages:
            self.messages.put_nowait(message)
        self.sent = []
        self.on_send = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def __aiter__(self):
        while True:
            message = await self.messages.get()
            if message is None:
                return
            yield json.dumps(message)

    async def send(self, raw):
        message = json.loads(raw)
        self.sent.append(message)
        if self.on_send:
            self.on_send(message)


@pytest.mark.parametrize("terminal", [None, {"type": "session.closed", "usage": {"seconds": 0}}])
async def test_live_smoke_uses_selected_protocol_and_requires_terminal_usage(monkeypatch, terminal):
    monkeypatch.setattr(bridge.CONFIG, "OPENAI_API_KEY", "fixture")
    socket = Socket([{"type": "session.started"}, terminal])
    urls = []

    def connect(url, **_kwargs):
        urls.append(url)
        return socket

    monkeypatch.setattr(bridge.websockets, "connect", connect)
    assert await bridge._smoke("medium", CallerModel.LIVE) == (0 if terminal else 1)
    assert urls == [bridge.LIVE_WS_URL]
    assert socket.sent == [
        live_session_start("Ты синтетический клиент для проверки связи", bridge.CALLER_VOICE),
        {"type": "session.close"},
    ]


async def test_live_bridge_streams_before_any_done_event_listens_while_speaking_and_finalizes(monkeypatch):
    pcm = np.full(FRAME_BYTES // 2 * 4, 5000, dtype=np.int16).tobytes()
    assistant = Socket([{"type": "audio", "audio": base64.b64encode(pcm).decode()}])
    caller = Socket(
        [
            {"type": "session.started", "session": {"id": "live_u1_test"}},
            {"type": "session.output_audio.delta", "delta": base64.b64encode(pcm).decode()},
            {"type": "session.output_transcript.delta", "delta": "Поправка", "start_ms": 0, "end_ms": 300},
            {"type": "session.usage.updated", "usage": {"seconds": 1}},
        ]
    )
    delivered = []

    def receive_audio(message):
        if message["type"] == "audio" and any(base64.b64decode(message["audio"])):
            delivered.append(message)
            if len(delivered) == 3:
                assistant.messages.put_nowait(
                    {
                        "type": "call_ended",
                        "reason": "assistant_request",
                        "compensations": {},
                    }
                )

    def caller_receive(message):
        if message["type"] == "session.close":
            caller.messages.put_nowait({"type": "session.closed", "reason": "close_requested", "usage": {"seconds": 2}})

    assistant.on_send = receive_audio
    caller.on_send = caller_receive
    monkeypatch.setattr(
        bridge.websockets,
        "connect",
        lambda url, **_kwargs: assistant if "/playground/" in url else caller,
    )
    monkeypatch.setattr(bridge, "_wait_quiet", AsyncMock(return_value=True))
    existing = asyncio.all_tasks()
    run = await asyncio.wait_for(
        bridge._bridge(
            {"Authorization": "Bearer fixture"},
            "qa",
            "Клиент",
            "medium",
            "free",
            [],
            True,
            12,
            [],
            CallerModel.LIVE,
        ),
        4,
    )
    assert run.error is None
    assert len(delivered) == 3
    assert any(
        message["type"] == "session.input_audio.append" and any(base64.b64decode(message["audio"]))
        for message in caller.sent
    )
    assert run.caller_usd == pytest.approx(2 / 60 * 0.05)
    assert run.caller_events[-1]["type"] == "session.closed"
    assert "caller: Поправка" in run.conv.dialogue
    assert not {"response.create", "input_audio_buffer.commit"} & {message["type"] for message in caller.sent}
    assert not asyncio.all_tasks() - existing


@pytest.mark.parametrize(
    "close_frame",
    [None, {"type": "session.closed", "reason": "close_requested", "usage": {"seconds": 7}}],
)
async def test_live_close_without_final_usage_is_incomplete_and_does_not_leak_tasks(monkeypatch, close_frame):
    assistant = Socket([{"type": "call_ended", "reason": "assistant_request", "compensations": {}}])
    caller = Socket(
        [
            {"type": "session.started", "session": {"id": "live_u1_test"}},
            {"type": "session.usage.updated", "usage": {"seconds": 3}},
        ]
    )

    def close(message):
        if message["type"] == "session.close":
            caller.messages.put_nowait(close_frame)

    caller.on_send = close
    monkeypatch.setattr(
        bridge.websockets,
        "connect",
        lambda url, **_kwargs: assistant if "/playground/" in url else caller,
    )
    monkeypatch.setattr(bridge, "LIVE_CLOSE_TIMEOUT", 0.01)
    existing = asyncio.all_tasks()
    run = await bridge._bridge(
        {"Authorization": "Bearer fixture"},
        "qa",
        "Клиент",
        "medium",
        "free",
        [],
        False,
        None,
        [],
        CallerModel.LIVE,
    )
    assert not asyncio.all_tasks() - existing
    if close_frame:
        assert run.error is None
        assert run.caller_usd == pytest.approx(7 / 60 * 0.05)
    else:
        assert run.error == "GPT-Live final usage was not confirmed"
        assert run.caller_usd is None
    assert run.caller_events[1]["usage"]["seconds"] == 3


async def test_cancellation_during_live_finalization_still_drains_children(monkeypatch):
    assistant = Socket([{"type": "call_ended", "reason": "assistant_request", "compensations": {}}])
    caller = Socket([{"type": "session.started", "session": {"id": "live_u1_test"}}])
    closing = asyncio.Event()

    def close(message):
        if message["type"] == "session.close":
            closing.set()

    caller.on_send = close
    monkeypatch.setattr(
        bridge.websockets,
        "connect",
        lambda url, **_kwargs: assistant if "/playground/" in url else caller,
    )
    existing = asyncio.all_tasks()
    task = asyncio.create_task(
        bridge._bridge(
            {"Authorization": "Bearer fixture"},
            "qa",
            "Клиент",
            "medium",
            "free",
            [],
            False,
            None,
            [],
            CallerModel.LIVE,
        )
    )
    await asyncio.wait_for(closing.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not asyncio.all_tasks() - existing


async def test_live_rejects_beat_or_tool_contracts_before_connecting(monkeypatch):
    connect = AsyncMock()
    monkeypatch.setattr(bridge.websockets, "connect", connect)
    for mode, tools in [("beat", []), ("free", [bridge.HANG_UP_TOOL])]:
        with pytest.raises(ValueError):
            await bridge._bridge({}, "qa", "Клиент", "medium", mode, [], False, None, tools, CallerModel.LIVE)
    connect.assert_not_called()


def test_capture_rejects_an_ignored_model_override(monkeypatch, capsys):
    run = AsyncMock(return_value=0)
    monkeypatch.setattr(capture, "main_async", run)
    for caller in ("openai", "live"):
        monkeypatch.setattr(sys, "argv", ["check_data_capture", "--caller", caller, "--caller-model", "gpt-live-1"])
        with pytest.raises(SystemExit) as exited:
            capture.main()
        assert exited.value.code == 2
        assert "only with --caller gemini" in capsys.readouterr().err
    run.assert_not_awaited()
