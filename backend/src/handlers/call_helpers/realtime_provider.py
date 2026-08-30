import logging
from typing import Any, Protocol

from src.ai.models import MODEL_REGISTRY, ModelProviderEnum
from src.config import CONFIG
from src.enums.assistant import OpenAIVoiceEnum, VadEngineEnum, YandexVoiceEnum
from src.handlers.call_helpers.constants import build_semantic_vad_config, build_vad_config
from src.handlers.call_helpers.session import build_openai_session_update, build_yandex_session_update

logger = logging.getLogger(__name__)

YANDEX_TO_OPENAI_VOICE = {
    YandexVoiceEnum.MARINA: OpenAIVoiceEnum.SHIMMER,
    YandexVoiceEnum.DASHA: OpenAIVoiceEnum.CORAL,
    YandexVoiceEnum.ALENA: OpenAIVoiceEnum.SAGE,
    YandexVoiceEnum.JANE: OpenAIVoiceEnum.ALLOY,
    YandexVoiceEnum.JULIA: OpenAIVoiceEnum.BALLAD,
    YandexVoiceEnum.LERA: OpenAIVoiceEnum.SHIMMER,
    YandexVoiceEnum.MASHA: OpenAIVoiceEnum.CORAL,
    YandexVoiceEnum.OMAZH: OpenAIVoiceEnum.SAGE,
    YandexVoiceEnum.ERMIL: OpenAIVoiceEnum.ECHO,
    YandexVoiceEnum.ZAHAR: OpenAIVoiceEnum.ASH,
    YandexVoiceEnum.ALEXANDER: OpenAIVoiceEnum.CEDAR,
    YandexVoiceEnum.KIRILL: OpenAIVoiceEnum.VERSE,
    YandexVoiceEnum.ANTON: OpenAIVoiceEnum.MARIN,
}


def resolve_turn_detection(engine: VadEngineEnum, supported: frozenset[VadEngineEnum], provider: str) -> dict | None:
    if engine not in supported:
        logger.warning(f"{provider} cannot honour VAD engine {engine.value} — falling back to server_vad")
        engine = VadEngineEnum.SERVER_VAD
    if engine is VadEngineEnum.MANUAL:
        return None
    return build_semantic_vad_config() if engine is VadEngineEnum.SEMANTIC else build_vad_config()


class RealtimeProvider(Protocol):
    audio_rate: int
    cached_tokens_inclusive: bool
    meters_audio_seconds: bool
    speaks_pcm: bool
    vad_engines: frozenset[VadEngineEnum]

    def connection_params(self, llm_model: str) -> tuple[str, dict]: ...
    def turn_detection(self, engine: VadEngineEnum) -> dict | None: ...
    def voice(self, configured: str) -> str: ...
    def build_session_update(
        self,
        config: Any,
        system_message: str,
        tools: list[dict],
        turn_detection: dict | None,
        arm_turn_detection: bool,
        audio_format: dict,
    ) -> dict: ...


class YandexRealtimeProvider:
    vad_engines = frozenset({VadEngineEnum.SERVER_VAD, VadEngineEnum.MANUAL})
    audio_rate = 24000
    cached_tokens_inclusive = False  # Yandex reports cached tokens OUTSIDE the input-token total
    meters_audio_seconds = True
    speaks_pcm = True

    def connection_params(self, llm_model: str) -> tuple[str, dict]:
        # Native endpoint, not the /realtime/openai compat shim (the shim verbalizes function calls).
        model_uri = f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{llm_model}/latest"
        url = f"{CONFIG.YANDEX_REALTIME_BASE_URL.rstrip('/')}/v1/realtime?model={model_uri}"
        return url, {"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"}

    def turn_detection(self, engine: VadEngineEnum) -> dict | None:
        return resolve_turn_detection(engine, self.vad_engines, "yandex")

    def voice(self, configured: str) -> str:
        return configured

    def build_session_update(
        self,
        config,
        system_message,
        tools,
        turn_detection,
        arm_turn_detection,
        audio_format,
    ) -> dict:
        return build_yandex_session_update(  # Yandex hardcodes 24k PCM, so audio_format is unused here
            voice=config.voice,
            amplua=config.amplua,
            system_message=system_message,
            tools=tools,
            turn_detection=turn_detection,
            arm_turn_detection=arm_turn_detection,
        )


class OpenAIRealtimeProvider:
    vad_engines = frozenset({VadEngineEnum.SERVER_VAD, VadEngineEnum.SEMANTIC, VadEngineEnum.MANUAL})
    audio_rate = 24000
    cached_tokens_inclusive = True
    meters_audio_seconds = False
    speaks_pcm = False  # OpenAI realtime accepts the caller's g711 opaquely — no transcode

    def connection_params(self, llm_model: str) -> tuple[str, dict]:
        url = f"wss://api.openai.com/v1/realtime?model={llm_model}"
        return url, {"Authorization": f"Bearer {CONFIG.OPENAI_API_KEY}"}

    def turn_detection(self, engine: VadEngineEnum) -> dict | None:
        return resolve_turn_detection(engine, self.vad_engines, "openai")

    def voice(self, configured: str) -> str:
        if configured in set(OpenAIVoiceEnum):
            return configured
        return YANDEX_TO_OPENAI_VOICE.get(YandexVoiceEnum(configured), OpenAIVoiceEnum.SHIMMER).value

    def build_session_update(
        self,
        config,
        system_message,
        tools,
        turn_detection,
        arm_turn_detection,
        audio_format,
    ) -> dict:
        return build_openai_session_update(
            model=CONFIG.REALTIME_MODEL,
            voice=self.voice(config.voice),
            system_message=system_message,
            tools=tools,
            turn_detection=turn_detection,
            arm_turn_detection=arm_turn_detection,
            audio_format=audio_format,
        )


def get_realtime_provider(llm_model: str) -> RealtimeProvider:
    spec = MODEL_REGISTRY.get(llm_model)
    if spec is None:
        raise KeyError(f"Unknown realtime model '{llm_model}'. Known: {sorted(MODEL_REGISTRY)}")
    if spec.provider is ModelProviderEnum.YANDEX:
        return YandexRealtimeProvider()
    return OpenAIRealtimeProvider()
