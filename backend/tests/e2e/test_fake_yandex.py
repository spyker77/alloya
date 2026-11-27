import base64
import time
from itertools import pairwise

import numpy as np
import orjson
import pytest

from src.ai.models import VOICE_ANSWER_MODEL
from src.enums.billing import CostCategoryEnum
from src.handlers.call_helpers.cascade import CascadeSession
from src.handlers.call_helpers.messages import revises_transcript
from src.infrastructure.generation import generation_model_name
from src.infrastructure.transcription import transcript_outruns_forwarded_speech
from tests.e2e import fake_yandex
from tests.e2e.audio import INJECTED_VOICE_HZ, REPLY_VOICE_HZ, attenuate, mix, rms, speech_like_pcm
from tests.e2e.caller import CALLER_SPEECH_MS, caller_speech_pcm
from tests.e2e.fake_yandex import (
    ANSWER,
    ANSWER_CHUNKS,
    DEFAULT_CALLER_SCRIPT,
    ECHO_WINDOW_S,
    FOLLOWUP_ANSWER_CHUNKS,
    ORDER_TURNS,
    FakeYandex,
    SessionShape,
    caller_speech_present,
    spoken_clip_at,
)


def test_no_two_consecutive_answers_look_like_a_revision_of_each_other():
    answers = ["".join(chunks) for chunks in (ANSWER_CHUNKS, *FOLLOWUP_ANSWER_CHUNKS)]
    assert not any(
        revises_transcript(before, after) or revises_transcript(after, before) for before, after in pairwise(answers)
    )


def test_the_original_single_utterance_marker_still_works():
    fake = FakeYandex()
    fake.configure(SessionShape(script="1"))
    assert fake.scripts == [DEFAULT_CALLER_SCRIPT]
    assert not transcript_outruns_forwarded_speech(DEFAULT_CALLER_SCRIPT, CALLER_SPEECH_MS)


@pytest.mark.parametrize("rate", [8000, 24000])
def test_recorded_caller_speech_is_recognized_even_over_our_echo(rate):
    caller = caller_speech_pcm(CALLER_SPEECH_MS, rate)
    assert len(caller) == rate * CALLER_SPEECH_MS // 1000 * 2
    assert caller_speech_present(caller, rate)
    for tone in (INJECTED_VOICE_HZ, REPLY_VOICE_HZ):
        voice = speech_like_pcm(CALLER_SPEECH_MS, rate, tone)
        assert not caller_speech_present(voice, rate)
        assert not caller_speech_present(attenuate(voice, 0.5), rate)
        assert caller_speech_present(mix(attenuate(voice, 0.5), caller), rate)


def _band_noise(level: float) -> bytes:
    n = 36000
    spectrum = np.fft.rfft(np.random.default_rng(1).normal(0, 1, n))
    freqs = np.fft.rfftfreq(n, 1 / 24000)
    spectrum[(freqs < 300) | (freqs > 3400)] = 0
    samples = np.fft.irfft(spectrum, n)
    samples *= level / np.sqrt(np.mean(samples**2))
    return np.clip(samples, -32768, 32767).astype(np.int16).tobytes()


def test_silence_and_faint_residue_do_not_consume_the_caller_script():
    fake = FakeYandex()
    fake.configure(SessionShape(script="orders"))
    for pcm in (bytes(72000), _band_noise(200)):
        assert not caller_speech_present(pcm)
        assert fake.recognize(pcm, 24000)["text"] == ""
    assert fake.script_idx == 0
    assert fake.recognize(caller_speech_pcm(CALLER_SPEECH_MS, 24000), 24000)["text"] == ORDER_TURNS[0]


def test_a_spoken_clip_is_heard_through_its_playout_and_the_echo_window(tmp_path):
    ledger = tmp_path / "spoken.jsonl"
    ledger.write_text(
        orjson.dumps({"text": "Вы ещё на связи?", "at": 100.0, "seconds": 12.0, "voiced": True}).decode() + "\n"
    )
    assert spoken_clip_at(101.0, str(ledger)) == "Вы ещё на связи?"
    assert spoken_clip_at(112.0 + ECHO_WINDOW_S, str(ledger)) == "Вы ещё на связи?"
    assert spoken_clip_at(112.1 + ECHO_WINDOW_S, str(ledger)) == ""
    assert spoken_clip_at(99.0, str(ledger)) == ""
    assert spoken_clip_at(101.0, "") == ""


def test_echo_expiry_never_turns_silence_into_a_caller_and_mixed_speech_wins(monkeypatch, tmp_path):
    ledger = tmp_path / "spoken.jsonl"
    monkeypatch.setattr(fake_yandex, "SPOKEN_LEDGER", str(ledger))
    fake = FakeYandex()
    fake.configure(SessionShape(script="orders"))
    echo = attenuate(speech_like_pcm(1500, 24000, REPLY_VOICE_HZ), 0.5)
    entry = {"text": ANSWER, "at": time.time(), "seconds": 1.5, "voiced": True, "voice_hz": REPLY_VOICE_HZ}
    ledger.write_text(orjson.dumps(entry).decode() + "\n")
    assert fake.recognize(echo, 24000)["text"] == ANSWER
    assert not fake.transcripts[-1]["caller"]
    assert fake.recognize(bytes(len(echo)), 24000)["text"] == ""
    entry["at"] -= 1.5 + ECHO_WINDOW_S + 1
    ledger.write_text(orjson.dumps(entry).decode() + "\n")
    assert fake.recognize(echo, 24000)["text"] == ""
    assert fake.script_idx == 0
    caller = caller_speech_pcm(CALLER_SPEECH_MS, 24000)
    assert fake.recognize(mix(echo[: len(caller)], caller), 24000)["text"] == ORDER_TURNS[0]
    assert fake.transcripts[-1]["caller"]


