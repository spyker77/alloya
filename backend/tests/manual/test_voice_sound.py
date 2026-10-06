import base64
import io
import json
import wave
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2
import numpy as np
import pytest

from tests.manual import _judge
from tests.manual import bench_voice_amplua as probe
from tests.manual._voice_sound import CASES, RATE, VoiceLane, speech_excerpt, wav_bytes, word_distance


def test_voice_bank_preserves_every_planned_attempt_and_counterbalances_order():
    arms = [{"lane": lane.value, "voice": "lera", "role": "friendly"} for lane in VoiceLane]
    planned = probe.planned_attempts(CASES, arms, 2)
    assert len(planned) == 12 * 3 * 2
    assert len({(row["case"], row["lane"], row["repeat"]) for row in planned}) == len(planned)
    assert Counter(row["lane"] for row in planned) == {lane.value: 24 for lane in VoiceLane}
    assert planned[0]["lane"] != planned[3]["lane"]
    assert all(case.context and case.reply and case.delivery for case in CASES)


def test_voice_transcript_distance_is_symmetric_in_normalization_not_missing_words():
    assert word_distance("Всё, хорошо!", "все хорошо") == 0
    assert word_distance("Не записано", "Записано") == 0.5
    assert word_distance("Цена — три тысячи рублей", "") == 1
    with pytest.raises(ValueError):
        word_distance("", "Цена")


def test_voice_capture_retains_transcript_fragments_and_audio_offsets_without_false_onset():
    row = {"events": []}
    pcm = bytearray()
    clock = probe.time.monotonic()
    for kind in ("response.output_audio.delta", "session.output_audio.delta"):
        probe.observe_audio(row, pcm, {"type": kind, "delta": base64.b64encode(bytes(240)).decode()}, clock)
    assert "first_non_silent_packet_s" not in row
    assert row["events"][1]["offset"] == 240
    assert len(pcm) == 480
    fragment = {"type": "response.output_audio_transcript.delta", "delta": "три тысячи"}
    probe.observe_audio(row, pcm, fragment, clock)
    assert row["events"][-1]["delta"] == "три тысячи"
    audible = np.full(240, -32768, dtype="<i2").tobytes()
    probe.observe_audio(
        row,
        pcm,
        {"type": "session.output_audio.delta", "delta": base64.b64encode(audible).decode()},
        clock,
    )
    assert row["first_non_silent_packet_s"] >= row["first_packet_s"]
    with pytest.raises(ValueError):
        probe.observe_audio(row, pcm, {"type": "session.output_audio.delta", "delta": "AQ=="}, clock)
    with pytest.raises(ValueError):
        probe.observe_audio(
            row,
            bytearray(probe.MAX_AUDIO_BYTES),
            {"type": "session.output_audio.delta", "delta": "AQA="},
            clock,
        )


