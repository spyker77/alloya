import asyncio
import base64
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from itertools import pairwise

import numpy as np
import orjson
import pytest
import websockets

from src.handlers.call_helpers.control_plane import transcript_outruns_forwarded_speech
from src.handlers.call_helpers.messages import revises_transcript
from src.handlers.call_helpers.pcm_audio import resample_pcm16
from src.handlers.call_helpers.tool_dispatch import file_search_realtime
from tests._servers import free_port
from tests.e2e.audio import INJECTED_VOICE_HZ, REPLY_VOICE_HZ, attenuate, mix, rms, speech_like_pcm
from tests.e2e.caller import CALLER_SPEECH_MS, caller_speech_pcm
from tests.e2e.fake_yandex import (
    ANSWER,
    ANSWER_CHUNKS,
    CANCELLED_STATUS_DETAILS,
    DEFAULT_CALLER_SCRIPT,
    ECHO_WINDOW_S,
    FOLLOWUP_ANSWER_CHUNKS,
    GREETING,
    NATIVE_LOOKUP_NARRATION,
    ORDER_TURNS,
    WAITING_FOLLOWUP,
    FakeYandexRealtime,
    ScriptedToolCall,
    SessionShape,
    caller_speech_present,
    parse_tool_calls,
    spoken_clip_at,
)
from tests.e2e.turn_tape import AUDIBLE_RMS


def test_no_two_consecutive_answers_look_like_a_revision_of_each_other():
    answers = ["".join(chunks) for chunks in (ANSWER_CHUNKS, *FOLLOWUP_ANSWER_CHUNKS)]

    revising = [
        (before, after)
        for before, after in pairwise(answers)
        if revises_transcript(before, after) or revises_transcript(after, before)
    ]

    assert revising == []


BOOK_CALL = ScriptedToolCall("mcp_deadbeef_create_booking", {"name": "Иван", "guests": 2})
DRAIN_TIMEOUT_S = 10.0


async def _drain_until(ws, wanted: str, cap: int = 40) -> list[dict]:
    seen = []
    for _ in range(cap):
        msg = orjson.loads(await asyncio.wait_for(ws.recv(), DRAIN_TIMEOUT_S))
        seen.append(msg)
        if msg.get("type") == wanted:
            return seen
    raise AssertionError(f"never saw {wanted}; got {[m.get('type') for m in seen]}")


async def test_fake_yandex_greets_and_records_caller_audio():
    port = free_port()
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
            await ws.send(orjson.dumps({"type": "session.update", "session": {}}).decode())
            await ws.recv()
            assert fake.saw_input_audio is True
    finally:
        await fake.stop()


async def test_fault_empty_text_emits_error_frame():
    port = free_port()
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
    port = free_port()
    fake = FakeYandexRealtime(port=port, fault="ws_drop")
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await ws.recv()
            with pytest.raises(websockets.ConnectionClosed):
                await ws.recv()
    finally:
        await fake.stop()


async def test_fault_silent_never_responds():
    port = free_port()
    fake = FakeYandexRealtime(port=port, fault="silent")
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(ws.recv(), timeout=0.3)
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
    assert not transcript_outruns_forwarded_speech(DEFAULT_CALLER_SCRIPT, CALLER_SPEECH_MS)


async def test_a_raw_string_is_a_one_utterance_tape():
    assert FakeYandexRealtime(script="привет").scripts == ["привет"]


async def test_no_script_means_a_silent_caller():
    assert FakeYandexRealtime(script="").scripts == []


async def test_a_scripted_tool_call_lands_in_response_done_output():
    port = free_port()
    fake = FakeYandexRealtime(port=port, script="1", tool_calls=[BOOK_CALL])
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()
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
    port = free_port()
    fake = FakeYandexRealtime(port=port, script="1", tool_calls=[BOOK_CALL])
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await _drain_until(ws, "response.done")

            after_caller = await _drain_until(ws, "response.done")
            kinds = [e.get("type") for e in after_caller]
            assert "response.output_audio.delta" not in kinds
            assert "response.output_text.delta" not in kinds
    finally:
        await fake.stop()


