import asyncio
import base64
import json
import sys
from unittest.mock import AsyncMock

import numpy as np
import pytest

from tests.manual import _caller_bridge as bridge
from tests.manual import _web_call as web_call
from tests.manual import check_data_capture as capture
from tests.manual import check_turn_taking as tapes
from tests.manual import probe_realtime_caller as probe
from tests.manual._caller_stream import (
    FRAME_BYTES,
    PCM_RATE,
    AudioBuffer,
    CallerCoach,
    CallerModel,
    StreamingPhoneAudio,
    live_caller_cost,
    live_coach_cost,
    live_session_start,
    live_transcript_events,
    record_pcm,
)
from tests.manual._turn_scores import grade

LIVE = bridge.RealtimeCaller(CallerModel.LIVE, "medium", (), CallerCoach.OFF)


@pytest.mark.parametrize(
    "counts,verdict", [([], 1), ([(0, 0)], 1), ([(4, 5)], 1), ([(5, 5)], 0), ([(5, 5), (0, 1)], 1)]
)
def test_caller_rate_report_fails_every_missing_or_failed_attempt(counts, verdict):
    assert (
        probe._print_suite_rates(
            "test", [(str(index), passed, total, None) for index, (passed, total) in enumerate(counts)]
        )
        == verdict
    )


