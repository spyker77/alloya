import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from functools import cache

import grpc
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_fixed
from yandex.cloud.ai.tts.v3 import tts_pb2
from yandex.cloud.ai.tts.v3.tts_service_pb2_grpc import SynthesizerStub
from yandex_ai_studio_sdk import AsyncAIStudio
from yandex_ai_studio_sdk.retry import NoRetryPolicy

from src.config import CONFIG
from src.infrastructure.yandex import YANDEX_DATA_LOGGING_HEADER
from src.infrastructure.yandex_sdk_compat import install_yandex_stream_callback_compatibility

TTS_SERVICE_NAME = "ai-tts-v3"
STT_SERVICE_NAME = "ai-stt-v3"
MP3_FORMAT = tts_pb2.AudioFormatOptions(
    container_audio=tts_pb2.ContainerAudio(container_audio_type=tts_pb2.ContainerAudio.MP3)
)
LOUDNESS_NORMALIZATION = tts_pb2.UtteranceSynthesisRequest.LUFS

TTS_INJECTED_TIMEOUT_SECONDS = 2.0
TTS_ANSWER_TIMEOUT_SECONDS = 8.0
TTS_PREVIEW_TIMEOUT_SECONDS = 8.0
TTS_MAX_ATTEMPTS = 2
TTS_RETRY_DELAY_SECONDS = 0.15
SPEECHKIT_CHANNEL_OPTIONS = (
    ("grpc.keepalive_time_ms", 60_000),
    ("grpc.keepalive_timeout_ms", 5_000),
    ("grpc.max_reconnect_backoff_ms", 5_000),
)


@dataclass(frozen=True)
class SpeechWord:
    text: str
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class SynthesizedSpeech:
    data: bytes
    words: tuple[SpeechWord, ...]

    def text_through(self, played_ms: int) -> str:
        return speech_text_through(self.words, played_ms)


SPOKEN_LINE_CACHE_BYTES = 64 * 1024 * 1024
ANSWER_PART_GAP_MS = 200
PCM16_BYTES = 2


def join_speech(
    first: SynthesizedSpeech,
    second: SynthesizedSpeech,
    sample_rate: int,
    gap_ms: int,
) -> SynthesizedSpeech:
    gap = bytes(sample_rate * PCM16_BYTES * gap_ms // 1000)
    offset_ms = len(first.data) * 1000 // (sample_rate * PCM16_BYTES) + gap_ms
    words = (
        *first.words,
        *(SpeechWord(word.text, word.start_ms + offset_ms, word.end_ms + offset_ms) for word in second.words),
    )
    return SynthesizedSpeech(first.data + gap + second.data, words)


@dataclass(frozen=True)
class SpokenLineKey:
    text: str
    voice: str
    role: str
    sample_rate: int


class SpokenLineCache:
    def __init__(self, budget_bytes: int) -> None:
        self.budget_bytes = budget_bytes
        self.size_bytes = 0
        self._entries: OrderedDict[SpokenLineKey, SynthesizedSpeech] = OrderedDict()

    def get(self, key: SpokenLineKey) -> SynthesizedSpeech | None:
        speech = self._entries.get(key)
        if speech is not None:
            self._entries.move_to_end(key)
        return speech

    def put(self, key: SpokenLineKey, speech: SynthesizedSpeech) -> None:
        if len(speech.data) > self.budget_bytes:
            return
        previous = self._entries.pop(key, None)
        if previous is not None:
            self.size_bytes -= len(previous.data)
        self._entries[key] = speech
        self.size_bytes += len(speech.data)
        while self.size_bytes > self.budget_bytes:
            _, evicted = self._entries.popitem(last=False)
            self.size_bytes -= len(evicted.data)

    def clear(self) -> None:
        self._entries.clear()
        self.size_bytes = 0


SPOKEN_LINES = SpokenLineCache(SPOKEN_LINE_CACHE_BYTES)


def speech_text_through(words: tuple[SpeechWord, ...], played_ms: int) -> str:
    previous_start = previous_end = 0
    heard = []
    for word in words:
        if word.start_ms < previous_start or word.end_ms < previous_end or word.end_ms <= word.start_ms:
            return ""
        previous_start = word.start_ms
        previous_end = word.end_ms
        if word.end_ms <= played_ms:
            heard.append(word.text)
    return " ".join(heard)


def is_retryable_synthesis_error(error: BaseException) -> bool:
    cause = error.__cause__ if isinstance(error, SpeechSynthesisError) else error
    return isinstance(cause, grpc.aio.AioRpcError) and cause.code() == grpc.StatusCode.UNAVAILABLE


SPEECHKIT_CHANNELS: dict[tuple[str, bool], tuple[asyncio.AbstractEventLoop, grpc.aio.Channel]] = {}


def speechkit_channel(endpoint: str) -> grpc.aio.Channel:
    loop = asyncio.get_running_loop()
    key = (endpoint, CONFIG.SPEECHKIT_TLS)
    cached = SPEECHKIT_CHANNELS.get(key)
    if (
        cached is not None
        and cached[0] is loop
        and not loop.is_closed()
        and cached[1].get_state() is not grpc.ChannelConnectivity.SHUTDOWN
    ):
        return cached[1]
    channel = (
        grpc.aio.secure_channel(key[0], grpc.ssl_channel_credentials(), options=SPEECHKIT_CHANNEL_OPTIONS)
        if key[1]
        else grpc.aio.insecure_channel(key[0], options=SPEECHKIT_CHANNEL_OPTIONS)
    )
    SPEECHKIT_CHANNELS[key] = (loop, channel)
    return channel


async def close_speechkit_channels() -> None:
    channels = [channel for _, channel in SPEECHKIT_CHANNELS.values()]
    SPEECHKIT_CHANNELS.clear()
    for channel in channels:
        await channel.close()


@cache
def get_ai_studio() -> AsyncAIStudio:
    install_yandex_stream_callback_compatibility()
    return AsyncAIStudio(
        folder_id=CONFIG.YANDEX_FOLDER_ID,
        auth=CONFIG.YANDEX_API_KEY,
        service_map={
            TTS_SERVICE_NAME: CONFIG.SPEECHKIT_TTS_ENDPOINT,
            STT_SERVICE_NAME: CONFIG.SPEECHKIT_STT_ENDPOINT,
        },
        verify=CONFIG.SPEECHKIT_TLS,
        retry_policy=NoRetryPolicy(),
        enable_server_data_logging=False,
    )


@dataclass
class StreamingSynthesisUsage:
    submitted_characters: int = 0
    received_bytes: int = 0
    completed: bool = False


@dataclass
class BufferedSynthesisUsage:
    attempts: list[StreamingSynthesisUsage] = field(default_factory=list)


class SpeechSynthesisError(Exception):
    pass


async def stream_speech(
    fragments: AsyncIterator[str],
    voice: str,
    role: str,
    sample_rate: int,
    timeout: float,
    usage: StreamingSynthesisUsage,
) -> AsyncIterator[bytes]:
    async def requests():
        yield tts_pb2.StreamSynthesisRequest(
            options=tts_pb2.SynthesisOptions(
                model="livetts",
                voice=voice,
                role=role,
                output_audio_spec=pcm_audio_format(sample_rate),
                loudness_normalization_type=LOUDNESS_NORMALIZATION,
            )
        )
        async for text in fragments:
            usage.submitted_characters += len(text)
            yield tts_pb2.StreamSynthesisRequest(synthesis_input=tts_pb2.SynthesisInput(text=text))

    call = None
    try:
        call = SynthesizerStub(speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT)).StreamSynthesis(
            requests(),
            metadata=speechkit_metadata(),
            timeout=timeout,
            wait_for_ready=True,
        )
        async for part in call:
            pcm = part.audio_chunk.data
            if pcm:
                usage.received_bytes += len(pcm)
                yield pcm
        if not usage.received_bytes:
            raise RuntimeError("SpeechKit returned no audio")
        usage.completed = True
    except Exception as exc:
        raise SpeechSynthesisError() from exc
    finally:
        if call is not None:
            call.cancel()


