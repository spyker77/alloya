import logging
from dataclasses import dataclass, field
from enum import StrEnum

from src.enums.assistant import GeminiVoiceEnum, ModelProviderEnum, OpenAIVoiceEnum, YandexVoiceEnum

logger = logging.getLogger(__name__)

PER_M = 1_000_000


class Unit(StrEnum):
    # Billable usage units. One rate book (ModelSpec.rates) prices every operation —
    # chat, embeddings and realtime — as a sum of line items, regardless of provider.
    INPUT_TEXT_TOKEN = "input_text_token"
    CACHED_INPUT_TEXT_TOKEN = "cached_input_text_token"
    OUTPUT_TEXT_TOKEN = "output_text_token"
    INPUT_AUDIO_TOKEN = "input_audio_token"
    CACHED_INPUT_AUDIO_TOKEN = "cached_input_audio_token"
    OUTPUT_AUDIO_TOKEN = "output_audio_token"
    INPUT_AUDIO_SECOND = "input_audio_second"  # Yandex realtime bills audio per second, not per token
    OUTPUT_AUDIO_SECOND = "output_audio_second"


@dataclass(frozen=True)
class ModelSpec:
    id: str
    display_name: str
    provider: ModelProviderEnum
    rpm: int
    # USD per single unit. Token rates written as `per_m / PER_M`. A model only lists
    # the units it actually bills; pricing sums whatever units a usage record reports.
    rates: dict[Unit, float] = field(default_factory=dict)
    voices: tuple[str, ...] = ()
    # True → frontend shows warning badge; new assistants reject it; existing keep working until migration.
    deprecated: bool = False

    @property
    def input_per_m(self) -> float:
        return self.rates.get(Unit.INPUT_TEXT_TOKEN, 0.0) * PER_M

    @property
    def output_per_m(self) -> float:
        return self.rates.get(Unit.OUTPUT_TEXT_TOKEN, 0.0) * PER_M


MODEL_REGISTRY: dict[str, ModelSpec] = {
    "gpt-realtime-1.5": ModelSpec(
        id="gpt-realtime-1.5",
        display_name="GPT Realtime 1.5",
        provider=ModelProviderEnum.OPENAI,
        rpm=200,
        rates={
            Unit.INPUT_TEXT_TOKEN: 4.0 / PER_M,
            Unit.CACHED_INPUT_TEXT_TOKEN: 0.40 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 16.0 / PER_M,
            Unit.INPUT_AUDIO_TOKEN: 32.0 / PER_M,
            Unit.CACHED_INPUT_AUDIO_TOKEN: 0.40 / PER_M,
            Unit.OUTPUT_AUDIO_TOKEN: 64.0 / PER_M,
        },
        voices=tuple(OpenAIVoiceEnum),
    ),
    "gemini-3.1-flash-live-preview": ModelSpec(
        id="gemini-3.1-flash-live-preview",
        display_name="Gemini 3.1 Flash Live",
        provider=ModelProviderEnum.GOOGLE,
        rpm=100,
        rates={
            Unit.INPUT_TEXT_TOKEN: 0.75 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 4.50 / PER_M,
            Unit.INPUT_AUDIO_TOKEN: 3.00 / PER_M,
            Unit.OUTPUT_AUDIO_TOKEN: 12.00 / PER_M,
        },
        voices=tuple(GeminiVoiceEnum),
    ),
    "speech-realtime-250923": ModelSpec(
        id="speech-realtime-250923",
        display_name="Yandex Realtime",
        provider=ModelProviderEnum.YANDEX,
        rpm=100,
        # Additive bill: generated text tokens + audio per second (in/out). Token rates
        # from the Model Gallery sync; audio per-second from the voice-agent pricing page.
        rates={
            Unit.INPUT_TEXT_TOKEN: 6.557376 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 6.557376 / PER_M,
            Unit.CACHED_INPUT_TEXT_TOKEN: 1.639344 / PER_M,
            Unit.INPUT_AUDIO_SECOND: 0.0002163934,
            Unit.OUTPUT_AUDIO_SECOND: 0.0001663934,
        },
        voices=tuple(YandexVoiceEnum),
    ),
    "gpt-4o": ModelSpec(
        id="gpt-4o",
        display_name="GPT-4o",
        provider=ModelProviderEnum.OPENAI,
        rpm=500,
        rates={Unit.INPUT_TEXT_TOKEN: 2.50 / PER_M, Unit.OUTPUT_TEXT_TOKEN: 10.0 / PER_M},
    ),
    "gpt-5.4": ModelSpec(
        id="gpt-5.4",
        display_name="GPT-5.4",
        provider=ModelProviderEnum.OPENAI,
        rpm=500,
        rates={Unit.INPUT_TEXT_TOKEN: 2.50 / PER_M, Unit.OUTPUT_TEXT_TOKEN: 15.0 / PER_M},
    ),
    "yandexgpt-5.1": ModelSpec(
        id="yandexgpt-5.1",
        display_name="YandexGPT Pro 5.1",
        provider=ModelProviderEnum.YANDEX,
        rpm=200,
        rates={Unit.INPUT_TEXT_TOKEN: 6.557 / PER_M, Unit.OUTPUT_TEXT_TOKEN: 6.557 / PER_M},
    ),
    "gemini-3.5-flash": ModelSpec(
        id="gemini-3.5-flash",
        display_name="Gemini 3.5 Flash",
        provider=ModelProviderEnum.GOOGLE,
        rpm=500,
        rates={Unit.INPUT_TEXT_TOKEN: 1.50 / PER_M, Unit.OUTPUT_TEXT_TOKEN: 9.0 / PER_M},
    ),
}

DEFAULT_CHAT_MODEL = "gpt-5.4"
DEFAULT_AGENT_MODEL = "yandexgpt-5.1"
DEFAULT_REALTIME_MODEL = "speech-realtime-250923"
DEFAULT_TRANSCRIPTION_MODEL = "gpt-4o-mini-transcribe"

REALTIME_TO_CHAT_MODEL: dict[str, str] = {
    "gpt-realtime-1.5": "gpt-4o",
    "gemini-3.1-flash-live-preview": "gemini-3.1-flash-lite-preview",
    "speech-realtime-250923": "yandexgpt-5.1",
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


def price_usage(model_id: str, units: dict[Unit, float]) -> float:
    # The single pricing primitive (USD): cost = Σ(quantity × unit rate). Units a model
    # doesn't price contribute nothing, so callers may pass every fact they collected.
    spec = MODEL_REGISTRY.get(model_id)
    if spec is None:
        raise KeyError(f"Unknown model '{model_id}'. Available: {list(MODEL_REGISTRY)}")
    return sum((qty * spec.rates.get(unit, 0.0) for unit, qty in units.items()), 0.0)


def serialize_units(units: dict[Unit, float]) -> dict[str, float]:
    return {unit.value: qty for unit, qty in units.items() if qty}
