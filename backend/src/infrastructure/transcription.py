import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from src.infrastructure.speechkit import get_ai_studio

logger = logging.getLogger(__name__)

STT_STREAM_TIMEOUT_SECONDS = 3600.0
STT_LANGUAGE = "ru-RU"

PARTIAL_EVENT = "partial"
FINAL_EVENT = "final"


@dataclass(frozen=True)
class TranscriptUpdate:
    text: str
    is_final: bool


class TranscriptionStream(Protocol):
    async def send(self, pcm16: bytes) -> None: ...

    async def finish(self) -> None: ...

    def __aiter__(self) -> AsyncIterator[TranscriptUpdate]: ...


class SpeechTranscriber(Protocol):
    def open(self, sample_rate: int) -> TranscriptionStream: ...


class YandexTranscriptionStream:
    def __init__(self, stream) -> None:
        self.stream = stream

    async def send(self, pcm16: bytes) -> None:
        await self.stream.write(pcm16)

    async def finish(self) -> None:
        await self.stream.done_writing()

    async def __aiter__(self) -> AsyncIterator[TranscriptUpdate]:
        async for event in self.stream:
            kind = str(getattr(event, "event_type", "")).split(".")[-1]
            if kind not in (PARTIAL_EVENT, FINAL_EVENT):
                continue
            text = word_text(getattr(event, kind, None))
            if text:
                yield TranscriptUpdate(text=text, is_final=kind == FINAL_EVENT)


class YandexTranscriber:
    def open(self, sample_rate: int) -> TranscriptionStream:
        speechkit = get_ai_studio().speechkit
        handle = speechkit.speech_to_text(
            audio_format=speechkit.AudioFormat.PCM16(sample_rate),
            language_codes=[STT_LANGUAGE],
            text_normalization=True,
        )
        return YandexTranscriptionStream(handle.create_bistream(timeout=STT_STREAM_TIMEOUT_SECONDS))


def word_text(alternatives) -> str:
    options = getattr(alternatives, "alternatives", None) or []
    if not options:
        return ""
    return " ".join(word.text for word in getattr(options[0], "words", []))


def get_speech_transcriber() -> SpeechTranscriber:
    return YandexTranscriber()
