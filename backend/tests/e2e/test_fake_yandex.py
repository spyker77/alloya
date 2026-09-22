import asyncio
import base64
import socket
from itertools import pairwise

import numpy as np
import orjson
import pytest
import websockets
from tests.e2e.audio import INJECTED_VOICE_HZ, REPLY_VOICE_HZ, attenuate, mix, rms, speech_like_pcm
from tests.e2e.caller import CALLER_SPEECH_MS, caller_speech_pcm
from tests.e2e.fake_yandex import (
    ANSWER,
    ANSWER_CHUNKS,
    DEFAULT_CALLER_SCRIPT,
    ECHO_WINDOW_S,
    FOLLOWUP_ANSWER_CHUNKS,
    GREETING,
    WAITING_FOLLOWUP,
    FakeYandexRealtime,
    ScriptedToolCall,
    SessionShape,
    caller_speech_present,
    parse_tool_calls,
    spoken_clip_at,
)
from tests.e2e.turn_tape import AUDIBLE_RMS

from src.handlers.call_helpers.messages import revises_transcript
from src.handlers.call_helpers.pcm_audio import resample_pcm16


def test_no_two_consecutive_answers_look_like_a_revision_of_each_other():
    answers = ["".join(chunks) for chunks in (ANSWER_CHUNKS, *FOLLOWUP_ANSWER_CHUNKS)]

    revising = [
        (before, after)
        for before, after in pairwise(answers)
        if revises_transcript(before, after) or revises_transcript(after, before)
    ]

    assert revising == []


BOOK_CALL = ScriptedToolCall("mcp_deadbeef_create_booking", {"name": "Иван", "guests": 2})


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _drain_until(ws, wanted: str, cap: int = 40) -> list[dict]:
    seen = []
    for _ in range(cap):
        msg = orjson.loads(await ws.recv())
        seen.append(msg)
        if msg.get("type") == wanted:
            return seen
    raise AssertionError(f"never saw {wanted}; got {[m.get('type') for m in seen]}")


async def test_fake_yandex_greets_and_records_caller_audio():
    port = _free_port()
    fake = FakeYandexRealtime(port=port)
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            assert orjson.loads(await ws.recv())["type"] == "session.created"

            await ws.send(orjson.dumps({"type": "session.update", "session": {}}).decode())
            assert orjson.loads(await ws.recv())["type"] == "session.updated"

            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            events = await _drain_until(ws, "response.done")
            kinds = [e.get("type") for e in events]
            assert "response.output_text.delta" in kinds
            assert "response.output_audio.delta" in kinds
            done = events[-1]
            transcript = done["response"]["output"][0]["content"][0]["transcript"]
            assert transcript == GREETING

            assert fake.saw_input_audio is False
            await ws.send(orjson.dumps({"type": "input_audio_buffer.append", "audio": "AAAA"}).decode())
            await ws.send(orjson.dumps({"type": "session.update", "session": {}}).decode())  # round-trip to flush
            await ws.recv()
            assert fake.saw_input_audio is True
    finally:
        await fake.stop()


async def test_fault_empty_text_emits_error_frame():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, fault="empty_text")
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            assert orjson.loads(await ws.recv())["type"] == "session.created"
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            msg = orjson.loads(await ws.recv())
            assert msg["type"] == "error" and msg["error"]["code"] == "INVALID_ARGUMENT"
    finally:
        await fake.stop()


async def test_fault_ws_drop_closes_mid_response():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, fault="ws_drop")
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await ws.recv()  # one audio delta, then the server drops the socket
            with pytest.raises(websockets.ConnectionClosed):
                await ws.recv()
    finally:
        await fake.stop()


async def test_fault_silent_never_responds():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, fault="silent")
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(ws.recv(), timeout=0.3)  # provider stays dark
    finally:
        await fake.stop()


def test_unknown_fault_rejected():
    with pytest.raises(ValueError, match="unknown FAKE_YANDEX_FAULT"):
        FakeYandexRealtime(fault="bogus")


async def test_a_named_tape_voices_every_utterance_in_order():
    fake = FakeYandexRealtime(script="waiting")
    assert fake.scripts == [DEFAULT_CALLER_SCRIPT, WAITING_FOLLOWUP]


