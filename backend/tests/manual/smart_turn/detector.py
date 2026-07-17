from pathlib import Path

import numpy as np

from .whisper_features import compute_whisper_log_mel_features

try:
    import onnxruntime as ort
except ImportError:  # onnxruntime is not a backend dep yet — the harness is opt-in (see README)
    ort = None

SAMPLE_RATE = 16000
WINDOW_SAMPLES = 8 * SAMPLE_RATE  # 128000 — the model's fixed 8s context


class SmartTurnDetector:
    def __init__(self, model_path: str | Path) -> None:
        if ort is None:
            raise RuntimeError("onnxruntime is not installed — see backend/tests/manual/smart_turn/README.md")
        self._session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        self._input = self._session.get_inputs()[0].name

    def _features(self, audio_16k: np.ndarray) -> np.ndarray:
        a = audio_16k
        a = a[-WINDOW_SAMPLES:] if len(a) > WINDOW_SAMPLES else np.pad(a, (WINDOW_SAMPLES - len(a), 0))
        return compute_whisper_log_mel_features(a.astype(np.float32), do_normalize=True)

    def p_complete(self, audio_16k_mono_f32: np.ndarray) -> float:
        """Probability the caller's turn is complete, given mono 16kHz float32 audio ending at the decision point."""
        feat = self._features(audio_16k_mono_f32)[None]  # (1, 80, 800)
        return float(self._session.run(None, {self._input: feat})[0].ravel()[0])

    def is_complete(self, audio_16k_mono_f32: np.ndarray, threshold: float = 0.5) -> bool:
        return self.p_complete(audio_16k_mono_f32) > threshold
