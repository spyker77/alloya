from pathlib import Path

import numpy as np
import pytest

from src.config import CONFIG
from src.handlers.call_helpers import speech_gate as gate_module
from src.handlers.call_helpers.caller_vad import APM_CHUNK_BYTES, CallerVoiceProbe, VadEvent
from src.handlers.call_helpers.constants import MANUAL_SPEECH_ONSET_MS
from src.handlers.call_helpers.speech_gate import (
    SPEECH_GATE_CHUNK_SAMPLES,
    SPEECH_GATE_THRESHOLD,
    SpeechGate,
    admitted_onset,
    speech_gate_model,
)


class ScriptedModel:
    def __init__(self, probabilities: list[float]) -> None:
        self.probabilities = list(probabilities)
        self.windows: list[int] = []
        self.rates: list[int] = []

    def probability(self, window: np.ndarray, state: np.ndarray, rate: int) -> tuple[float, np.ndarray]:
        self.windows.append(len(window))
        self.rates.append(rate)
        return self.probabilities.pop(0), state + 1


def pcm16(samples: int, level: int) -> bytes:
    return np.full(samples, level, dtype=np.int16).tobytes()


def test_the_gate_scores_whole_chunks_with_their_context_and_keeps_its_state():
    model = ScriptedModel([0.9, 0.2])
    gate = SpeechGate(16000, model)

    gate.observe(pcm16(300, 100))
    assert model.windows == []
    assert gate.open is False
    gate.observe(pcm16(300, 100))
    assert model.windows == [SPEECH_GATE_CHUNK_SAMPLES[16000] + 64]
    assert gate.open is True
    gate.observe(pcm16(500, 100))
    assert gate.probability == 0.2 and gate.open is False
    assert model.rates == [16000, 16000]
    assert float(gate.state.max()) == 2.0
    gate.reset()
    assert float(gate.state.max()) == 0.0 and gate.open is False and len(gate.pending) == 0


def test_the_gate_uses_the_narrowband_chunk_at_8k_and_stays_open_without_a_model():
    model = ScriptedModel([0.6])
    gate = SpeechGate(8000, model)
    gate.observe(pcm16(256, 100))

    assert model.windows == [SPEECH_GATE_CHUNK_SAMPLES[8000] + 32]
    assert gate.open is True
    unmodelled = SpeechGate(8000, None)
    unmodelled.observe(pcm16(1000, 100))
    assert unmodelled.open is True and unmodelled.probability == 1.0


def test_an_onset_needs_both_detectors_but_an_open_turn_follows_the_suppressor_alone():
    assert admitted_onset(True, True, False) is True
    assert admitted_onset(True, False, False) is False
    assert admitted_onset(True, False, True) is True
    assert admitted_onset(False, True, True) is False


def test_the_probe_does_not_open_a_turn_on_audio_the_gate_rejects(monkeypatch):
    probe = CallerVoiceProbe()
    probe._apm = type("Apm", (), {"Process10ms": lambda self, chunk: type("R", (), {"is_speech": True})()})()
    probe.gate = SpeechGate(16000, ScriptedModel([0.1] * 200))
    chunks = MANUAL_SPEECH_ONSET_MS // 10 + 20

    events = [event for _ in range(chunks) for event in probe.observe(b"\x10\x00" * (APM_CHUNK_BYTES // 2), 16000)]

    assert events == []
    probe.gate = SpeechGate(16000, ScriptedModel([0.9] * 200))
    events = [event for _ in range(chunks) for event in probe.observe(b"\x10\x00" * (APM_CHUNK_BYTES // 2), 16000)]
    assert events == [VadEvent.SPEECH_STARTED]


def test_the_shipped_model_loads_and_rejects_silence_and_white_noise():
    speech_gate_model.cache_clear()
    if not Path(CONFIG.SPEECH_GATE_MODEL_PATH).is_file():
        pytest.skip("speech gate model not installed on this host")
    gate = SpeechGate(16000, speech_gate_model())
    gate.observe(np.zeros(16000, dtype=np.int16).tobytes())
    assert gate.probability < SPEECH_GATE_THRESHOLD
    noise = (np.random.default_rng(7).standard_normal(16000) * 3000).astype(np.int16).tobytes()
    gate.reset()
    gate.observe(noise)
    assert gate.probability < SPEECH_GATE_THRESHOLD


def test_a_missing_model_is_reported_once_and_leaves_the_gate_open(monkeypatch, caplog):
    speech_gate_model.cache_clear()
    monkeypatch.setattr(CONFIG, "SPEECH_GATE_MODEL_PATH", "/nonexistent/silero.onnx")

    assert speech_gate_model() is None
    assert speech_gate_model() is None
    assert sum("speech gate model missing" in record.getMessage() for record in caplog.records) == 1
    speech_gate_model.cache_clear()
    assert SpeechGate(16000, None).open is True
    assert gate_module.SPEECH_GATE_THREADS == 1
