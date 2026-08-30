import numpy as np

from src.ai.eou.detector import (
    SAMPLE_RATE,
    WINDOW_SAMPLES,
    EndOfUtterance,
    decide_end_of_utterance,
    end_of_utterance_detector,
)
from src.handlers.call_helpers.constants import eou_rung_thresholds, manual_turns_enabled
from src.handlers.call_helpers.pcm_audio import resample_pcm16


def score_caller_window(frames: tuple[bytes, ...], rate: int, threshold: float) -> EndOfUtterance:
    pcm = b"".join(frames)
    if rate != SAMPLE_RATE:
        pcm = resample_pcm16(pcm, rate, SAMPLE_RATE)
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    return decide_end_of_utterance(samples[-WINDOW_SAMPLES:], threshold)


def require_manual_turns_servable() -> None:
    if manual_turns_enabled() and end_of_utterance_detector() is None:
        raise RuntimeError(
            "VAD_ENGINE=manual but the EOU model did not load — refusing to boot into silently degraded turn-taking"
        )


def warm_endpointer() -> None:
    detector = end_of_utterance_detector()
    if detector is None:
        return
    detector.decide(np.zeros(WINDOW_SAMPLES, dtype=np.float32), eou_rung_thresholds()[0])
