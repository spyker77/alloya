import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from src.infrastructure.speechkit import SpeechWord, get_ai_studio

logger = logging.getLogger(__name__)

STT_STREAM_TIMEOUT_SECONDS = 3600.0
STT_LANGUAGE = "ru-RU"

PARTIAL_EVENT = "partial"
FINAL_EVENT = "final"
CLIP_TRANSCRIPTION_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class TranscriptUpdate:
    text: str
    is_final: bool
    words: tuple[SpeechWord, ...] = ()


@dataclass
class ClipTranscriptionUsage:
    submitted_bytes: int = 0
    sent_bytes: int = 0
    completed: bool = False


class TranscriptionStream(Protocol):
    async def send(self, pcm16: bytes) -> None: ...

    async def finish(self) -> None: ...

    def __aiter__(self) -> AsyncIterator[TranscriptUpdate]: ...


class SpeechTranscriber(Protocol):
    def open(self, sample_rate: int, timeout: float) -> TranscriptionStream: ...


class YandexTranscriptionStream(TranscriptionStream):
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
            alternatives = getattr(event, kind, None)
            text = word_text(alternatives)
            if text:
                yield TranscriptUpdate(text=text, is_final=kind == FINAL_EVENT, words=word_timings(alternatives))


class YandexTranscriber:
    def open(self, sample_rate: int, timeout: float) -> TranscriptionStream:
        speechkit = get_ai_studio().speechkit
        handle = speechkit.speech_to_text(
            audio_format=speechkit.AudioFormat.PCM16(sample_rate),
            language_codes=[STT_LANGUAGE],
            text_normalization=True,
        )
        return YandexTranscriptionStream(handle.create_bistream(timeout=timeout))


def word_text(alternatives) -> str:
    options = getattr(alternatives, "alternatives", None) or []
    if not options:
        return ""
    return " ".join(word.text for word in getattr(options[0], "words", []))


def word_timings(alternatives) -> tuple[SpeechWord, ...]:
    options = getattr(alternatives, "alternatives", None) or []
    if not options:
        return ()
    words = getattr(options[0], "words", [])
    if any(getattr(word, "timespan", None) is None for word in words):
        return ()
    return tuple(SpeechWord(word.text, word.timespan.start_time_ms, word.timespan.end_time_ms) for word in words)


def get_speech_transcriber() -> SpeechTranscriber:
    return YandexTranscriber()


async def transcribe_clip(
    pcm16: bytes,
    sample_rate: int,
    usage: ClipTranscriptionUsage,
) -> AsyncIterator[tuple[SpeechWord, ...]]:
    if not pcm16:
        return
    stream = get_speech_transcriber().open(sample_rate, CLIP_TRANSCRIPTION_TIMEOUT_SECONDS)

    async def write() -> None:
        chunk_bytes = sample_rate * 2 // 10
        for start in range(0, len(pcm16), chunk_bytes):
            chunk = pcm16[start : start + chunk_bytes]
            usage.submitted_bytes += len(chunk)
            await stream.send(chunk)
            usage.sent_bytes += len(chunk)
        await stream.finish()

    async with asyncio.timeout(CLIP_TRANSCRIPTION_TIMEOUT_SECONDS), asyncio.TaskGroup() as tasks:
        tasks.create_task(write())
        async for update in stream:
            if update.is_final:
                yield update.words
    usage.completed = True
