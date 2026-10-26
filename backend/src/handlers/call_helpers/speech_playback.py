from dataclasses import dataclass, field

from src.infrastructure.speechkit import SpeechWord, speech_text_through

PCM16_BYTES_PER_SAMPLE = 2
MAX_RECOVERY_AUDIO_SECONDS = 60
MIN_RECOVERY_AUDIO_SECONDS = 0.3
MAX_CONCURRENT_RECOVERIES = 2


@dataclass
class SpeechPlayback:
    sample_rate: int
    position_offset_ms: int = 0
    sent_bytes: int = 0
    queued_until: float = 0.0
    stopped_ms: int | None = None
    confirmed_stop_ms: int | None = None
    pcm: bytearray = field(default_factory=bytearray)
    words: tuple[SpeechWord, ...] = ()
    completed_prefixes: list[tuple[int, str]] = field(default_factory=list)

    def sent(self, pcm: bytes, now: float) -> None:
        if self.stopped_ms is not None:
            return
        self.sent_bytes += len(pcm)
        self.queued_until = max(self.queued_until, now) + len(pcm) / (self.sample_rate * PCM16_BYTES_PER_SAMPLE)
        remaining = self.sample_rate * PCM16_BYTES_PER_SAMPLE * MAX_RECOVERY_AUDIO_SECONDS - len(self.pcm)
        self.pcm.extend(pcm[:remaining])

    def played_ms(self, now: float) -> int:
        if self.stopped_ms is not None:
            return self.stopped_ms
        total_ms = self.sent_bytes * 1000 / (self.sample_rate * PCM16_BYTES_PER_SAMPLE)
        return max(0, int(total_ms - max(0.0, self.queued_until - now) * 1000))

    def stop(self, now: float) -> None:
        if self.stopped_ms is None:
            self.stopped_ms = self.played_ms(now)

    def heard_audio(self) -> bytes:
        count = self.heard_limit_ms() * self.sample_rate * PCM16_BYTES_PER_SAMPLE // 1000
        return bytes(self.pcm[:count])

    def heard_limit_ms(self) -> int:
        if self.stopped_ms is not None:
            return self.stopped_ms
        return self.sent_bytes * 1000 // (self.sample_rate * PCM16_BYTES_PER_SAMPLE)

    def heard_text(self) -> str:
        limit = self.heard_limit_ms()
        prefixes = [(end, text) for end, text in self.completed_prefixes if end <= limit]
        if not prefixes:
            return speech_text_through(self.words, limit)
        end, text = prefixes[-1]
        suffix = tuple(word for word in self.words if word.start_ms >= end)
        return " ".join([text, speech_text_through(suffix, limit)]).strip()
