from pathlib import Path

import numpy as np
import pytest

from src.ai.eou.detector import (
    SAMPLE_RATE,
    WINDOW_SAMPLES,
    EndOfUtteranceDetector,
    end_of_utterance_detector,
)
from src.ai.eou.whisper_features import compute_whisper_log_mel_features
from src.config import CONFIG
from src.handlers.call_helpers.caller_turn_engine import CallerTurnEngine, CommitCallerTurn
from src.handlers.call_helpers.constants import eou_rung_thresholds
from src.handlers.call_helpers.endpointer import require_manual_turns_servable, score_caller_window

FIRST_RUNG = eou_rung_thresholds()[0]


@pytest.fixture(autouse=True)
def _clear_detector_cache():
    end_of_utterance_detector.cache_clear()
    yield
    end_of_utterance_detector.cache_clear()


@pytest.mark.parametrize("seconds", [0.2, 1.0, 8.0, 20.0])
def test_any_audio_length_yields_the_models_fixed_window(seconds):
    audio = np.zeros(int(SAMPLE_RATE * seconds), dtype=np.float32)

    window = audio[-WINDOW_SAMPLES:] if len(audio) > WINDOW_SAMPLES else np.pad(audio, (WINDOW_SAMPLES - len(audio), 0))
    features = compute_whisper_log_mel_features(window.astype(np.float32), do_normalize=True)

    assert window.shape == (WINDOW_SAMPLES,)
    assert features.shape == (80, 800)


@pytest.mark.skipif(not Path(CONFIG.EOU_MODEL_PATH).is_file(), reason="EOU model not present in this environment")
@pytest.mark.parametrize("seconds", [0.5, 8.0, 30.0])
def test_the_real_model_returns_a_probability_for_any_audio_length(seconds):
    detector = end_of_utterance_detector()
    assert isinstance(detector, EndOfUtteranceDetector)
    audio = (0.3 * np.sin(2 * np.pi * 220 * np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE)).astype(np.float32)

    decision = detector.decide(audio, FIRST_RUNG)

    assert 0.0 <= decision.probability <= 1.0
    assert decision.complete is (decision.probability > FIRST_RUNG)


@pytest.mark.skipif(not Path(CONFIG.EOU_MODEL_PATH).is_file(), reason="EOU model not present in this environment")
def test_the_real_model_actually_reads_the_audio_rather_than_answering_a_constant():
    detector = end_of_utterance_detector()
    base = (0.3 * np.sin(2 * np.pi * 220 * np.arange(SAMPLE_RATE * 3) / SAMPLE_RATE)).astype(np.float32)
    variants = [
        base,
        np.concatenate([base, np.zeros(SAMPLE_RATE, dtype=np.float32)]),
        np.zeros(SAMPLE_RATE * 3, dtype=np.float32),
    ]

    probabilities = [detector.decide(v, FIRST_RUNG).probability for v in variants]

    assert len({round(p, 3) for p in probabilities}) > 1


@pytest.mark.skipif(not Path(CONFIG.EOU_MODEL_PATH).is_file(), reason="EOU model not present in this environment")
def test_the_real_model_drives_the_turn_engine_in_the_direction_it_scores():
    frames = tuple(bytes(320) for _ in range(50))
    decision = score_caller_window(frames, 8000, FIRST_RUNG)

    engine = CallerTurnEngine(clock=lambda: 1000.0, echo_free_input=True)
    engine.caller_audio(frames[0], 8000)
    engine.voice_started()
    engine.voice_ended()
    scored = engine.endpoint_scored(engine.score_in_flight, decision.complete, decision.probability)

    assert any(isinstance(i, CommitCallerTurn) for i in scored) is decision.complete


def test_a_missing_model_refuses_to_boot_instead_of_degrading(monkeypatch, tmp_path):
    monkeypatch.setattr(CONFIG, "EOU_MODEL_PATH", str(tmp_path / "absent.onnx"))

    with pytest.raises(RuntimeError, match="EOU model did not load"):
        require_manual_turns_servable()


def test_an_unloadable_model_refuses_to_boot_instead_of_degrading(monkeypatch, tmp_path):
    broken = tmp_path / "broken.onnx"
    broken.write_bytes(b"not a model")
    monkeypatch.setattr(CONFIG, "EOU_MODEL_PATH", str(broken))

    with pytest.raises(Exception, match="Protobuf parsing failed"):
        require_manual_turns_servable()