async def test_the_original_single_utterance_marker_still_works():
    assert FakeYandexRealtime(script="1").scripts == [DEFAULT_CALLER_SCRIPT]


async def test_a_raw_string_is_a_one_utterance_tape():
    assert FakeYandexRealtime(script="привет").scripts == ["привет"]


async def test_no_script_means_a_silent_caller():
    assert FakeYandexRealtime(script="").scripts == []


async def test_a_scripted_tool_call_lands_in_response_done_output():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, script="1", tool_calls=[BOOK_CALL])
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())

            greeting = (await _drain_until(ws, "response.done"))[-1]
            assert greeting["response"]["output"][0]["type"] == "message"

            tool_turn = (await _drain_until(ws, "response.done"))[-1]
            item = tool_turn["response"]["output"][0]
            assert item["type"] == "function_call"
            assert item["name"] == BOOK_CALL.name
            assert orjson.loads(item["arguments"]) == BOOK_CALL.arguments
            assert item["call_id"]
    finally:
        await fake.stop()


async def test_the_tool_turn_carries_no_audio_so_the_dispatch_is_what_makes_the_turn_real():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, script="1", tool_calls=[BOOK_CALL])
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await _drain_until(ws, "response.done")  # the spoken greeting

            after_caller = await _drain_until(ws, "response.done")
            kinds = [e.get("type") for e in after_caller]
            assert "response.output_audio.delta" not in kinds
            assert "response.output_text.delta" not in kinds
    finally:
        await fake.stop()


async def test_the_tool_result_leg_is_accepted_and_the_next_turn_is_spoken():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, script="1", tool_calls=[BOOK_CALL])
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await _drain_until(ws, "response.done")
            call_id = (await _drain_until(ws, "response.done"))[-1]["response"]["output"][0]["call_id"]

            result = {"type": "function_call_output", "call_id": call_id, "output": '{"status":"booked"}'}
            await ws.send(orjson.dumps({"type": "conversation.item.create", "item": result}).decode())
            ack = await _drain_until(ws, "conversation.item.created")
            assert ack[-1]["item"]["call_id"] == call_id
            assert fake.tool_results == [result]

            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            spoken = (await _drain_until(ws, "response.done"))[-1]
            assert spoken["response"]["output"][0]["content"][0]["transcript"] == GREETING
    finally:
        await fake.stop()


async def test_a_tape_without_tool_calls_still_answers_the_caller_out_loud():
    port = _free_port()
    fake = FakeYandexRealtime(port=port, script="1")
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await _drain_until(ws, "response.done")

            after_caller = (await _drain_until(ws, "response.done"))[-1]
            assert after_caller["response"]["output"][0]["content"][0]["transcript"] == ANSWER
    finally:
        await fake.stop()


async def test_tool_calls_are_consumed_one_per_caller_turn():
    second = ScriptedToolCall("mcp_deadbeef_cancel_booking", {"reference": "R-1"})
    port = _free_port()
    fake = FakeYandexRealtime(port=port, script="waiting", tool_calls=[BOOK_CALL, second])
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()  # session.created
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await _drain_until(ws, "response.done")
            first_item = (await _drain_until(ws, "response.done"))[-1]["response"]["output"][0]
            assert first_item["name"] == BOOK_CALL.name

            first_result = {
                "type": "function_call_output",
                "call_id": first_item["call_id"],
                "output": '{"status":"booked"}',
            }
            await ws.send(orjson.dumps({"type": "conversation.item.create", "item": first_result}).decode())
            await _drain_until(ws, "conversation.item.created")

            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await _drain_until(ws, "response.done")  # the spoken turn that follows the tool result
            second_item = (await _drain_until(ws, "response.done"))[-1]["response"]["output"][0]
            assert second_item["name"] == second.name
            assert second_item["call_id"] != first_item["call_id"]
    finally:
        await fake.stop()


def test_no_tool_tape_means_no_tool_calls():
    assert FakeYandexRealtime(tool_calls=[]).tool_calls == []
    assert parse_tool_calls("") == []


def test_a_tool_tape_is_parsed_from_json():
    assert parse_tool_calls('[{"name": "book", "arguments": {"guests": 2}}]') == [
        ScriptedToolCall("book", {"guests": 2})
    ]
    assert parse_tool_calls('[{"name": "ping"}]') == [ScriptedToolCall("ping", {})]