async def test_the_tool_result_leg_is_accepted_and_the_next_turn_is_spoken():
    port = free_port()
    fake = FakeYandexRealtime(port=port, script="1", tool_calls=[BOOK_CALL])
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()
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
    port = free_port()
    fake = FakeYandexRealtime(port=port, script="1")
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()
            await ws.send(orjson.dumps({"type": "response.create", "response": {}}).decode())
            await _drain_until(ws, "response.done")

            after_caller = (await _drain_until(ws, "response.done"))[-1]
            assert after_caller["response"]["output"][0]["content"][0]["transcript"] == ANSWER
    finally:
        await fake.stop()


async def test_tool_calls_are_consumed_one_per_caller_turn():
    second = ScriptedToolCall("mcp_deadbeef_cancel_booking", {"reference": "R-1"})
    port = free_port()
    fake = FakeYandexRealtime(port=port, script="waiting", tool_calls=[BOOK_CALL, second])
    await fake.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/v1/realtime?model=x") as ws:
            await ws.recv()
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
            await _drain_until(ws, "response.done")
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
    voiced = fake._reply_frame(0, fake.audio_ms)
    fake.configure(SessionShape())
    silent = fake._reply_frame(0, fake.audio_ms)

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
    frames = b"".join(fake._reply_frame(i, 1500) for i in range(75))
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
    await fake._transcribe_pending_items(ws)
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
    fake = FakeYandexRealtime(port=free_port(), script="orders")
    fake.audible = True
    fake.audio_ms = 1500
    fake.transcribe_on_create = False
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


TRANSCRIPTION = "conversation.item.input_audio_transcription.completed"


async def _send_event(ws, event: dict) -> None:
    await ws.send(orjson.dumps(event).decode())


async def _commit(ws, pcm: bytes) -> None:
    await _send_event(ws, {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm).decode()})
    await _send_event(ws, {"type": "input_audio_buffer.commit"})


async def _sent_since(ws) -> list[str]:
    await _send_event(ws, {"type": "session.update", "session": {}})
    return [event["type"] for event in await _drain_until(ws, "session.updated")][:-1]


@asynccontextmanager
async def _manual_session(shape: SessionShape) -> AsyncIterator:
    fake = FakeYandexRealtime(port=free_port())
    fake.configure(shape)
    await fake.start()
    try:
        async with websockets.connect(f"ws://{fake.host}:{fake.port}/v1/realtime?model=x") as ws:
            await _drain_until(ws, "session.created")
            await _send_event(ws, {"type": "session.update", "session": {"audio": {"input": {"turn_detection": None}}}})
            await _drain_until(ws, "session.updated")
            yield ws, fake
    finally:
        await fake.stop()


async def test_a_commit_is_transcribed_only_when_the_reply_is_requested_and_before_it_starts():
    speech = caller_speech_pcm(CALLER_SPEECH_MS, 24000)
    async with _manual_session(SessionShape(script="orders", transcribe_on_create=True, item_ids=True)) as (ws, _):
        await _commit(ws, speech)
        assert await _sent_since(ws) == []
        await _send_event(ws, {"type": "response.create"})
        events = await _drain_until(ws, "response.done", 100)

    kinds = [event["type"] for event in events]
    heard = events[kinds.index(TRANSCRIPTION)]
    assert kinds.index(TRANSCRIPTION) < kinds.index("response.created")
    assert heard["transcript"] == ORDER_TURNS[0]
    assert heard["item_id"]
    assert heard["content_index"] == 0


async def test_a_bare_commit_never_gets_a_transcript_of_its_own_and_its_words_ride_the_next_one():
    speech = caller_speech_pcm(CALLER_SPEECH_MS, 24000)
    shape = SessionShape(script="orders", transcribe_on_create=True, item_ids=True, cumulative=True)
    async with _manual_session(shape) as (ws, fake):
        await _commit(ws, speech)
        await _commit(ws, speech)
        await _send_event(ws, {"type": "response.create"})
        events = await _drain_until(ws, "response.done", 100)

    heard = [event for event in events if event["type"] == TRANSCRIPTION]
    assert [event["transcript"] for event in heard] == [f"{ORDER_TURNS[0]} {ORDER_TURNS[1]}"]
    assert [entry["item_id"] for entry in fake.status()["transcripts"]] == [heard[0]["item_id"]]


