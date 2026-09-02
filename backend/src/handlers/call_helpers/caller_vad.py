from dataclasses import dataclass, field
from enum import StrEnum

from webrtc_noise_gain import AudioProcessor

from src.handlers.call_helpers.constants import (
    MANUAL_ENDPOINT_SILENCE_MS,
    MANUAL_SPECULATIVE_SILENCE_MS,
    MANUAL_SPEECH_ONSET_MS,
    NOISE_SUPPRESSION,
)
from src.handlers.call_helpers.pcm_audio import resample_pcm16


class VadEvent(StrEnum):
    SPEECH_STARTED = "speech_started"
    SILENCE_STARTED = "silence_started"
    SPEECH_ENDED = "speech_ended"


@dataclass
class CallerVad:
    onset_ms: int = MANUAL_SPEECH_ONSET_MS
    endpoint_silence_ms: int = MANUAL_ENDPOINT_SILENCE_MS
    speculative_silence_ms: int = MANUAL_SPECULATIVE_SILENCE_MS
    speaking: bool = False
    speculated: bool = False
    _run_ms: int = field(default=0, repr=False)
    _run_is_speech: bool = field(default=False, repr=False)

    def observe(self, is_speech: bool, frame_ms: int) -> VadEvent | None:
        self._run_ms = self._run_ms + frame_ms if is_speech == self._run_is_speech else frame_ms
        self._run_is_speech = is_speech
        if not self.speaking and is_speech and self._run_ms >= self.onset_ms:
            self.speaking = True
            self.speculated = False
            return VadEvent.SPEECH_STARTED
        if not self.speaking:
            return None
        if is_speech:
            if self.speculated and self._run_ms >= self.onset_ms:
                self.speculated = False
                return VadEvent.SPEECH_STARTED
            return None
        if self._run_ms >= self.endpoint_silence_ms:
            self.speaking = False
            return VadEvent.SPEECH_ENDED
        if not self.speculated and self._run_ms >= self.speculative_silence_ms:
            self.speculated = True
            return VadEvent.SILENCE_STARTED
        return None

    def reset(self) -> None:
        self.speaking = False
        self.speculated = False
        self._run_ms = 0
        self._run_is_speech = False


APM_CHUNK_MS = 10
APM_CHUNK_BYTES = int(NOISE_SUPPRESSION.RATE * APM_CHUNK_MS / 1000) * 2


@dataclass
class CallerVoiceProbe:
    vad: CallerVad = field(default_factory=CallerVad)
    _apm: object = field(default=None, repr=False)
    _pending: bytes = field(default=b"", repr=False)

    def observe(self, pcm: bytes, rate: int) -> list[VadEvent]:
        if self._apm is None:
            self._apm = AudioProcessor(NOISE_SUPPRESSION.AUTO_GAIN_DBFS, NOISE_SUPPRESSION.LEVEL)
        pcm16k = pcm if rate == NOISE_SUPPRESSION.RATE else resample_pcm16(pcm, rate, NOISE_SUPPRESSION.RATE)
        self._pending += pcm16k
        events = []
        while len(self._pending) >= APM_CHUNK_BYTES:
            chunk, self._pending = self._pending[:APM_CHUNK_BYTES], self._pending[APM_CHUNK_BYTES:]
            if event := self.vad.observe(bool(self._apm.Process10ms(chunk).is_speech), APM_CHUNK_MS):
                events.append(event)
        return events

    def reset(self) -> None:
        self.vad.reset()
        self._pending = b""
