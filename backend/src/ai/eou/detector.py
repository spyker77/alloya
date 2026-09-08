import logging
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import numpy as np
import onnxruntime as ort

from src.ai.eou.whisper_features import compute_whisper_log_mel_features
from src.config import CONFIG

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
WINDOW_SAMPLES = 8 * SAMPLE_RATE
EOU_INFERENCE_THREADS = 1


@dataclass(frozen=True)
class EndOfUtterance:
    complete: bool
    probability: float


class EndOfUtteranceDetector:
    def __init__(self, model_path: Path) -> None:
        options = ort.SessionOptions()
        options.intra_op_num_threads = EOU_INFERENCE_THREADS
        options.inter_op_num_threads = EOU_INFERENCE_THREADS
        self._session = ort.InferenceSession(str(model_path), options, providers=["CPUExecutionProvider"])
        self._input = self._session.get_inputs()[0].name

    def _features(self, audio: np.ndarray) -> np.ndarray:
        window = (
            audio[-WINDOW_SAMPLES:] if len(audio) > WINDOW_SAMPLES else np.pad(audio, (WINDOW_SAMPLES - len(audio), 0))
        )
        return compute_whisper_log_mel_features(window.astype(np.float32), do_normalize=True)

    def decide(self, audio_16k_mono_f32: np.ndarray, threshold: float) -> EndOfUtterance:
        probability = float(
            self._session.run(
                None,
                {self._input: self._features(audio_16k_mono_f32)[None]},
            )[0].ravel()[0]
        )
        return EndOfUtterance(complete=probability > threshold, probability=probability)


@cache
def end_of_utterance_detector() -> EndOfUtteranceDetector:
    path = Path(CONFIG.EOU_MODEL_PATH)
    if not path.is_file():
        raise RuntimeError(f"the EOU model did not load — missing at {path}")
    detector = EndOfUtteranceDetector(path)
    logger.info(f"EOU model loaded from {path}")
    return detector


def decide_end_of_utterance(audio_16k_mono_f32: np.ndarray, threshold: float) -> EndOfUtterance:
    return end_of_utterance_detector().decide(audio_16k_mono_f32, threshold)
