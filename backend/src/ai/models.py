from dataclasses import dataclass, field
from enum import StrEnum

from src.enums.assistant import ModelProviderEnum, OpenAIVoiceEnum, YandexVoiceEnum

PER_M = 1_000_000


class Unit(StrEnum):
    INPUT_TEXT_TOKEN = "input_text_token"
    CACHED_INPUT_TEXT_TOKEN = "cached_input_text_token"
    OUTPUT_TEXT_TOKEN = "output_text_token"
    INPUT_AUDIO_TOKEN = "input_audio_token"
    CACHED_INPUT_AUDIO_TOKEN = "cached_input_audio_token"
    OUTPUT_AUDIO_TOKEN = "output_audio_token"
    INPUT_AUDIO_SECOND = "input_audio_second"
    OUTPUT_AUDIO_SECOND = "output_audio_second"


@dataclass(frozen=True)
class ModelSpec:
    id: str
    display_name: str
    provider: ModelProviderEnum
    rpm: int
    rates: dict[Unit, float] = field(default_factory=dict)
    voices: tuple[str, ...] = ()
    deprecated: bool = (
        False  # frontend shows warning badge (new assistants reject it, existing keep working until migration)
    )

    @property
    def input_per_m(self) -> float:
        return self.rates.get(Unit.INPUT_TEXT_TOKEN, 0.0) * PER_M

    @property
    def output_per_m(self) -> float:
        return self.rates.get(Unit.OUTPUT_TEXT_TOKEN, 0.0) * PER_M


MODEL_REGISTRY: dict[str, ModelSpec] = {
    "gpt-realtime-2": ModelSpec(
        id="gpt-realtime-2",
        display_name="GPT Realtime 2",
        provider=ModelProviderEnum.OPENAI,
        rpm=200,
        rates={
            Unit.INPUT_TEXT_TOKEN: 4.0 / PER_M,
            Unit.CACHED_INPUT_TEXT_TOKEN: 0.40 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 24.0 / PER_M,
            Unit.INPUT_AUDIO_TOKEN: 32.0 / PER_M,
            Unit.CACHED_INPUT_AUDIO_TOKEN: 0.40 / PER_M,
            Unit.OUTPUT_AUDIO_TOKEN: 64.0 / PER_M,
        },
        voices=tuple(OpenAIVoiceEnum),
    ),
    "speech-realtime-260528": ModelSpec(
        id="speech-realtime-260528",
        display_name="Yandex Realtime",
        provider=ModelProviderEnum.YANDEX,
        rpm=100,
        rates={
            Unit.INPUT_TEXT_TOKEN: 0.819672 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 1.639344 / PER_M,
            Unit.CACHED_INPUT_TEXT_TOKEN: 0.204918 / PER_M,
            Unit.INPUT_AUDIO_SECOND: 0.0002163934,
            Unit.OUTPUT_AUDIO_SECOND: 0.0001663934,
        },
        voices=tuple(YandexVoiceEnum),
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
        rates={
            Unit.INPUT_TEXT_TOKEN: 6.557 / PER_M,
            Unit.CACHED_INPUT_TEXT_TOKEN: 6.557 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 6.557 / PER_M,
        },
    ),
    "aliceai-llm-flash": ModelSpec(
        id="aliceai-llm-flash",
        display_name="Alice AI LLM Flash",
        provider=ModelProviderEnum.YANDEX,
        rpm=200,
        rates={
            Unit.INPUT_TEXT_TOKEN: 0.819672 / PER_M,
            Unit.CACHED_INPUT_TEXT_TOKEN: 0.204918 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 1.639344 / PER_M,
        },
    ),
}

DEFAULT_CHAT_MODEL = "gpt-5.4"
DEFAULT_AGENT_MODEL = "aliceai-llm-flash"
DEFAULT_REALTIME_MODEL = "speech-realtime-260528"
DEFAULT_TRANSCRIPTION_MODEL = "gpt-4o-mini-transcribe"

REALTIME_TO_CHAT_MODEL: dict[str, str] = {
    "gpt-realtime-2": "gpt-5.4",
    "speech-realtime-260528": "yandexgpt-5.1",
}


def get_chat_model(realtime_model: str) -> str:
    return REALTIME_TO_CHAT_MODEL.get(realtime_model, realtime_model)


def price_usage(model_id: str, units: dict[Unit, float]) -> float:
    spec = MODEL_REGISTRY.get(model_id)
    if spec is None:
        raise KeyError(f"Unknown model '{model_id}'. Available: {list(MODEL_REGISTRY)}")
    return sum((qty * spec.rates.get(unit, 0.0) for unit, qty in units.items()), 0.0)


def serialize_units(units: dict[Unit, float]) -> dict[str, float]:
    return {unit.value: qty for unit, qty in units.items() if qty}
