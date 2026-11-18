import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

import grpc
from yandex.cloud.ai.stt.v3 import stt_pb2
from yandex.cloud.ai.stt.v3.stt_service_pb2_grpc import RecognizerStub

from src.config import CONFIG
from src.infrastructure.speechkit import SpeechWord, speechkit_channel, speechkit_metadata

logger = logging.getLogger(__name__)

STT_STREAM_TIMEOUT_SECONDS = 3600.0
STT_LANGUAGE = "ru-RU"

PARTIAL_EVENT = "partial"
FINAL_EVENT = "final"
CLIP_TRANSCRIPTION_TIMEOUT_SECONDS = 5.0
MAX_SPOKEN_CHARS_PER_SECOND = 30
TRANSCRIPT_CHARS_SLACK = 6


def transcript_outruns_forwarded_speech(text: str, forwarded_ms: float | None) -> bool:
    if forwarded_ms is None:
        return False
    return len(text.strip()) > forwarded_ms / 1000 * MAX_SPOKEN_CHARS_PER_SECOND + TRANSCRIPT_CHARS_SLACK


class RecognitionModeEnum(StrEnum):
    LIVE = "live"
    CLIP = "clip"


PROCESSING_TYPES = {
    RecognitionModeEnum.LIVE: stt_pb2.RecognitionModelOptions.REAL_TIME,
    RecognitionModeEnum.CLIP: stt_pb2.RecognitionModelOptions.FULL_DATA,
}


@dataclass(frozen=True)
class TranscriptUpdate:
    text: str
    is_final: bool
    words: tuple[SpeechWord, ...] = ()

    def caller_final_text(self, partial: str) -> str:
        if not partial or len(self.words) < 2 or self.text != f"{partial} {partial}":
            return self.text
        middle = len(self.words) // 2
        start, end = self.words[0].start_ms, self.words[middle - 1].end_ms
        tail_start, tail_end = self.words[middle].start_ms, self.words[-1].end_ms
        if (
            0 <= start < tail_start < end <= tail_end
            and not transcript_outruns_forwarded_speech(partial, end - start)
            and transcript_outruns_forwarded_speech(partial, tail_end - tail_start)
            and " ".join(word.text for word in self.words[:middle]) == partial
        ):
            return self.text[: len(partial)]
        return self.text


@dataclass
class ClipTranscriptionUsage:
    submitted_bytes: int = 0
    sent_bytes: int = 0
    send_finished: bool = False
    completed: bool = False


class TranscriptionStream(Protocol):
    async def send(self, pcm16: bytes) -> None: ...

    async def finish(self) -> None: ...

    def __aiter__(self) -> AsyncIterator[TranscriptUpdate]: ...


class SpeechTranscriber(Protocol):
    def open(self, sample_rate: int, timeout: float, mode: RecognitionModeEnum) -> TranscriptionStream: ...


class YandexTranscriptionStream(TranscriptionStream):
    def __init__(self, sample_rate: int, timeout: float, mode: RecognitionModeEnum) -> None:
        self.sample_rate = sample_rate
        self.timeout = timeout
        self.processing_type = PROCESSING_TYPES[mode]
        self.lock = asyncio.Lock()
        self.call: grpc.aio.StreamStreamCall | None = None
        self.closed = False

    async def _initialize(self) -> grpc.aio.StreamStreamCall:
        if self.closed:
            raise ConnectionError("Recognition stream is closed")
        if self.call is None:
            self.call = RecognizerStub(speechkit_channel(CONFIG.SPEECHKIT_STT_ENDPOINT)).RecognizeStreaming(
                timeout=self.timeout,
                metadata=speechkit_metadata(),
            )
            await self.call.write(
                stt_pb2.StreamingRequest(
                    session_options=stt_pb2.StreamingOptions(
                        recognition_model=stt_pb2.RecognitionModelOptions(
                            audio_format=stt_pb2.AudioFormatOptions(
                                raw_audio=stt_pb2.RawAudio(
                                    audio_encoding=stt_pb2.RawAudio.LINEAR16_PCM,
                                    sample_rate_hertz=self.sample_rate,
                                ),
                            ),
                            text_normalization=stt_pb2.TextNormalizationOptions(
                                text_normalization=stt_pb2.TextNormalizationOptions.TEXT_NORMALIZATION_DISABLED,
                            ),
                            language_restriction=stt_pb2.LanguageRestrictionOptions(
                                restriction_type=stt_pb2.LanguageRestrictionOptions.WHITELIST,
                                language_code=[STT_LANGUAGE],
                            ),
                            audio_processing_type=self.processing_type,
                        ),
                        recognition_classifier=stt_pb2.RecognitionClassifierOptions(),
                        speaker_labeling=stt_pb2.SpeakerLabelingOptions(),
                    ),
                )
            )
        return self.call

    def _cancel(self) -> None:
        self.closed = True
        if self.call is not None:
            self.call.cancel()

    async def send(self, pcm16: bytes) -> None:
        try:
            async with self.lock:
                call = await self._initialize()
                await call.write(stt_pb2.StreamingRequest(chunk=stt_pb2.AudioChunk(data=pcm16)))
        except BaseException:
            self._cancel()
            raise

    async def finish(self) -> None:
        try:
            async with self.lock:
                call = await self._initialize()
                await call.done_writing()
        except BaseException:
            self._cancel()
            raise

    async def __aiter__(self) -> AsyncIterator[TranscriptUpdate]:
        try:
            async with self.lock:
                call = await self._initialize()
            while (event := await call.read()) is not grpc.aio.EOF:
                kind = event.WhichOneof("Event")
                if kind not in (PARTIAL_EVENT, FINAL_EVENT):
                    continue
                alternatives = getattr(event, kind)
                text = word_text(alternatives)
                if text:
                    yield TranscriptUpdate(text=text, is_final=kind == FINAL_EVENT, words=word_timings(alternatives))
        finally:
            self._cancel()


class YandexTranscriber:
    def open(self, sample_rate: int, timeout: float, mode: RecognitionModeEnum) -> TranscriptionStream:
        return YandexTranscriptionStream(sample_rate, timeout, mode)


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
    return tuple(SpeechWord(word.text, word.start_time_ms, word.end_time_ms) for word in words)


def get_speech_transcriber() -> SpeechTranscriber:
    return YandexTranscriber()


async def transcribe_clip(
    pcm16: bytes,
    sample_rate: int,
    usage: ClipTranscriptionUsage,
) -> AsyncIterator[tuple[SpeechWord, ...]]:
    if not pcm16:
        return
    stream = get_speech_transcriber().open(sample_rate, CLIP_TRANSCRIPTION_TIMEOUT_SECONDS, RecognitionModeEnum.CLIP)

    async def write() -> None:
        chunk_bytes = sample_rate * 2 // 10
        for start in range(0, len(pcm16), chunk_bytes):
            chunk = pcm16[start : start + chunk_bytes]
            usage.submitted_bytes += len(chunk)
            await stream.send(chunk)
            usage.sent_bytes += len(chunk)
        await stream.finish()
        usage.send_finished = True

    async with asyncio.timeout(CLIP_TRANSCRIPTION_TIMEOUT_SECONDS), asyncio.TaskGroup() as tasks:
        tasks.create_task(write())
        async for update in stream:
            if update.is_final:
                yield update.words
    usage.completed = True