@pytest.mark.parametrize("transcribe_on_create", [True, False])
async def test_cumulative_transcripts_carry_every_word_heard_since_the_call_began(transcribe_on_create):
    speech = caller_speech_pcm(CALLER_SPEECH_MS, 24000)
    shape = SessionShape(script="orders", cumulative=True, transcribe_on_create=transcribe_on_create)
    async with _manual_session(shape) as (ws, _):
        texts = []
        for _ in range(2):
            await _commit(ws, speech)
            await _send_event(ws, {"type": "response.create"})
            events = await _drain_until(ws, "response.done", 100)
            texts += [event["transcript"] for event in events if event["type"] == TRANSCRIPTION]

    assert texts == [ORDER_TURNS[0], f"{ORDER_TURNS[0]} {ORDER_TURNS[1]}"]


async def test_per_item_transcripts_carry_only_their_own_words():
    speech = caller_speech_pcm(CALLER_SPEECH_MS, 24000)
    async with _manual_session(SessionShape(script="orders", cumulative=False)) as (ws, _):
        texts = []
        for _ in range(2):
            await _commit(ws, speech)
            await _send_event(ws, {"type": "response.create"})
            events = await _drain_until(ws, "response.done", 100)
            texts += [event["transcript"] for event in events if event["type"] == TRANSCRIPTION]

    assert texts == ORDER_TURNS[:2]


async def test_our_own_words_heard_back_join_the_cumulative_text():
    fake = FakeYandexRealtime(port=0)
    fake.configure(SessionShape(script="orders", cumulative=True, audible=True))
    fake._reply_text = GREETING
    fake._reply_audible_until = float("inf")

    assert await _committed(fake, attenuate(speech_like_pcm(1500, 24000, REPLY_VOICE_HZ), 0.5)) == [GREETING]
    assert await _committed(fake, caller_speech_pcm(CALLER_SPEECH_MS, 24000)) == [f"{GREETING} {ORDER_TURNS[0]}"]


@pytest.mark.parametrize(
    ("wordless", "expected"),
    [("empty", [""]), ("missing", []), ("reissue", [ORDER_TURNS[0]])],
)
async def test_a_wordless_commit_resolves_each_measured_way_under_a_new_item(wordless, expected):
    fake = FakeYandexRealtime(port=0)
    fake.configure(SessionShape(script="orders", cumulative=True, item_ids=True, wordless=wordless))
    ws = _Sink()
    for pcm in (caller_speech_pcm(CALLER_SPEECH_MS, 24000), b"\x00" * 24000):
        fake._buffer += pcm
        await fake._transcribe_committed_turn(ws)
        await fake._transcribe_pending_items(ws)

    heard = [event for event in ws.sent if event["type"] == TRANSCRIPTION]
    assert [event["transcript"] for event in heard[1:]] == expected
    assert len({event["item_id"] for event in heard}) == len(heard)
    assert fake._script_idx == 1


