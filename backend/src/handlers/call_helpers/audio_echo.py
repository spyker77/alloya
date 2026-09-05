from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from pywebrtc_audio import AudioProcessor

from src.config import CONFIG
from src.handlers.call_helpers.constants import AUDIO

FRAME_MS = 20
FRAME_S = FRAME_MS / 1000
FAR_END_LATE_S = 0.1


@dataclass
class FarEndReference:
    clock: Callable[[], float]
    frame_bytes: int = AUDIO.SAMPLE_RATE * FRAME_MS // 1000 * 2
    _scheduled: deque[tuple[float, bytes]] = field(default_factory=deque, repr=False)

    @property
    def silence(self) -> bytes:
        return b"\x00" * self.frame_bytes

    def record(self, pcm: bytes, plays_in_s: float) -> None:
        start = self.clock() + plays_in_s
        if self._scheduled:
            start = max(start, self._scheduled[-1][0] + FRAME_S)
        for offset in range(0, len(pcm), self.frame_bytes):
            piece = pcm[offset : offset + self.frame_bytes]
            if len(piece) < self.frame_bytes:
                piece = piece + b"\x00" * (self.frame_bytes - len(piece))
            self._scheduled.append((start, piece))
            start += FRAME_S

    def frame_at(self, now: float) -> bytes:
        while self._scheduled and self._scheduled[0][0] + FAR_END_LATE_S < now:
            self._scheduled.popleft()
        if self._scheduled and self._scheduled[0][0] <= now:
            return self._scheduled.popleft()[1]
        return self.silence

    def clear(self) -> None:
        self._scheduled.clear()


class EchoCanceller:
    def __init__(self, sample_rate: int) -> None:
        self._apm = AudioProcessor(
            sample_rate=sample_rate,
            echo_cancellation=True,
            noise_suppression=False,
            high_pass_filter=False,
            auto_gain_control=False,
        )

    def process(self, near: bytes, far: bytes) -> bytes:
        cancelled = self._apm.process(np.frombuffer(near, dtype=np.int16), np.frombuffer(far, dtype=np.int16))
        return np.asarray(cancelled, dtype=np.int16).tobytes()

    def reset(self) -> None:
        self._apm.reset()


def build_echo_canceller() -> EchoCanceller | None:
    if not CONFIG.TELEPHONY_ECHO_CANCELLATION:
        return None
    return EchoCanceller(AUDIO.SAMPLE_RATE)