@pytest.mark.parametrize(
    "raw, match",
    [
        ("{", "not JSON"),
        ('{"name": "book"}', "must be a JSON array"),
        ('["book"]', "must be an object"),
        ('[{"arguments": {}}]', "needs a name"),
        ('[{"name": "book", "arguments": "guests=2"}]', "arguments must be an object"),
    ],
)
def test_a_malformed_tool_tape_is_rejected_at_construction(raw, match):
    with pytest.raises(ValueError, match=match):
        parse_tool_calls(raw)


def test_the_fake_can_voice_its_replies_so_a_carrier_echo_carries_them_back():
    fake = FakeYandexRealtime(port=0)
    fake.configure(SessionShape(audible=True))
    voiced = fake._reply_frame(0)
    fake.configure(SessionShape())
    silent = fake._reply_frame(0)

    assert len(voiced) == len(silent) == 960
    assert rms(voiced) > AUDIBLE_RMS
    assert silent == b"\x00" * 960


def _band_noise(ms: int, level: float, seed: int = 1) -> bytes:
    n = 24000 * ms // 1000
    x = np.random.default_rng(seed).normal(0, 1, n)
    spectrum = np.fft.rfft(x)
    freqs = np.fft.rfftfreq(n, 1 / 24000)
    spectrum[(freqs < 300) | (freqs > 3400)] = 0
    y = np.fft.irfft(spectrum, n)
    y = y / np.sqrt(np.mean(y**2)) * level
    return np.clip(y, -32768, 32767).astype(np.int16).tobytes()


def test_our_own_synthetic_voice_is_not_caller_speech():
    for tone in (INJECTED_VOICE_HZ, REPLY_VOICE_HZ):
        voice = speech_like_pcm(1500, 24000, tone)
        assert caller_speech_present(voice) is False
        assert caller_speech_present(attenuate(voice, 0.5)) is False


def test_phase_continuous_reply_frames_are_not_caller_speech():
    fake = FakeYandexRealtime(port=0)
    fake.audible = True
    fake.audio_ms = 1500
    frames = b"".join(fake._reply_frame(i) for i in range(75))
    assert caller_speech_present(frames) is False


def test_broadband_speech_is_caller_speech_even_over_our_echo():
    assert caller_speech_present(_band_noise(1500, 1500)) is True
    for rate in (8000, 24000):
        pcm = caller_speech_pcm(CALLER_SPEECH_MS, rate)
        assert len(pcm) == rate * CALLER_SPEECH_MS // 1000 * 2
        caller = resample_pcm16(pcm, rate, 24000)
        assert caller_speech_present(caller) is True, rate
        for tone in (INJECTED_VOICE_HZ, REPLY_VOICE_HZ):
            assert caller_speech_present(mix(attenuate(speech_like_pcm(CALLER_SPEECH_MS, 24000, tone), 0.5), caller)), (
                rate,
                tone,
            )


def test_silence_and_faint_residue_are_not_caller_speech():
    assert caller_speech_present(b"\x00" * 72000) is False
    assert caller_speech_present(_band_noise(1500, 200)) is False


def test_a_spoken_clip_is_heard_through_its_playout_and_the_echo_window(tmp_path):
    ledger = tmp_path / "spoken.jsonl"
    ledger.write_text(
        '{"text": "Вы ещё на связи?", "at": 100.0, "seconds": 12.0, "voiced": true}\n'
        '{"text": "silent clip", "at": 200.0, "seconds": 3.0, "voiced": false}\n',
        encoding="utf-8",
    )
    assert spoken_clip_at(101.0, str(ledger)) == "Вы ещё на связи?"
    assert spoken_clip_at(100.0 + 12.0 + ECHO_WINDOW_S, str(ledger)) == "Вы ещё на связи?"
    assert spoken_clip_at(100.0 + 12.0 + ECHO_WINDOW_S + 0.1, str(ledger)) == ""
    assert spoken_clip_at(201.0, str(ledger)) == ""
    assert spoken_clip_at(99.0, str(ledger)) == ""
    assert spoken_clip_at(101.0, "") == ""


class _Sink:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, raw: str) -> None:
        self.sent.append(orjson.loads(raw))


