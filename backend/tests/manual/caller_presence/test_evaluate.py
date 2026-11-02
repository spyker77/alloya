import json
import sys
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from . import evaluate
from ._data import compose_validation, digest
from .evaluate import Independence, evaluate_recording, onset_events, score_events, verify_independence


def test_event_scoring_rejects_false_and_missing_onsets():
    intervals = [{"start_sample": 8000, "end_sample": 16000}]
    healthy = np.r_[np.zeros(50), np.ones(50), np.zeros(100)]
    assert score_events(onset_events(healthy, 0.9), intervals, 900)["passed"]
    for probabilities in (np.ones(200), np.zeros(200), np.r_[np.zeros(98), np.ones(102)]):
        assert not score_events(onset_events(probabilities, 0.9), intervals, 900)["passed"]
    isolated_frame = np.zeros(200)
    isolated_frame[50] = 1
    assert not score_events(onset_events(isolated_frame, 0.9), intervals, 900)["passed"]
    repeated_echo = healthy.copy()
    repeated_echo[150:] = 1
    assert not score_events(onset_events(repeated_echo, 0.9), intervals, 900)["passed"]
    assert score_events(onset_events(np.zeros(200), 0.9), [], 900)["passed"]
    assert not score_events(onset_events(np.ones(200), 0.9), [], 900)["passed"]


def test_source_independence_does_not_confuse_new_bytes_with_new_voices():
    seen = [{"sha256": "old", "voice": "speaker-a"}]
    new = [{"sha256": "new", "voice": "speaker-b"}]
    verify_independence(new, seen, Independence.VOICE)
    for source in ({"sha256": "old", "voice": "speaker-b"}, {"sha256": "new", "voice": "speaker-a"}):
        with pytest.raises(ValueError, match="overlaps inspected"):
            verify_independence([source], seen, Independence.VOICE)
    verify_independence([{"sha256": "new", "voice": "speaker-a"}], seen, Independence.RECORDING)


def test_recording_rejects_sustained_echo_and_invalid_coverage(tmp_path, monkeypatch):
    raw = bytes(8000 * 4 * 2)
    (tmp_path / "audio.pcm").write_bytes(raw)
    asset = {"path": "audio.pcm", "sha256": digest(raw)}
    row = {
        "id": "test",
        "group": "test",
        "condition": "echo",
        "input": asset,
        "reference": asset,
        "intervals": [{"start_sample": 8000, "end_sample": 16000}],
        "max_delay_ms": 900,
    }
    monkeypatch.setattr(
        evaluate,
        "build_noise_suppressor",
        lambda: SimpleNamespace(process_with_voice=lambda pcm: (pcm, (False, False))),
    )
    probabilities = iter(np.r_[np.zeros(50), np.ones(125), np.zeros(25)])
    session = SimpleNamespace(run=lambda *args: (None, np.array([[0, next(probabilities)]])))
    result = evaluate_recording(row, tmp_path, session, 0.9)
    assert not result["presence_events"]["passed"]
    assert result["presence_events"]["false_positive_runs_samples"]
    assert not result["bridge_still_speaking_at_end"]
    monkeypatch.setattr(
        evaluate,
        "build_noise_suppressor",
        lambda: SimpleNamespace(process_with_voice=lambda pcm: (pcm, (True, True))),
    )
    probabilities = iter(np.r_[np.zeros(50), np.ones(50), np.zeros(100)])
    result = evaluate_recording(row, tmp_path, session, 0.9)
    assert result["presence_events"]["passed"]
    assert result["bridge_still_speaking_at_end"]
    assert not result["bridge_events"]["passed"]
    voice = iter([True] * 175 + [False] * 25)
    monkeypatch.setattr(
        evaluate,
        "build_noise_suppressor",
        lambda: SimpleNamespace(process_with_voice=lambda pcm: (pcm, [next(voice)] * 2)),
    )
    probabilities = iter(np.r_[np.zeros(50), np.ones(50), np.zeros(100)])
    result = evaluate_recording(row, tmp_path, session, 0.9)
    assert not result["bridge_still_speaking_at_end"]
    assert result["bridge_events"]["longest_negative_speech_ms"] > row["max_delay_ms"]
    assert not result["bridge_events"]["passed"]
    monkeypatch.setattr(
        evaluate,
        "build_noise_suppressor",
        lambda: SimpleNamespace(process_with_voice=lambda pcm: (pcm, [next(voice), next(voice)])),
    )
    for duration_ms in (900, 910, 920):
        voiced_chunks = (2000 + duration_ms) // 10
        voice = iter([True] * voiced_chunks + [False] * (400 - voiced_chunks))
        probabilities = iter(np.r_[np.zeros(50), np.ones(50), np.zeros(100)])
        result = evaluate_recording(row, tmp_path, session, 0.9)
        assert result["bridge_events"]["longest_negative_speech_ms"] == duration_ms
        assert result["bridge_events"]["passed"] == (duration_ms <= row["max_delay_ms"])
    for invalid in ([], [{"start_sample": 8000, "end_sample": 40000}]):
        if not invalid:
            (tmp_path / "audio.pcm").write_bytes(b"")
            asset["sha256"] = digest(b"")
        else:
            (tmp_path / "audio.pcm").write_bytes(raw)
            asset["sha256"] = digest(raw)
        with pytest.raises(ValueError, match=r"paired complete frames|covered caller"):
            evaluate_recording(row | {"intervals": invalid}, tmp_path, session, 0.9)