def test_delivery_excerpt_keeps_padding_and_internal_pauses_without_rewriting_capture():
    samples = np.zeros(RATE * 3, dtype="<i2")
    samples[RATE : RATE + RATE // 4] = 1000
    samples[RATE * 2 : RATE * 2 + RATE // 4] = 1000
    pcm = samples.tobytes()
    excerpt, start, end = speech_excerpt(pcm, RATE)
    assert start == 0.75
    assert end == 2.5
    assert excerpt == pcm[int(start * RATE) * 2 : int(end * RATE) * 2]
    assert bytes(RATE) in excerpt
    assert speech_excerpt(bytes(RATE * 2), RATE) == (bytes(RATE * 2), 0, 1)
    with wave.open(io.BytesIO(wav_bytes(excerpt, RATE)), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getframerate() == RATE
        assert wav.readframes(wav.getnframes()) == excerpt


async def test_failed_speechkit_capture_is_retained_without_a_latency_or_zero_cost(monkeypatch):
    async def unavailable(text, voice, role, sample_rate, timeout, usage):
        assert usage.attempts == []
        raise RuntimeError("synthetic provider failure")

    monkeypatch.setattr(
        probe,
        "synthesize_timed_line",
        AsyncMock(side_effect=unavailable),
    )
    row, pcm = await probe.capture(CASES[0], VoiceLane.SPEECHKIT, "lera", "friendly", b"")
    assert pcm == b""
    assert "synthetic provider failure" in row["error"]
    assert "buffer_ready_s" not in row
    assert row["cost_usd"] is None


async def test_audio_judge_rejects_missing_duplicate_and_truncated_verdicts(monkeypatch):
    item = {
        "sample_id": "sample-1",
        "assessable": True,
        "transcript": "Да",
        "expressiveness": 3,
        "intelligibility": 5,
        "appropriateness": 4,
        "rhythm": 3,
        "texture": 3,
        "issues": [],
    }
    payload = {
        "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps({"samples": [item]})}]}}]
    }

    class Client:
        def __init__(self, timeout):
            assert timeout == 120

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def post(self, url, headers, json):
            assert "x-goog-api-key" in headers
            assert "key=" not in url
            assert json["generationConfig"] == {
                "responseMimeType": "application/json",
                "responseJsonSchema": _judge.AudioAssessments.model_json_schema(),
            }
            assert sum("inlineData" in part for part in json["contents"][0]["parts"]) == 1
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)

    monkeypatch.setattr(_judge.httpx2, "AsyncClient", Client)
    samples = [("sample-1", wav_bytes(bytes(RATE * 2), RATE))]
    result, raw, protocol = await _judge.judge_audio("Контекст", "Подача", samples)
    assert result.samples[0].transcript == "Да"
    assert raw == payload
    assert protocol["version"] == _judge.AUDIO_JUDGE_VERSION
    assert protocol["segments"][0]["end_s"] == 1
    for items in ([], [item, item]):
        payload["candidates"][0]["content"]["parts"][0]["text"] = json.dumps({"samples": items})
        with pytest.raises(_judge.AudioJudgeError) as failure:
            await _judge.judge_audio("Контекст", "Подача", samples)
        assert failure.value.provider == payload
        assert probe.judge_failure(failure.value)["provider"] == payload
    payload["candidates"][0]["finishReason"] = "MAX_TOKENS"
    with pytest.raises(ValueError):
        await _judge.judge_audio("Контекст", "Подача", samples)
    for invalid in ([], samples * 2, [("sample-1", bytes(12 * 1024**2 + 1))]):
        with pytest.raises(ValueError):
            await _judge.judge_audio("Контекст", "Подача", invalid)


async def test_audio_judge_retains_rejected_requests_with_their_protocol(monkeypatch):
    responses = [
        httpx2.Response(
            400,
            json={"error": "Invalid argument"},
            request=httpx2.Request("POST", "https://test.invalid"),
        ),
        httpx2.Response(502, text="Unavailable", request=httpx2.Request("POST", "https://test.invalid")),
    ]
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.post.side_effect = responses
    monkeypatch.setattr(_judge.httpx2, "AsyncClient", lambda **kwargs: client)
    samples = [("sample-1", wav_bytes(bytes(RATE * 2), RATE))]
    for status, body in ((400, {"error": "Invalid argument"}), (502, {"body": "Unavailable"})):
        with pytest.raises(_judge.AudioJudgeError) as failure:
            await _judge.judge_audio("Контекст", "Подача", samples)
        assert failure.value.provider == {"status": status, "response": body}
        assert failure.value.protocol["segments"][0]["sample_id"] == "sample-1"


def test_voice_judge_controls_reject_constant_good_ratings_and_rewarding_pitch_variation():
    mapping = {name: name for name in ("original", "duplicate", "flat_pitch", "silence", "reversed")}
    rows = [
        _judge.AudioAssessment(
            sample_id=name,
            assessable=True,
            transcript="Цена",
            expressiveness=5,
            intelligibility=5,
            appropriateness=5,
            rhythm=5,
            texture=5,
            issues=[],
        )
        for name in mapping
    ]
    result = _judge.AudioAssessments(samples=rows)
    checks = probe.control_checks(result, mapping)
    assert checks["duplicate_stable"]
    assert not checks["silence_unassessable"]
    assert not checks["reversed_unintelligible"]
    assert not checks["flattening_detected"]
    rows[2].expressiveness = 1
    rows[3].assessable = False
    rows[3].transcript = ""
    for field in ("expressiveness", "intelligibility", "appropriateness", "rhythm", "texture"):
        setattr(rows[3], field, None)
    rows[4].intelligibility = 1
    assert all(probe.control_checks(result, mapping).values())


def test_voice_bank_keeps_unstarted_and_failed_attempts_visible(tmp_path):
    attempts = probe.planned_attempts(CASES[:1], [{"lane": "realtime", "voice": "lera", "role": "friendly"}], 2)
    rows = probe.retained_attempts(tmp_path, {"attempts": attempts})
    assert len(rows) == 2
    assert all(row is None for _, _, row in rows)
    path, _, _ = rows[0]
    path.mkdir()
    probe.write_json(path / "result.json", {"error": "No audible speech captured"})
    rows = probe.retained_attempts(tmp_path, {"attempts": attempts})
    assert rows[0][2]["error"] == "No audible speech captured"
    assert rows[1][2] is None
    with pytest.raises(FileExistsError):
        probe.write_json(path / "result.json", {"error": None})


async def test_voice_summary_cannot_pass_an_empty_or_partial_bank(tmp_path):
    attempts = probe.planned_attempts(CASES[:1], [{"lane": "realtime", "voice": "lera", "role": "friendly"}], 2)
    probe.write_json(tmp_path / "manifest.json", {"version": "test", "sources": {}, "attempts": attempts})
    assert await probe.summarize(SimpleNamespace(output=tmp_path, label="test")) == 1
    summary = json.loads((tmp_path / "evaluations/test/summary.json").read_text())
    assert summary["planned"] == 2
    assert summary["captured"] == 0
    assert summary["assessments_expected"] == 4
    assert summary["assessments_received"] == 0
    assert len(summary["arms"]["realtime/lera/friendly"]["errors"]) == 2


def test_audio_judge_uses_one_file_with_exact_bounded_segments():
    first = np.full(RATE, 1000, dtype="<i2").tobytes()
    second = np.full(RATE // 2, -1000, dtype="<i2").tobytes()
    data, protocol = _judge.audio_batch([("a", wav_bytes(first, RATE)), ("b", wav_bytes(second, RATE))])
    assert [(row["start_s"], row["end_s"]) for row in protocol["segments"]] == [(0, 1), (2, 2.5)]
    with wave.open(io.BytesIO(data), "rb") as wav:
        assert wav.readframes(wav.getnframes()) == first + bytes(RATE * 2) + second + bytes(RATE * 2)
    for invalid in (
        [("a", wav_bytes(first, RATE)), ("b", wav_bytes(second, 8000))],
        [("a", wav_bytes(first, 1000000))],
        [("a", wav_bytes(first, RATE)[:-2])],
    ):
        with pytest.raises(ValueError):
            _judge.audio_batch(invalid)


def test_identical_audio_rating_drift_cannot_pass_the_voice_comparison():
    row = {
        "case": "price",
        "condition": "clean",
        "pcm_sha256": "same",
        "attempt": "a",
        **dict.fromkeys(_judge.AUDIO_RATING_FIELDS, 5),
    }
    duplicate = {**row, "attempt": "b"}
    assert probe.duplicate_rating_checks([row, duplicate])["passed"]
    duplicate["expressiveness"] = 3
    result = probe.duplicate_rating_checks([row, duplicate])
    assert not result["passed"]
    assert result["groups"] == 1
    assert result["consistent"] == 0
    assert result["disagreements"][0]["ratings"] == {"expressiveness": [5, 3]}
    assert not probe.duplicate_rating_checks([])["passed"]