def speechkit_metadata() -> tuple[tuple[str, str], ...]:
    return (
        ("authorization", f"Api-Key {CONFIG.YANDEX_API_KEY}"),
        ("x-folder-id", CONFIG.YANDEX_FOLDER_ID),
        (YANDEX_DATA_LOGGING_HEADER, "false"),
    )


def pcm_audio_format(sample_rate: int) -> tts_pb2.AudioFormatOptions:
    return tts_pb2.AudioFormatOptions(
        raw_audio=tts_pb2.RawAudio(
            audio_encoding=tts_pb2.RawAudio.LINEAR16_PCM,
            sample_rate_hertz=sample_rate,
        )
    )


async def synthesize(
    text: str,
    voice: str,
    role: str,
    audio_format: tts_pb2.AudioFormatOptions,
    timeout: float,
    usage: BufferedSynthesisUsage,
) -> SynthesizedSpeech:
    request = tts_pb2.UtteranceSynthesisRequest(
        model="livetts",
        text=text,
        hints=[tts_pb2.Hints(voice=voice), tts_pb2.Hints(role=role)],
        output_audio_spec=audio_format,
        loudness_normalization_type=LOUDNESS_NORMALIZATION,
        unsafe_mode=True,
    )
    channel = speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    async with asyncio.timeout_at(deadline):
        stub = SynthesizerStub(channel)
        async for attempt in AsyncRetrying(
            retry=retry_if_exception(is_retryable_synthesis_error),
            stop=stop_after_attempt(TTS_MAX_ATTEMPTS),
            wait=wait_fixed(TTS_RETRY_DELAY_SECONDS),
            reraise=True,
        ):
            with attempt:
                call = stub.UtteranceSynthesis(
                    request,
                    metadata=speechkit_metadata(),
                    timeout=max(0, deadline - loop.time()),
                    wait_for_ready=True,
                )
                submitted = StreamingSynthesisUsage(submitted_characters=len(text))
                usage.attempts.append(submitted)
                try:
                    chunks = []
                    async for chunk in call:
                        chunks.append(chunk)
                        submitted.received_bytes += len(chunk.audio_chunk.data)
                finally:
                    call.cancel()
                pcm = b"".join(chunk.audio_chunk.data for chunk in chunks)
                if not pcm:
                    raise RuntimeError("SpeechKit returned no audio")
                words = tuple(
                    SpeechWord(word.word, word.start_ms, word.start_ms + word.length_ms)
                    for chunk in chunks
                    for word in chunk.word_timings
                )
                submitted.completed = True
                return SynthesizedSpeech(pcm, words)


async def synthesize_timed_line(
    text: str,
    voice: str,
    role: str,
    sample_rate: int,
    timeout: float,
    usage: BufferedSynthesisUsage,
) -> SynthesizedSpeech:
    return await synthesize(text, voice, role, pcm_audio_format(sample_rate), timeout, usage)


async def synthesize_injected_line(text: str, voice: str, role: str, sample_rate: int, timeout: float) -> bytes:
    return (await synthesize_timed_line(text, voice, role, sample_rate, timeout, BufferedSynthesisUsage())).data


async def synthesize_preview_clip(text: str, voice: str, role: str) -> bytes:
    return (await synthesize(text, voice, role, MP3_FORMAT, TTS_PREVIEW_TIMEOUT_SECONDS, BufferedSynthesisUsage())).data