def test_runner_rejects_unrelated_compositions_and_empty_bank(tmp_path, monkeypatch):
    pcm = np.rint(np.sin(np.arange(8000) * 0.2) * 1000).astype("<i2").tobytes()
    with wave.open(str(tmp_path / "source.wav"), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(pcm)
    source = {
        "id": "new",
        "path": "source.wav",
        "sha256": digest((tmp_path / "source.wav").read_bytes()),
        "pcm_sha256": digest(pcm),
        "resampled_sha256": digest(pcm),
        "rate": 8000,
        "voice": "new",
    }
    recipe = {
        "samples": 48000,
        "caller_start_sample": 8000,
        "reference_gap_samples": 4000,
        "reference_gain": 0.65,
        "clear_intervals": [],
        "echo_taps": [[640, 1]],
        "echo_gain": 0.18,
        "gain_switch_sample": 16000,
        "gain_after": 1,
        "caller_gain": 1,
    }
    row = {"source_id": "new", "reference_source_id": "new", "composition": recipe}
    user, reference, intervals = compose_validation(row, {"new": np.frombuffer(pcm, "<i2").astype(np.float32) / 32768})
    (tmp_path / "user.pcm").write_bytes(bytes(len(user)))
    (tmp_path / "reference.pcm").write_bytes(reference)
    row.update(
        input={"path": "user.pcm", "sha256": digest(bytes(len(user)))},
        reference={"path": "reference.pcm", "sha256": digest(reference)},
        intervals=intervals,
    )
    (tmp_path / "seen.json").write_text("[]")
    (tmp_path / "model.onnx").write_bytes(b"model")
    manifest = {
        "model_sha256": digest(b"model"),
        "seen_sources": {"path": "seen.json", "sha256": digest(b"[]")},
        "sources": [source],
        "recordings": [row],
        "independence": "voice",
    }
    for index, rows in enumerate(([row], [])):
        (tmp_path / "manifest.json").write_text(json.dumps(manifest | {"recordings": rows}))
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "evaluate",
                "--manifest",
                str(tmp_path / "manifest.json"),
                "--data-root",
                str(tmp_path),
                "--model",
                str(tmp_path / "model.onnx"),
                "--output",
                str(tmp_path / f"result-{index}"),
            ],
        )
        with pytest.raises(ValueError, match=r"source lineage|bank is empty"):
            evaluate.main()
