import asyncio
from functools import cache

import grpc
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_fixed
from yandex_ai_studio_sdk import AsyncAIStudio
from yandex_ai_studio_sdk.retry import NoRetryPolicy

from src.config import CONFIG
from src.infrastructure.yandex_sdk_compat import install_yandex_stream_callback_compatibility

TTS_SERVICE_NAME = "ai-tts-v3"
STT_SERVICE_NAME = "ai-stt-v3"
MP3_FORMAT = "mp3"
LOUDNESS_NORMALIZATION = "lufs"

TTS_INJECTED_TIMEOUT_SECONDS = 2.0
TTS_ANSWER_TIMEOUT_SECONDS = 8.0
TTS_PREVIEW_TIMEOUT_SECONDS = 8.0
TTS_MAX_ATTEMPTS = 2
TTS_RETRY_DELAY_SECONDS = 0.15


def _is_retryable(error: BaseException) -> bool:
    return isinstance(error, grpc.aio.AioRpcError) and error.code() == grpc.StatusCode.UNAVAILABLE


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
    )


async def synthesize(text: str, voice: str, role: str, audio_format, timeout: float) -> bytes:
    tts = get_ai_studio().speechkit.text_to_speech(
        voice=voice,
        role=role,
        audio_format=audio_format,
        loudness_normalization=LOUDNESS_NORMALIZATION,
    )
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    async with asyncio.timeout_at(deadline):
        async for attempt in AsyncRetrying(
            retry=retry_if_exception(_is_retryable),
            stop=stop_after_attempt(TTS_MAX_ATTEMPTS),
            wait=wait_fixed(TTS_RETRY_DELAY_SECONDS),
            reraise=True,
        ):
            with attempt:
                result = await tts.run(text, timeout=max(0, deadline - loop.time()))
                if not result.data:
                    raise RuntimeError("SpeechKit returned no audio")
                return result.data


async def synthesize_injected_line(text: str, voice: str, role: str, sample_rate: int, timeout: float) -> bytes:
    audio_format = get_ai_studio().speechkit.AudioFormat.PCM16(sample_rate)
    return await synthesize(text, voice, role, audio_format, timeout)


async def synthesize_preview_clip(text: str, voice: str, role: str) -> bytes:
    return await synthesize(text, voice, role, MP3_FORMAT, TTS_PREVIEW_TIMEOUT_SECONDS)