async def _committed(fake: FakeYandexRealtime, pcm: bytes) -> list[str]:
    ws = _Sink()
    fake._buffer += pcm
    await fake._transcribe_committed_turn(ws)
    return [m["transcript"] for m in ws.sent if m["type"] == "conversation.item.input_audio_transcription.completed"]


async def test_a_commit_of_our_own_echo_transcribes_as_our_words_and_keeps_the_script():
    fake = FakeYandexRealtime(port=0, script="orders")
    fake.audible = True
    fake._reply_text = "Здравствуйте, чем помочь?"
    fake._reply_audible_until = float("inf")
    assert await _committed(fake, attenuate(speech_like_pcm(1500, 24000, REPLY_VOICE_HZ), 0.5)) == [
        "Здравствуйте, чем помочь?"
    ]
    assert fake._script_idx == 0
    assert [(event["text"], event["caller"]) for event in fake.status()["transcripts"]] == [
        ("Здравствуйте, чем помочь?", False)
    ]


async def test_a_commit_with_the_caller_talking_over_our_echo_consumes_the_script():
    fake = FakeYandexRealtime(port=0, script="orders")
    fake.audible = True
    fake._reply_text = "Здравствуйте, чем помочь?"
    fake._reply_audible_until = float("inf")
    heard = mix(
        attenuate(speech_like_pcm(CALLER_SPEECH_MS, 24000, REPLY_VOICE_HZ), 0.5),
        caller_speech_pcm(CALLER_SPEECH_MS, 24000),
    )
    assert await _committed(fake, heard) == [fake.scripts[0]]
    assert fake._script_idx == 1
    assert [(event["text"], event["caller"]) for event in fake.status()["transcripts"]] == [(fake.scripts[0], True)]
    assert fake.status()["transcripts"][0]["at"] > 0


async def test_a_commit_without_caller_speech_never_consumes_the_script():
    inputs = {
        "empty": b"",
        "silence": b"\x00" * 72000,
        "expired_echo": attenuate(speech_like_pcm(1500, 24000, REPLY_VOICE_HZ), 0.5),
        "faint_residue": _band_noise(1500, 200),
    }
    for name, pcm in inputs.items():
        fake = FakeYandexRealtime(port=0, script="orders")
        fake.audible = True
        fake._reply_text = GREETING
        fake._reply_audible_until = 0.0
        assert await _committed(fake, pcm) == [""], name
        assert await _committed(fake, _band_noise(1500, 1500)) == [fake.scripts[0]], name


async def test_delayed_greeting_echo_cannot_spend_the_callers_first_wire_turn():
    fake = FakeYandexRealtime(port=_free_port(), script="orders")
    fake.audible = True
    fake.audio_ms = 1500
    await fake.start()
    try:
        async with websockets.connect(f"ws://{fake.host}:{fake.port}/v1/realtime?model=x") as ws:
            await _drain_until(ws, "session.created")
            await ws.send(
                orjson.dumps(
                    {"type": "session.update", "session": {"audio": {"input": {"turn_detection": None}}}}
                ).decode()
            )
            await _drain_until(ws, "session.updated")
            await ws.send(orjson.dumps({"type": "response.create"}).decode())
            greeting = await _drain_until(ws, "response.done", 100)
            echo = attenuate(
                b"".join(
                    base64.b64decode(event["delta"])
                    for event in greeting
                    if event["type"] == "response.output_audio.delta"
                ),
                0.5,
            )
            fake._reply_audible_until = 0.0
            for pcm, expected in ((echo, ""), (caller_speech_pcm(CALLER_SPEECH_MS, 24000), fake.scripts[0])):
                await ws.send(
                    orjson.dumps(
                        {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm).decode()}
                    ).decode()
                )
                await ws.send(orjson.dumps({"type": "input_audio_buffer.commit"}).decode())
                events = await _drain_until(ws, "conversation.item.input_audio_transcription.completed")
                assert events[-1]["transcript"] == expected
            await ws.send(orjson.dumps({"type": "response.create"}).decode())
            answer = (await _drain_until(ws, "response.done", 100))[-1]
            assert answer["response"]["output"][0]["content"][0]["transcript"] == ANSWER
    finally:
        await fake.stop()