async def test_a_commit_during_a_streaming_reply_cancels_it_as_a_detected_turn():
    speech = caller_speech_pcm(CALLER_SPEECH_MS, 24000)
    async with _manual_session(SessionShape(script="orders", stream_ms=20, audio_ms=2000)) as (ws, fake):
        await _commit(ws, speech)
        await _send_event(ws, {"type": "response.create"})
        await _drain_until(ws, "response.output_audio.delta")
        await _commit(ws, speech)
        cut = await _drain_until(ws, "response.done", 200)
        await _send_event(ws, {"type": "response.create"})
        answered = await _drain_until(ws, "response.done", 200)

    kinds = [event["type"] for event in cut]
    assert cut[-1]["response"]["status"] == "cancelled"
    assert cut[-1]["response"]["status_details"] == CANCELLED_STATUS_DETAILS
    assert "response.output_audio.done" not in kinds
    assert TRANSCRIPTION not in kinds
    assert [event["transcript"] for event in answered if event["type"] == TRANSCRIPTION] == [
        f"{ORDER_TURNS[0]} {ORDER_TURNS[1]}"
    ]
    assert answered[-1]["response"]["status"] == "completed"
    assert [reply["completed"] for reply in fake.status()["replies"]] == [False, True]
    assert [reply["input_item_id"] for reply in fake.status()["replies"]] == [
        event["item_id"] for event in fake.status()["transcripts"]
    ]
    assert fake.status()["replies"][-1]["text"] == "".join(FOLLOWUP_ANSWER_CHUNKS[0])


async def test_a_streaming_reply_paces_its_audio_and_completes_when_left_alone():
    async with _manual_session(SessionShape(script="orders", stream_ms=20, audio_ms=200)) as (ws, _):
        await _commit(ws, caller_speech_pcm(CALLER_SPEECH_MS, 24000))
        await _send_event(ws, {"type": "response.create"})
        started = time.monotonic()
        events = await _drain_until(ws, "response.done", 100)
        elapsed = time.monotonic() - started

    audio = [event for event in events if event["type"] == "response.output_audio.delta"]
    assert len(audio) == 10
    assert elapsed >= 0.2
    assert events[-1]["response"]["status"] == "completed"
    assert events[-2]["type"] == "response.output_audio.done"


@pytest.mark.parametrize("cancel_on_audio", [False, True])
@pytest.mark.parametrize("idle_position", ["none", "before", "after"])
async def test_idle_input_can_cancel_a_reply_without_a_new_commit(cancel_on_audio, idle_position):
    shape = SessionShape(script="orders", stream_ms=20, audio_ms=200, cancel_on_uncommitted_audio=cancel_on_audio)
    idle = {"type": "input_audio_buffer.append", "audio": base64.b64encode(b"\x00" * 9600).decode()}
    speech = caller_speech_pcm(CALLER_SPEECH_MS, 24000)
    async with _manual_session(shape) as (ws, _):
        await _commit(ws, speech)
        if idle_position == "before":
            await _send_event(ws, idle)
        await _send_event(ws, {"type": "response.create"})
        events = await _drain_until(ws, "response.created", 100)
        if idle_position == "after":
            await _send_event(ws, idle)
        events += await _drain_until(ws, "response.done", 100)
        await _commit(ws, speech)
        await _send_event(ws, {"type": "response.create"})
        following = await _drain_until(ws, "response.done", 100)

    assert [event["transcript"] for event in events if event["type"] == TRANSCRIPTION] == [ORDER_TURNS[0]]
    response = events[-1]["response"]
    if cancel_on_audio and idle_position != "none":
        assert response["status"] == "cancelled"
        assert response["status_details"] == CANCELLED_STATUS_DETAILS
    else:
        assert response["status"] == "completed"
    assert following[-1]["response"]["status"] == "completed"
    assert [event["transcript"] for event in following if event["type"] == TRANSCRIPTION] == [
        f"{ORDER_TURNS[0]} {ORDER_TURNS[1]}"
    ]


async def test_a_reply_requested_over_uncommitted_audio_transcribes_it_as_a_new_item():
    speech = caller_speech_pcm(CALLER_SPEECH_MS, 24000)
    async with _manual_session(SessionShape(script="orders")) as (ws, _):
        await _commit(ws, speech)
        await _send_event(ws, {"type": "response.create"})
        answered = await _drain_until(ws, "response.done", 100)
        await _send_event(ws, {"type": "input_audio_buffer.append", "audio": base64.b64encode(b"\x00" * 9600).decode()})
        await _send_event(ws, {"type": "response.create"})
        redriven = await _drain_until(ws, "response.done", 100)

    first = next(event for event in answered if event["type"] == TRANSCRIPTION)
    kinds = [event["type"] for event in redriven]
    implicit = redriven[kinds.index(TRANSCRIPTION)]
    assert kinds.index(TRANSCRIPTION) < kinds.index("response.created")
    assert implicit["transcript"] == first["transcript"] == ORDER_TURNS[0]
    assert implicit["item_id"] != first["item_id"]


