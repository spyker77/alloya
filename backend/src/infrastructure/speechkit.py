from functools import cache

import grpc
from yandex_ai_studio_sdk import AsyncAIStudio
from yandex_ai_studio_sdk.retry import RetryPolicy

from src.config import CONFIG
from src.infrastructure.yandex_sdk_compat import install_yandex_stream_callback_compatibility

TTS_SERVICE_NAME = "ai-tts-v3"
STT_SERVICE_NAME = "ai-stt-v3"
MP3_FORMAT = "mp3"
LOUDNESS_NORMALIZATION = "lufs"

TTS_INJECTED_TIMEOUT_SECONDS = 2.0
TTS_ANSWER_TIMEOUT_SECONDS = 8.0
TTS_PREVIEW_TIMEOUT_SECONDS = 8.0
SPEECHKIT_RETRY_POLICY = RetryPolicy(
    max_attempts=2,
    initial_backoff=0.15,
    max_backoff=0.3,
    jitter=0.0,
    retriable_codes=(grpc.StatusCode.UNAVAILABLE,),
)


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
        retry_policy=SPEECHKIT_RETRY_POLICY,
    )


async def synthesize(text: str, voice: str, role: str, audio_format, timeout: float) -> bytes:
    tts = get_ai_studio().speechkit.text_to_speech(
        voice=voice,
        role=role,
        audio_format=audio_format,
        loudness_normalization=LOUDNESS_NORMALIZATION,
    )
    result = await tts.run(text, timeout=timeout)
    if not result.data:
        raise RuntimeError("SpeechKit returned no audio")
    return result.data


async def synthesize_injected_line(text: str, voice: str, role: str, sample_rate: int, timeout: float) -> bytes:
    audio_format = get_ai_studio().speechkit.AudioFormat.PCM16(sample_rate)
    return await synthesize(text, voice, role, audio_format, timeout)


async def synthesize_preview_clip(text: str, voice: str, role: str) -> bytes:
    return await synthesize(text, voice, role, MP3_FORMAT, TTS_PREVIEW_TIMEOUT_SECONDS)