def test_interrupted_native_audio_recognizes_only_the_delivered_synthetic_prefix(monkeypatch, tmp_path):
    ledger = tmp_path / "spoken.jsonl"
    monkeypatch.setattr(fake_yandex, "SPOKEN_LEDGER", str(ledger))
    entry = {
        "text": "Первое Второе Третье Четвёртое",
        "at": time.time(),
        "seconds": 4.0,
        "voiced": True,
        "voice_hz": REPLY_VOICE_HZ,
    }
    ledger.write_text(orjson.dumps(entry).decode() + "\n")
    fake = FakeYandex()
    prefix = fake.recognize(speech_like_pcm(1500, 24000, REPLY_VOICE_HZ), 24000)
    assert prefix["text"] == "Первое"
    assert prefix["words"] == [{"text": "Первое", "start_ms": 0, "end_ms": 1000}]


async def test_native_session_runs_streaming_recognition_generation_and_synthesis(native_seams):
    harness, synthesizer = native_seams
    await harness.start(SessionShape(script="orders", audible=True, audio_ms=200), [])
    assert isinstance(harness.session, CascadeSession)
    await harness.caller(caller_speech_pcm(CALLER_SPEECH_MS, 24000))
    done = await harness.until("response.done")
    assert done["response"]["status"] == "completed"
    transcripts = [
        event["transcript"]
        for event in harness.events
        if event["type"] == "conversation.item.input_audio_transcription.completed"
    ]
    assert transcripts == [ORDER_TURNS[0]]
    pcm = b"".join(
        base64.b64decode(event["delta"]) for event in harness.events if event["type"] == "response.audio.delta"
    )
    assert len(pcm) == 24000 * 2 * 200 // 1000
    assert rms(pcm) > 300
    assert done["response"]["output"][-1]["content"][0]["transcript"] == ANSWER
    assert synthesizer.streaming_requests[0].options.model == "livetts"
    request = harness.fake.requests[0]
    assert request["model"] == generation_model_name(VOICE_ANSWER_MODEL)
    assert request["stream"] is True
    assert request["stream_options"] == {"include_usage": True}
    assert request["tools"][0]["function"]["name"] == "conversation_turn"
    assert request["tool_choice"] == "required" and not request["parallel_tool_calls"]
    assert ORDER_TURNS[0] in orjson.dumps(request["messages"]).decode()
    categories = {category for category, _, _, _, known in harness.host.costs if known}
    assert {
        CostCategoryEnum.SPEECH_RECOGNITION,
        CostCategoryEnum.SPEECH_SYNTHESIS,
        CostCategoryEnum.PLAYGROUND,
    } <= categories
    generation_costs = [
        (model, known) for category, model, _, _, known in harness.host.costs if category == CostCategoryEnum.PLAYGROUND
    ]
    assert generation_costs == [(VOICE_ANSWER_MODEL, True)]


async def test_native_tool_chain_consumes_the_actual_result_before_proposing_the_write(native_seams):
    harness, _ = native_seams
    tape = [
        {"name": "retailcrm_find_customer", "arguments": {}, "chain": True},
        {"name": "retailcrm_create_order", "arguments": {"customer_id": 5150}},
    ]
    tools = [{"type": "function", "name": entry["name"], "parameters": {"type": "object"}} for entry in tape]
    await harness.start(SessionShape(script="orders", tool_calls=orjson.dumps(tape).decode()), tools)
    await harness.caller(caller_speech_pcm(CALLER_SPEECH_MS, 24000))
    lookup = (await harness.until("response.done"))["response"]["output"][0]
    assert lookup["name"] == tape[0]["name"]
    assert not any(event["type"] == "response.audio.delta" for event in harness.events)
    await harness.session.send(
        {
            "type": "conversation.item.create",
            "item": {
                "type": "function_call_output",
                "call_id": lookup["call_id"],
                "output": '{"customer_id":5150}',
            },
        }
    )
    await harness.session.send({"type": "response.create"})
    write = (await harness.until("response.done"))["response"]["output"][0]
    assert write["name"] == tape[1]["name"]
    assert orjson.loads(write["arguments"]) == {"customer_id": 5150}
    assert harness.fake.tool_results[lookup["call_id"]] == '{"customer_id":5150}'
    assert len(harness.fake.transcripts) == 1


async def test_native_cancellation_keeps_only_delivered_audio_and_drains_the_session(native_seams):
    harness, _ = native_seams
    await harness.start(SessionShape(script="orders", audible=True, audio_ms=2000, stream_ms=20), [])
    await harness.caller(caller_speech_pcm(CALLER_SPEECH_MS, 24000))
    audio = await harness.until("response.audio.delta")
    await harness.session.send({"type": "conversation.item.truncate", "item_id": audio["item_id"], "audio_end_ms": 20})
    done = await harness.until("response.done")
    assert done["response"]["status"] == "cancelled"
    pcm = b"".join(
        base64.b64decode(event["delta"]) for event in harness.events if event["type"] == "response.audio.delta"
    )
    assert 0 < len(pcm) < 24000 * 2 * 2
    assert not any(reply["completed"] for reply in harness.fake.replies)
    await harness.close()
    assert all(
        task.done() for task in set(harness.session.inputs) | harness.session.replies | harness.session.publishing
    )


async def test_native_teardown_closes_uncommitted_recognition(native_seams):
    harness, _ = native_seams
    await harness.start(SessionShape(script="orders"), [])
    await harness.provider.send_audio(harness.session, caller_speech_pcm(100, 24000))
    await harness.close()
    assert not harness.fake.requests
    assert all(
        task.done() for task in set(harness.session.inputs) | harness.session.replies | harness.session.publishing
    )
