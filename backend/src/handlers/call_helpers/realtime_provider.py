from typing import Any, Protocol

from src.ai.models import DEFAULT_REALTIME_MODEL, MODEL_REGISTRY, ModelProviderEnum
from src.config import CONFIG
from src.handlers.call_helpers.session import build_openai_session_update, build_yandex_session_update


class RealtimeProvider(Protocol):
    audio_rate: int  # PCM sample rate of the provider's realtime audio
    cached_tokens_inclusive: bool  # are cached input tokens already inside the reported input-token total?
    meters_audio_seconds: bool  # billed per second of audio (vs per LLM token)
    speaks_pcm: bool  # needs PCM transcode from the telephony mulaw leg (vs accepting g711 opaquely)

    def connection_params(self, llm_model: str) -> tuple[str, dict]: ...
    def build_session_update(
        self,
        config: Any,
        system_message: str,
        tools: list[dict],
        turn_detection: dict | None,
        audio_format: dict,
    ) -> dict: ...


class YandexRealtimeProvider:
    audio_rate = 24000
    cached_tokens_inclusive = False  # Yandex reports cached tokens OUTSIDE the input-token total
    meters_audio_seconds = True
    speaks_pcm = True

    def connection_params(self, llm_model: str) -> tuple[str, dict]:
        # Native endpoint, not the /realtime/openai compat shim (the shim verbalizes function calls).
        model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{llm_model}/latest"
        url = f"{CONFIG.YANDEX_REALTIME_BASE_URL.rstrip('/')}/v1/realtime?model={model_uri}"
        return url, {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"}

    def build_session_update(self, config, system_message, tools, turn_detection, audio_format) -> dict:
        return build_yandex_session_update(  # Yandex hardcodes 24k PCM, so audio_format is unused here
            voice=config.voice,
            amplua=config.amplua,
            system_message=system_message,
            tools=tools,
            turn_detection=turn_detection,
        )


class OpenAIRealtimeProvider:
    audio_rate = 24000
    cached_tokens_inclusive = True
    meters_audio_seconds = False
    speaks_pcm = False  # OpenAI realtime accepts the caller's g711 opaquely — no transcode

    def connection_params(self, llm_model: str) -> tuple[str, dict]:
        url = f"wss://api.openai.com/v1/realtime?model={llm_model}"
        return url, {"Authorization": f"Bearer {CONFIG.OPENAI_API_KEY}"}

    def build_session_update(self, config, system_message, tools, turn_detection, audio_format) -> dict:
        return build_openai_session_update(
            model=DEFAULT_REALTIME_MODEL,
            voice=config.voice,
            system_message=system_message,
            tools=tools,
            turn_detection=turn_detection,
            audio_format=audio_format,
        )


def get_realtime_provider(llm_model: str) -> RealtimeProvider:
    spec = MODEL_REGISTRY.get(llm_model)
    provider = spec.provider if spec else ModelProviderEnum.OPENAI
    return YandexRealtimeProvider() if provider == ModelProviderEnum.YANDEX else OpenAIRealtimeProvider()
