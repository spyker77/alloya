import logging
from functools import cache
from pathlib import Path

import numpy as np
import onnxruntime as ort

from src.config import CONFIG

logger = logging.getLogger(__name__)

SPEECH_GATE_THREADS = 1
SPEECH_GATE_THRESHOLD = 0.5
SPEECH_GATE_CHUNK_SAMPLES = {16000: 512, 8000: 256}
SPEECH_GATE_CONTEXT_SAMPLES = {16000: 64, 8000: 32}
SPEECH_GATE_STATE_SHAPE = (2, 1, 128)


class SpeechGateModel:
    def __init__(self, model_path: Path) -> None:
        options = ort.SessionOptions()
        options.intra_op_num_threads = SPEECH_GATE_THREADS
        options.inter_op_num_threads = SPEECH_GATE_THREADS
        self._session = ort.InferenceSession(str(model_path), options, providers=["CPUExecutionProvider"])

    def probability(self, window: np.ndarray, state: np.ndarray, rate: int) -> tuple[float, np.ndarray]:
        result, next_state = self._session.run(
            None,
            {
                "input": window[None, :],
                "state": state,
                "sr": np.array(rate, dtype=np.int64),
            },
        )
        return float(result.item()), next_state


@cache
def speech_gate_model() -> SpeechGateModel | None:
    path = Path(CONFIG.SPEECH_GATE_MODEL_PATH)
    if not path.is_file():
        logger.error(f"speech gate model missing at {path}; caller onsets fall back to the suppressor's voice flag")
        return None
    model = SpeechGateModel(path)
    logger.info(f"speech gate model loaded from {path}")
    return model


class SpeechGate:
    def __init__(self, rate: int, model: SpeechGateModel | None) -> None:
        self.rate = rate
        self.chunk = SPEECH_GATE_CHUNK_SAMPLES[rate]
        self.context_size = SPEECH_GATE_CONTEXT_SAMPLES[rate]
        self.model = model
        self.state = np.zeros(SPEECH_GATE_STATE_SHAPE, dtype=np.float32)
        self.context = np.zeros(self.context_size, dtype=np.float32)
        self.pending = np.zeros(0, dtype=np.float32)
        self.probability = 1.0 if model is None else 0.0

    @property
    def open(self) -> bool:
        return self.model is None or self.probability >= SPEECH_GATE_THRESHOLD

    def observe(self, pcm: bytes) -> None:
        if self.model is None:
            return
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        self.pending = np.concatenate((self.pending, samples))
        while len(self.pending) >= self.chunk:
            chunk, self.pending = self.pending[: self.chunk], self.pending[self.chunk :]
            window = np.concatenate((self.context, chunk))
            self.probability, self.state = self.model.probability(window, self.state, self.rate)
            self.context = window[-self.context_size :]

    def reset(self) -> None:
        self.state = np.zeros(SPEECH_GATE_STATE_SHAPE, dtype=np.float32)
        self.context = np.zeros(self.context_size, dtype=np.float32)
        self.pending = np.zeros(0, dtype=np.float32)
        self.probability = 1.0 if self.model is None else 0.0


def admitted_onset(is_speech: bool, gate_open: bool, speaking: bool) -> bool:
    return is_speech and (gate_open or speaking)
