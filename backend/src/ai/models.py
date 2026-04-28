import logging
from dataclasses import dataclass

from src.enums.assistant import GeminiVoiceEnum, ModelProviderEnum, OpenAIVoiceEnum, YandexVoiceEnum

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RealtimePricing:
    INPUT_TEXT_PER_M: float
    CACHED_INPUT_TEXT_PER_M: float
    OUTPUT_TEXT_PER_M: float
    INPUT_AUDIO_PER_M: float
    CACHED_INPUT_AUDIO_PER_M: float
    OUTPUT_AUDIO_PER_M: float


@dataclass(frozen=True)
class ModelSpec:
    id: str
    display_name: str
    provider: ModelProviderEnum
    rpm: int
    input_per_m: float  # 0.0 for realtime-only
    output_per_m: float  # 0.0 for realtime-only
    pricing: RealtimePricing | None = None
    voices: tuple[str, ...] = ()
    # True → frontend shows warning badge; new assistants reject it; existing keep working until migration.
    deprecated: bool = False


MODEL_REGISTRY: dict[str, ModelSpec] = {
    "gpt-realtime-1.5": ModelSpec(
        id="gpt-realtime-1.5",
        display_name="GPT Realtime 1.5",
        provider=ModelProviderEnum.OPENAI,
        rpm=200,
        input_per_m=0.0,
        output_per_m=0.0,
        pricing=RealtimePricing(
            INPUT_TEXT_PER_M=4.0,
            CACHED_INPUT_TEXT_PER_M=0.40,
            OUTPUT_TEXT_PER_M=16.0,
            INPUT_AUDIO_PER_M=32.0,
            CACHED_INPUT_AUDIO_PER_M=0.40,
            OUTPUT_AUDIO_PER_M=64.0,
        ),
        voices=tuple(OpenAIVoiceEnum),
    ),
    "gemini-3.1-flash-live-preview": ModelSpec(
        id="gemini-3.1-flash-live-preview",
        display_name="Gemini 3.1 Flash Live",
        provider=ModelProviderEnum.GOOGLE,
        rpm=100,
        input_per_m=0.0,
        output_per_m=0.0,
        pricing=RealtimePricing(
            INPUT_TEXT_PER_M=0.75,
            CACHED_INPUT_TEXT_PER_M=0.0,  # no cached text pricing
            OUTPUT_TEXT_PER_M=4.50,
            INPUT_AUDIO_PER_M=3.00,
            CACHED_INPUT_AUDIO_PER_M=0.0,  # no cached audio pricing
            OUTPUT_AUDIO_PER_M=12.00,
        ),
        voices=tuple(GeminiVoiceEnum),
    ),
    "speech-realtime-250923": ModelSpec(
        id="speech-realtime-250923",
        display_name="Yandex Realtime",
        provider=ModelProviderEnum.YANDEX,
        rpm=100,
        input_per_m=0.0,
        output_per_m=0.0,
        pricing=RealtimePricing(
            INPUT_TEXT_PER_M=6.557,
            CACHED_INPUT_TEXT_PER_M=1.639,
            OUTPUT_TEXT_PER_M=6.557,
            INPUT_AUDIO_PER_M=6.557,
            CACHED_INPUT_AUDIO_PER_M=1.639,
            OUTPUT_AUDIO_PER_M=6.557,
        ),
        voices=tuple(YandexVoiceEnum),
    ),
    "gpt-4o": ModelSpec(
        id="gpt-4o",
        display_name="GPT-4o",
        provider=ModelProviderEnum.OPENAI,
        rpm=500,
        input_per_m=2.50,
        output_per_m=10.0,
    ),
    "gpt-5.4": ModelSpec(
        id="gpt-5.4",
        display_name="GPT-5.4",
        provider=ModelProviderEnum.OPENAI,
        rpm=500,
        input_per_m=2.50,
        output_per_m=15.0,
    ),
    "aliceai-llm": ModelSpec(
        id="aliceai-llm",
        display_name="Alice AI LLM",
        provider=ModelProviderEnum.YANDEX,
        rpm=200,
        input_per_m=4.10,
        output_per_m=9.84,
    ),
    "yandexgpt-5.1": ModelSpec(
        id="yandexgpt-5.1",
        display_name="YandexGPT Pro 5.1",
        provider=ModelProviderEnum.YANDEX,
        rpm=200,
        input_per_m=6.56,
        output_per_m=6.56,
    ),
    "yandexgpt-5-lite": ModelSpec(
        id="yandexgpt-5-lite",
        display_name="YandexGPT Lite 5",
        provider=ModelProviderEnum.YANDEX,
        rpm=500,
        input_per_m=1.64,
        output_per_m=1.64,
    ),
    "text-embedding-3-small": ModelSpec(
        id="text-embedding-3-small",
        display_name="Embedding 3 Small",
        provider=ModelProviderEnum.OPENAI,
        rpm=3000,
        input_per_m=0.02,
        output_per_m=0.0,
    ),
    "text-search-doc": ModelSpec(
        id="text-search-doc",
        display_name="Yandex Text Search Doc",
        provider=ModelProviderEnum.YANDEX,
        rpm=3000,
        input_per_m=0.083,
        output_per_m=0.0,
    ),
    "text-search-query": ModelSpec(
        id="text-search-query",
        display_name="Yandex Text Search Query",
        provider=ModelProviderEnum.YANDEX,
        rpm=3000,
        input_per_m=0.083,
        output_per_m=0.0,
    ),
}

DEFAULT_CHAT_MODEL = "gpt-5.4"
DEFAULT_REALTIME_MODEL = "gpt-realtime-1.5"
DEFAULT_TRANSCRIPTION_MODEL = "gpt-4o-mini-transcribe"
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"

# Playground uses the OpenAI client; non-OpenAI realtime models fall back to gpt-4o here.
REALTIME_TO_CHAT_MODEL: dict[str, str] = {
    "gpt-realtime-1.5": "gpt-4o",
    "gemini-3.1-flash-live-preview": "gemini-3.1-flash-lite-preview",
    "speech-realtime-250923": "aliceai-llm",
}


def get_chat_model(realtime_model: str) -> str:
    return REALTIME_TO_CHAT_MODEL.get(realtime_model, realtime_model)


def resolve_voice(model_id: str, voice: str) -> str:
    spec = MODEL_REGISTRY.get(model_id)
    if not spec or not spec.voices:
        return voice
    if voice in spec.voices:
        return voice

    default = spec.voices[0]
    logger.warning(f"Voice '{voice}' not available for model '{model_id}', using '{default}'")
    return default


def compute_chat_cost(model_id: str, input_tokens: int, output_tokens: int) -> float:
    spec = MODEL_REGISTRY.get(model_id)
    if spec is None:
        raise KeyError(f"Unknown model '{model_id}'. Available: {list(MODEL_REGISTRY)}")
    return (input_tokens * spec.input_per_m + output_tokens * spec.output_per_m) / 1_000_000


def get_realtime_pricing(model_id: str) -> RealtimePricing:
    spec = MODEL_REGISTRY.get(model_id)
    if spec is None:
        raise KeyError(f"Unknown model '{model_id}'. Available: {list(MODEL_REGISTRY)}")
    if spec.pricing is None:
        raise KeyError(f"Model '{model_id}' has no realtime pricing")
    return spec.pricing