def connect_pair(monkeypatch, assistant, caller_socket):
    monkeypatch.setattr(
        web_call.websockets,
        "connect",
        lambda url, **_kwargs: assistant if "/api/playground/" in url else caller_socket,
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
        scenario = next(case for case in probe.BEAT_SCENARIOS if case.name == "think_pause")
        metric, value = scenario.stresses, probe._score_beat(scenario.stresses, events, marks)
    else:
        tape = next(case for case in tapes.TAPES if case.label == scenario_name)
        metric, value = tapes._score(tape, events, marks, [])
    assert grade(metric, value) == (clip_expected if scenario_name == "clip_hesitant_open_verb" else expected)


def test_pause_text_scoring_requires_a_reply_and_rejects_an_unheard_interim_answer():
    tape = next(case for case in tapes.TAPES if case.label == "think_pause_text")
    marks = {"a0.gap_start": 1.0, "a0.speech_end": 3.0}
    for events, texts, expected in [
        ([], [], "NO-REPLY"),
        ([], [(1.5, "assistant", "Уточните услугу")], "FAIL"),
        ([(4.0, "audio")], [(4.0, "assistant", "Маникюр стоит 1500 рублей")], "PASS"),
    ]:
        assert grade(*tapes._score(tape, events, marks, texts)) == expected


def test_each_actor_beat_has_a_shared_tape_verdict():
    marks = {"a0.speech_end": 3.0, "a0.gap_start": 1.0, "a0.gap_end": 2.0, "a0.barge_start": 4.0}
    events = [(4.0, "audio"), (4.2, "audio"), (4.1, "user_on")]
    for scenario in probe.BEAT_SCENARIOS:
        value = probe._score_beat(scenario.stresses, events, marks)
        verdict = grade(scenario.stresses, value)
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
    buffer = AudioBuffer(60)
    pcm = b"\x01\x02" * (FRAME_BYTES + 20)
    for offset in range(0, len(pcm), 14):
        buffer.append(pcm[offset : offset + 14], None)
    assert b"".join(buffer.frame(i * 0.04) for i in range(3)) == pcm.ljust(FRAME_BYTES * 3, b"\0")
    assert buffer.frame(0.12) == bytes(FRAME_BYTES)
    with pytest.raises(ValueError):
        buffer.append(b"a", None)
    with pytest.raises(BufferError):
        buffer.append(bytes(PCM_RATE * 2 * 60 + 2), None)
    assert not buffer.pending
    buffer.append(b"\x01\x02", None)
    assert buffer.clear() == 2
    assert buffer.frame(0.16) == bytes(FRAME_BYTES)


def test_playback_backlog_uses_the_run_budget_without_losing_a_long_answer():
    buffer = AudioBuffer(60)
    pcm = b"\x01\x02" * PCM_RATE * 45
    buffer.append(pcm, None)
    assert b"".join(buffer.frame(i * 0.04) for i in range(45 * 1000 // 40)) == pcm
    assert not buffer.pending
    for seconds in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            AudioBuffer(seconds)


def test_playback_frame_spans_follow_item_pcm_without_padding_or_discarded_bytes():
    buffer = AudioBuffer(2)
    half = FRAME_BYTES // 2
    target = bytes(half)
    later = b"\xe8\x03" * (half // 2)
    buffer.append(target, "target")
    buffer.append(later + b"\x01\x00", "later")
    assert buffer.frame(20) == target + later
    spans = buffer.frame_spans
    assert spans == [("target", 0, half), ("later", half, half)]
    assert buffer.played == {"target": half, "later": half}
    assert buffer.frame(20.04) == b"\x01\x00" + bytes(FRAME_BYTES - 2)
    assert buffer.frame_spans == [("later", 0, 2)]
    assert spans == [("target", 0, half), ("later", half, half)]
    assert buffer.frame(20.08) == bytes(FRAME_BYTES)
    assert buffer.frame_spans == []
    buffer.append(later, "discarded")
    buffer.append(target, None)
    assert buffer.discard_items({"discarded"}) == half
    assert buffer.frame(20.12) == bytes(FRAME_BYTES)
    assert buffer.frame_spans == [(None, 0, half)]
    buffer.append(later, "cleared")
    assert buffer.clear() == half
    assert buffer.frame(20.16) == bytes(FRAME_BYTES)
    assert buffer.frame_spans == []


def test_playback_drain_follows_actual_frames_streamed_arrivals_and_discard():
    buffer = AudioBuffer(2)
    first = b"\x01\x02" * (FRAME_BYTES // 2)
    tail = b"\x03\x04" * 240
    buffer.append(first + tail, None)
    assert not buffer.drained(20)
    assert buffer.frame(20) == first
    assert not buffer.drained(30)
    assert buffer.frame(30) == tail.ljust(FRAME_BYTES, b"\0")
    assert not buffer.drained(30.009)
    assert buffer.drained(30.011)
    buffer.append(first, None)
    assert not buffer.drained(31)
    assert buffer.clear() == len(first)
    assert buffer.drained(31)
    assert buffer.frame(31) == bytes(FRAME_BYTES)
    for invalid in (-1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            buffer.frame(invalid)


def test_recording_preserves_clock_gaps_and_never_overwrites_sent_frames():
    recording = bytearray()
    first = b"\x01\x02" * (FRAME_BYTES // 2)
    second = b"\x03\x04" * (FRAME_BYTES // 2)
    assert record_pcm(recording, first, 0) == 0
    assert record_pcm(recording, second, 1) == PCM_RATE * 2
    assert recording == first + bytes(PCM_RATE * 2 - len(first)) + second
    offset = len(recording)
    assert record_pcm(recording, first, 1.01) == offset
    assert recording[offset:] == first
    for pcm, elapsed in [(b"x", 0), (b"", -1), (b"", float("inf"))]:
        with pytest.raises(ValueError):
            record_pcm(recording, pcm, elapsed)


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
    session = live_session_start("Синтетический клиент", "cedar", CallerCoach.OFF)["session"]
    assert session["instructions"] == "Синтетический клиент"
    assert session["store"] is False
    assert session["delegation"] == {"type": "client"}
    assert session["model"] == CallerModel.LIVE


def test_coach_has_only_the_private_agenda_and_usage_requires_each_terminal_response():
    session = live_session_start("Исправь девять на двенадцать", "cedar", CallerCoach.MANAGED)["session"]
    config = session["delegation"]["responses"]
    assert config["tools"] == [] and config["tool_choice"] == "none"
    assert "Исправь девять на двенадцать" in config["instructions"]
    created = {
        "type": "session.delegation.created",
        "delegation": {"id": "item_coach_1", "target": "responses", "response_id": "resp_coach_1"},
    }
    completed = {
        "type": "response.event",
        "delegation_id": "item_coach_1",
        "event": {
            "type": "response.completed",
            "response": {
                "id": "resp_coach_1",
                "model": config["model"],
                "usage": {
                    "input_tokens": 1000,
                    "input_tokens_details": {"cached_tokens": 200, "cache_write_tokens": 0},
                    "output_tokens": 100,
                },
            },
        },
    }
    assert live_coach_cost([]) == 0
    assert live_coach_cost([created]) is None
    assert config["model"] == "gpt-6-luna"
    assert live_coach_cost([created, completed, completed]) == pytest.approx(0.000132)
    assert live_coach_cost([completed]) is None
    completed["event"]["response"]["usage"]["input_tokens_details"]["cache_write_tokens"] = 100
    assert live_coach_cost([created, completed]) == pytest.approx(0.0001345)
    completed["event"]["response"]["usage"]["input_tokens_details"]["cached_tokens"] = 1001
    assert live_coach_cost([created, completed]) is None


@pytest.mark.parametrize(
    "coach,failed", [(CallerCoach.OFF, False), (CallerCoach.MANAGED, False), (CallerCoach.MANAGED, True)]
)
async def test_coaching_events_never_execute_tools_or_block_continuous_audio(monkeypatch, coach, failed):
    pcm = np.full(FRAME_BYTES // 2 * 4, 5000, dtype=np.int16).tobytes()
    assistant = Socket([])
    caller = Socket(
        [
            {"type": "session.started"},
            {
                "type": "session.delegation.created",
                "delegation": {"id": "item_qa_coach", "target": "responses", "response_id": "resp_qa_coach"},
            },
            {
                "type": "response.event",
                "delegation_id": "item_qa_coach",
                "event": {
                    "type": "response.output_item.done",
                    "item": {"type": "function_call" if failed else "message"},
                },
            },
            {"type": "session.output_audio.delta", "delta": base64.b64encode(pcm).decode()},
            {
                "type": "response.event",
                "delegation_id": "item_qa_coach",
                "event": {
                    "type": "response.completed",
                    "response": {
                        "id": "resp_qa_coach",
                        "model": "gpt-6-luna",
                        "usage": {
                            "input_tokens": 10,
                            "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
                            "output_tokens": 5,
                        },
                    },
                },
            },
        ]
    )

    def finish(message):
        if message["type"] == "audio" and any(base64.b64decode(message["audio"])):
            assistant.messages.put_nowait({"type": "call_ended", "reason": "assistant_request"})

    def close(message):
        if message["type"] == "session.close":
            caller.messages.put_nowait({"type": "session.closed", "usage": {"seconds": 2}})

    assistant.on_send, caller.on_send = finish, close
    connect_pair(monkeypatch, assistant, caller)
    before = asyncio.all_tasks()
    run = await asyncio.wait_for(
        bridge.bridge_run(
            {"Authorization": "Bearer fixture"},
            "qa",
            "Синтетический клиент",
            bridge.RealtimeCaller(CallerModel.LIVE, "medium", (), coach),
            [],
            False,
            None,
        ),
        3,
    )
    assert bool(run.error) == (failed or coach == CallerCoach.OFF)
    if not failed and coach == CallerCoach.MANAGED:
        assert any(frame["direction"] == "caller" and frame["rms"] > 100 for frame in run.audio_frames)
        assert run.caller_coach_usd == pytest.approx(0.0000035)
        assert run.caller_usd == pytest.approx(run.caller_voice_usd + run.caller_coach_usd)
    assert not asyncio.all_tasks() - before


async def test_fidelity_setup_failure_keeps_the_planned_denominator_without_starting_a_call(monkeypatch, tmp_path):
    def fail_setup(_auth):
        raise RuntimeError("fixture unavailable")

    monkeypatch.setattr(probe, "setup_team", fail_setup)
    monkeypatch.setattr(probe, "frozen_sources", lambda: {})
    call = AsyncMock()
    monkeypatch.setattr(probe, "bridge_run", call)
    output = tmp_path / "bank"
    config = probe.RunConfig(
        [],
        "medium",
        2,
        False,
        False,
        None,
        CallerModel.LIVE,
        CallerCoach.OFF,
        output,
        True,
        False,
    )
    assert await probe._run_fidelity("http://localhost:8000", {}, config) == 1
    bank = json.loads((output / "bank.json").read_text())
    assert len(bank["planned"]) == 16
    assert all(attempt["status"] == "unstarted" for attempt in bank["planned"])
    assert bank["setup_error"] == "RuntimeError: fixture unavailable"
    call.assert_not_awaited()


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
        if message.get("type") == "end":
            self.messages.put_nowait(None)


@pytest.mark.parametrize("terminal", [None, {"type": "session.closed", "usage": {"seconds": 0}}])
async def test_live_smoke_uses_selected_protocol_and_requires_terminal_usage(monkeypatch, terminal):
    monkeypatch.setattr(probe.CONFIG, "OPENAI_API_KEY", "fixture")
    socket = Socket([{"type": "session.started"}, terminal])
    urls = []

    def connect(url, **_kwargs):
        urls.append(url)
        return socket

    monkeypatch.setattr(probe.websockets, "connect", connect)
    assert await probe._smoke("medium", CallerModel.LIVE) == (0 if terminal else 1)
    assert urls == [probe.LIVE_WS_URL]
    assert socket.sent == [
        live_session_start("Ты синтетический клиент для проверки связи", probe.CALLER_VOICE, CallerCoach.OFF),
        {"type": "session.close"},
    ]


@pytest.mark.parametrize("cancel", ["speech", "late_terminal"])
async def test_realtime_cancellation_discards_only_unheard_owned_audio(monkeypatch, cancel):
    first = b"\xe8\x03" * (FRAME_BYTES // 2)
    replacement = b"\xb8\x0b" * (FRAME_BYTES // 2)

    def delta(response, item, pcm):
        return {
            "type": "response.output_audio.delta",
            "response_id": response,
            "item_id": item,
            "delta": base64.b64encode(pcm).decode(),
        }

    assistant = Socket([{"type": "session.started"}])
    caller = Socket(
        [
            {"type": "response.created", "response": {"id": "resp_a"}},
            delta("resp_a", "item_a", first * 20),
        ]
    )
    sent = []

    def on_send(message):
        if message["type"] != "audio":
            return
        pcm = base64.b64decode(message["audio"])
        if not any(pcm):
            return
        sent.append(pcm)
        if len(sent) == 1:
            if cancel == "speech":
                caller.messages.put_nowait({"type": "input_audio_buffer.speech_started"})
            caller.messages.put_nowait({"type": "response.created", "response": {"id": "resp_b"}})
            caller.messages.put_nowait(delta("resp_b", "item_b", replacement * 4))
            caller.messages.put_nowait(
                {"type": "response.done", "response": {"id": "resp_a", "status": "cancelled", "usage": None}}
            )
            caller.messages.put_nowait(delta("resp_a", "item_a", first * 3))
            caller.messages.put_nowait(
                {"type": "response.done", "response": {"id": "resp_b", "status": "completed", "usage": None}}
            )
        if len(sent) == 5:
            assistant.messages.put_nowait({"type": "call_ended", "reason": "assistant_request"})

    assistant.on_send = on_send
    connect_pair(monkeypatch, assistant, caller)
    run = await asyncio.wait_for(
        bridge.bridge_run(
            {"Authorization": "Bearer fixture"},
            "qa",
            "Синтетический клиент",
            bridge.RealtimeCaller(CallerModel.REALTIME, "medium", (), CallerCoach.OFF),
            [],
            False,
            None,
        ),
        3,
    )
    assert run.error is None
    assert sent == [first, *([replacement] * 4)]
    assert run.caller_usage == [None, None]
    assert any(event["type"] == "caller_response_cancelled" for event in run.events)
    truncations = [message for message in caller.sent if message["type"] == "conversation.item.truncate"]
    assert len(truncations) == 1
    assert truncations[0]["item_id"] == "item_a" and truncations[0]["audio_end_ms"] == 40


async def test_bridge_sends_browser_playback_positions_for_only_heard_assistant_audio(monkeypatch):
    pcm = b"\x20\x03" * (FRAME_BYTES // 2)
    assistant = Socket(
        [
            {"type": "session.started"},
            {"type": "audio", "item_id": "item_readback", "audio": base64.b64encode(pcm * 25).decode()},
        ]
    )
    caller = Socket([])
    heard = []

    def receive(message):
        if message["type"] == "input_audio_buffer.append" and any(base64.b64decode(message["audio"])):
            heard.append(message)
            if len(heard) == 2:
                assistant.messages.put_nowait({"type": "stop_playback"})

    def stop(message):
        if message["type"] == "playback_position":
            assistant.messages.put_nowait({"type": "call_ended", "reason": "assistant_request"})

    caller.on_send, assistant.on_send = receive, stop
    connect_pair(monkeypatch, assistant, caller)
    run = await asyncio.wait_for(
        bridge.bridge_run(
            {"Authorization": "Bearer fixture"},
            "qa",
            "Синтетический клиент",
            bridge.RealtimeCaller(CallerModel.REALTIME, "medium", (), CallerCoach.OFF),
            [],
            False,
            None,
        ),
        3,
    )
    assert run.error is None
    assert len(heard) == 2
    positions = [message for message in assistant.sent if message["type"] == "playback_position"]
    assert positions == [{"type": "playback_position", "item_id": "item_readback", "played_ms": 80, "stopped": True}]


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
    connect_pair(monkeypatch, assistant, caller)
    monkeypatch.setattr(bridge, "wait_quiet", AsyncMock(return_value=True))
    existing = asyncio.all_tasks()
    run = await asyncio.wait_for(
        bridge.bridge_run({"Authorization": "Bearer fixture"}, "qa", "Клиент", LIVE, [], True, 12),
        4,
    )
    assert run.error is None
    assert len(delivered) == 3
    assert any(
        message["type"] == "session.input_audio.append" and any(base64.b64decode(message["audio"]))
        for message in caller.sent
    )
    assert run.caller_usd == pytest.approx(2 / 60 * 0.05)
    recorded = [frame for frame in run.audio_frames if frame["direction"] == "caller" and frame["rms"] > 1]
    assert [
        run.caller_audio_pcm[frame["recording_offset_bytes"] : frame["recording_offset_bytes"] + frame["bytes"]]
        for frame in recorded
    ] == [base64.b64decode(message["audio"]) for message in delivered]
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
    connect_pair(monkeypatch, assistant, caller)
    if close_frame is None:
        monkeypatch.setattr(bridge, "LIVE_CLOSE_TIMEOUT", 0.01)
    existing = asyncio.all_tasks()
    run = await bridge.bridge_run({"Authorization": "Bearer fixture"}, "qa", "Клиент", LIVE, [], False, None)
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
    connect_pair(monkeypatch, assistant, caller)
    existing = asyncio.all_tasks()
    task = asyncio.create_task(
        bridge.bridge_run({"Authorization": "Bearer fixture"}, "qa", "Клиент", LIVE, [], False, None)
    )
    await asyncio.wait_for(closing.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not asyncio.all_tasks() - existing


async def test_live_rejects_beat_or_tool_contracts_before_connecting(monkeypatch):
    connect = AsyncMock()
    monkeypatch.setattr(bridge.websockets, "connect", connect)
    monkeypatch.setattr(web_call.websockets, "connect", connect)
    armed = bridge.RealtimeCaller(CallerModel.LIVE, "medium", (bridge.HANG_UP_TOOL,), CallerCoach.OFF)
    for leg, beats in [
        (LIVE, [bridge.Ask("скажи привет", "")]),
        (armed, []),
        (bridge.GeminiCaller(bridge.GEMINI_CALLER_MODEL, True), [bridge.Ask("x", "")]),
    ]:
        with pytest.raises(ValueError):
            await bridge.bridge_run({}, "qa", "Клиент", leg, beats, False, None)
    connect.assert_not_called()


def test_capture_rejects_an_ignored_model_override(monkeypatch, capsys):
    run = AsyncMock(return_value=0)
    monkeypatch.setattr(capture, "main_async", run)
    for caller in ("openai", "live"):
        monkeypatch.setattr(
            sys,
            "argv",
            ["check_data_capture", "--caller", caller, "--caller-model", CallerModel.LIVE.value],
        )
        with pytest.raises(SystemExit) as exited:
            capture.main()
        assert exited.value.code == 2
        assert "only with --caller gemini" in capsys.readouterr().err
    run.assert_not_awaited()


def test_the_player_reports_utterances_the_way_the_widget_does():
    buffer = AudioBuffer(60)
    buffer.append(b"", "empty-item")
    assert buffer.take_transitions() == []
    chunk = b"\x01\x02" * (FRAME_BYTES // 2)
    buffer.append(chunk, "item-1")
    buffer.append(chunk, "item-1")
    assert buffer.take_transitions() == [{"type": "playback", "active": True}]
    buffer.frame(0.0)
    buffer.frame(0.04)
    assert buffer.take_transitions() == []
    buffer.frame(0.08)
    assert buffer.take_transitions() == [
        {"type": "playback_position", "item_id": "item-1", "played_ms": 80, "stopped": False},
        {"type": "playback", "active": False},
    ]

    buffer.append(chunk, "item-2")
    buffer.append(chunk, "item-2")
    buffer.frame(1.0)
    assert buffer.clear() == FRAME_BYTES
    assert buffer.take_transitions() == [
        {"type": "playback", "active": True},
        {"type": "playback_position", "item_id": "item-2", "played_ms": 40, "stopped": True},
        {"type": "playback", "active": False},
    ]

    buffer.append(chunk, None)
    buffer.frame(2.0)
    buffer.frame(2.04)
    assert buffer.take_transitions() == [{"type": "playback", "active": True}, {"type": "playback", "active": False}]

    buffer.append(chunk, "item-3")
    buffer.frame(3.0)
    buffer.append(chunk, "item-4")
    buffer.frame(3.04)
    buffer.frame(3.08)
    assert buffer.take_transitions() == [
        {"type": "playback", "active": True},
        {"type": "playback_position", "item_id": "item-3", "played_ms": 40, "stopped": False},
        {"type": "playback_position", "item_id": "item-4", "played_ms": 40, "stopped": False},
        {"type": "playback", "active": False},
    ]
    buffer.append(chunk, "item-4")
    buffer.frame(4.0)
    buffer.frame(4.04)
    assert buffer.take_transitions() == [
        {"type": "playback", "active": True},
        {"type": "playback_position", "item_id": "item-4", "played_ms": 80, "stopped": False},
        {"type": "playback", "active": False},
    ]
    buffer.append(chunk * 2, "item-4")
    buffer.frame(5.0)
    assert buffer.clear() == FRAME_BYTES
    assert buffer.take_transitions() == [
        {"type": "playback", "active": True},
        {"type": "playback_position", "item_id": "item-4", "played_ms": 120, "stopped": True},
        {"type": "playback", "active": False},
    ]
    buffer.append(chunk, "item-4")
    buffer.frame(6.0)
    buffer.frame(6.04)
    assert buffer.take_transitions() == [
        {"type": "playback", "active": True},
        {"type": "playback_position", "item_id": "item-4", "played_ms": 40, "stopped": False},
        {"type": "playback", "active": False},
    ]
    assert buffer.clear() == 0
    buffer.append(chunk, "item-4")
    buffer.frame(7.0)
    buffer.frame(7.04)
    assert buffer.take_transitions() == [
        {"type": "playback", "active": True},
        {"type": "playback_position", "item_id": "item-4", "played_ms": 40, "stopped": False},
        {"type": "playback", "active": False},
    ]


@pytest.mark.parametrize("stopped", [False, True])
def test_queued_native_and_platform_audio_keep_their_playback_owners(stopped):
    buffer = AudioBuffer(60)
    first = b"\x01\x02" * (FRAME_BYTES // 4)
    platform = b"\x03\x04" * (FRAME_BYTES // 2)
    last = b"\x05\x06" * (FRAME_BYTES // 4)
    buffer.append(first, "item-first")
    buffer.append(platform, None)
    buffer.append(last, "item-last")
    assert buffer.take_transitions() == [{"type": "playback", "active": True}]
    assert buffer.frame(0) == first + platform[: FRAME_BYTES // 2]
    assert buffer.take_transitions() == []
    if stopped:
        assert buffer.clear() == FRAME_BYTES
    else:
        assert buffer.frame(0.04) == platform[FRAME_BYTES // 2 :] + last
        assert buffer.take_transitions() == []
        assert buffer.frame(0.08) == bytes(FRAME_BYTES)
    assert buffer.take_transitions() == [
        {"type": "playback_position", "item_id": "item-first", "played_ms": 20, "stopped": stopped},
        {"type": "playback_position", "item_id": "item-last", "played_ms": 0 if stopped else 20, "stopped": stopped},
        {"type": "playback", "active": False},
    ]
    assert buffer.frame(0.12) == bytes(FRAME_BYTES)
    assert buffer.take_transitions() == []