async def test_an_implicit_commit_over_caller_speech_reissues_the_running_text_and_keeps_the_script():
    speech = caller_speech_pcm(CALLER_SPEECH_MS, 24000)
    async with _manual_session(SessionShape(script="orders")) as (ws, _):
        await _commit(ws, speech)
        await _send_event(ws, {"type": "response.create"})
        await _drain_until(ws, "response.done", 100)
        await _send_event(ws, {"type": "input_audio_buffer.append", "audio": base64.b64encode(speech).decode()})
        await _send_event(ws, {"type": "response.create"})
        redriven = await _drain_until(ws, "response.done", 100)
        await _commit(ws, speech)
        await _send_event(ws, {"type": "response.create"})
        answered = await _drain_until(ws, "response.done", 100)

    implicit = next(event for event in redriven if event["type"] == TRANSCRIPTION)
    heard = next(event for event in answered if event["type"] == TRANSCRIPTION)
    assert implicit["transcript"] == ORDER_TURNS[0]
    assert heard["transcript"] == f"{ORDER_TURNS[0]} {ORDER_TURNS[1]}"


@pytest.mark.parametrize(("buffered_bytes", "shape"), [(0, {}), (2400, {}), (9600, {"implicit_commit": False})])
async def test_no_implicit_item_without_enough_buffered_audio_or_with_the_behaviour_off(buffered_bytes, shape):
    async with _manual_session(SessionShape(script="orders", **shape)) as (ws, _):
        if buffered_bytes:
            await _send_event(
                ws, {"type": "input_audio_buffer.append", "audio": base64.b64encode(b"\x00" * buffered_bytes).decode()}
            )
        await _send_event(ws, {"type": "response.create"})
        events = await _drain_until(ws, "response.done", 100)

    assert TRANSCRIPTION not in [event["type"] for event in events]


def _responses(events: list[dict]) -> list[tuple[str, str]]:
    return [
        (event["type"], (event.get("response") or {}).get("id"))
        for event in events
        if event["type"] in ("response.created", "response.done")
    ]


def _transcript(done: dict) -> str:
    return done["response"]["output"][0]["content"][0]["transcript"]


async def _declare_file_search(ws) -> None:
    await _send_event(ws, {"type": "session.update", "session": {"tools": [file_search_realtime("vs_fake")]}})
    await _drain_until(ws, "session.updated")


async def _ask_a_question(ws) -> None:
    await _commit(ws, caller_speech_pcm(CALLER_SPEECH_MS, 24000))
    await _send_event(ws, {"type": "response.create"})


async def test_a_native_search_answers_in_a_second_response_the_provider_creates_itself():
    async with _manual_session(SessionShape(script="orders", native_search="empty", search_ms=40)) as (ws, _):
        await _declare_file_search(ws)
        await _ask_a_question(ws)
        first = await _drain_until(ws, "response.done", 100)
        second = await _drain_until(ws, "response.done", 100)

    (_, first_id), (_, first_done_id) = _responses(first)
    (second_created, second_id), (_, second_done_id) = _responses(second)
    assert first_id == first_done_id
    assert first[-1]["response"]["status"] == "completed"
    assert first[-1]["response"]["output"] == []
    assert "response.output_audio.delta" not in [event["type"] for event in first]
    assert second[0]["type"] == second_created == "response.created"
    assert second_id == second_done_id != first_id
    assert _transcript(second[-1]) == ANSWER


async def test_a_narrated_native_search_speaks_its_lookup_before_the_provider_answers():
    async with _manual_session(SessionShape(script="orders", native_search="narrated", search_ms=40)) as (ws, _):
        await _declare_file_search(ws)
        await _ask_a_question(ws)
        first = await _drain_until(ws, "response.done", 100)
        second = await _drain_until(ws, "response.done", 100)

    assert _transcript(first[-1]) == NATIVE_LOOKUP_NARRATION
    assert "response.output_audio.delta" in [event["type"] for event in first]
    assert second[0]["type"] == "response.created"
    assert _transcript(second[-1]) == ANSWER


async def test_a_session_without_the_file_search_tool_answers_in_one_response():
    async with _manual_session(SessionShape(script="orders", native_search="empty", search_ms=40)) as (ws, _):
        await _ask_a_question(ws)
        answered = await _drain_until(ws, "response.done", 100)
        after = await _sent_since(ws)

    assert _transcript(answered[-1]) == ANSWER
    assert "response.created" not in after


async def test_a_turn_committed_during_the_search_cancels_it_and_no_answer_follows():
    shape = SessionShape(script="orders", native_search="empty", search_ms=5000)
    async with _manual_session(shape) as (ws, _):
        await _declare_file_search(ws)
        await _ask_a_question(ws)
        await _drain_until(ws, "response.created", 100)
        await _commit(ws, caller_speech_pcm(CALLER_SPEECH_MS, 24000))
        cut = await _drain_until(ws, "response.done", 100)
        after = await _sent_since(ws)

    assert cut[-1]["response"]["status"] == "cancelled"
    assert cut[-1]["response"]["status_details"] == CANCELLED_STATUS_DETAILS
    assert cut[-1]["response"]["output"] == []
    assert "response.created" not in after


async def test_a_narration_cut_by_the_callers_next_turn_is_still_followed_by_its_answer():
    shape = SessionShape(script="orders", native_search="narrated", search_ms=40, audio_ms=400, stream_ms=20)
    async with _manual_session(shape) as (ws, _):
        await _declare_file_search(ws)
        await _ask_a_question(ws)
        await _drain_until(ws, "response.output_audio.delta", 100)
        await _commit(ws, caller_speech_pcm(CALLER_SPEECH_MS, 24000))
        cut = await _drain_until(ws, "response.done", 200)
        answer = await _drain_until(ws, "response.done", 200)

    assert cut[-1]["response"]["status"] == "cancelled"
    assert answer[0]["type"] == "response.created"
    assert answer[-1]["response"]["status"] == "completed"
    assert _transcript(answer[-1]) == ANSWER


async def test_a_request_sent_while_the_provider_answers_its_own_search_draws_no_reply_of_its_own():
    shape = SessionShape(script="orders", native_search="empty", search_ms=40, audio_ms=400, stream_ms=20)
    async with _manual_session(shape) as (ws, fake):
        await _declare_file_search(ws)
        await _ask_a_question(ws)
        await _drain_until(ws, "response.done", 100)
        await _drain_until(ws, "response.created", 100)
        await _send_event(ws, {"type": "response.create"})
        answer = await _drain_until(ws, "response.done", 200)
        after = await _sent_since(ws)

    assert answer[-1]["response"]["status"] == "completed"
    assert _transcript(answer[-1]) == ANSWER
    assert "response.created" not in after
    assert fake.status()["dropped_requests"] == 1


async def test_requests_waiting_for_the_same_transcript_are_coalesced(monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    shape = SessionShape(script="orders", transcribe_on_create=True)
    async with _manual_session(shape) as (ws, fake):
        transcribe = fake._transcribe_pending_items

        async def delayed(socket):
            entered.set()
            await release.wait()
            await transcribe(socket)

        monkeypatch.setattr(fake, "_transcribe_pending_items", delayed)
        await _ask_a_question(ws)
        await asyncio.wait_for(entered.wait(), 2)
        await _send_event(ws, {"type": "response.create"})
        await asyncio.sleep(0.05)
        release.set()
        reply = await _drain_until(ws, "response.done", 100)
        after = await _sent_since(ws)

    assert _transcript(reply[-1]) == ANSWER
    assert "response.created" not in after
    assert fake.status()["dropped_requests"] == 1
