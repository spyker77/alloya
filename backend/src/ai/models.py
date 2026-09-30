import math
from dataclasses import dataclass, field
from enum import StrEnum

from src.enums.assistant import ModelProviderEnum, OpenAIVoiceEnum, YandexVoiceEnum
from src.enums.common import CurrencyEnum

PER_M = 1_000_000


class Unit(StrEnum):
    INPUT_TEXT_TOKEN = "input_text_token"
    CACHED_INPUT_TEXT_TOKEN = "cached_input_text_token"
    OUTPUT_TEXT_TOKEN = "output_text_token"
    TOOL_TEXT_TOKEN = "tool_text_token"
    FILE_SEARCH_REQUEST = "file_search_request"
    INPUT_AUDIO_TOKEN = "input_audio_token"
    CACHED_INPUT_AUDIO_TOKEN = "cached_input_audio_token"
    OUTPUT_AUDIO_TOKEN = "output_audio_token"
    INPUT_AUDIO_SECOND = "input_audio_second"
    OUTPUT_AUDIO_SECOND = "output_audio_second"
    SYNTHESIS_REQUEST = "synthesis_request"


class ModelKind(StrEnum):
    CHAT = "chat"
    REALTIME = "realtime"
    TRANSCRIPTION = "transcription"
    SYNTHESIS = "synthesis"


@dataclass(frozen=True)
class ModelSpec:
    id: str
    display_name: str
    provider: ModelProviderEnum
    kind: ModelKind
    rpm: int
    currency: CurrencyEnum = CurrencyEnum.USD
    rates: dict[Unit, float] = field(default_factory=dict)
    voices: tuple[str, ...] = ()


MODEL_REGISTRY: dict[str, ModelSpec] = {
    "gpt-realtime-2.1": ModelSpec(
        id="gpt-realtime-2.1",
        display_name="GPT Realtime 2.1",
        provider=ModelProviderEnum.OPENAI,
        kind=ModelKind.REALTIME,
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
        kind=ModelKind.REALTIME,
        rpm=100,
        currency=CurrencyEnum.RUB,
        rates={
            Unit.INPUT_TEXT_TOKEN: 100 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 200 / PER_M,
            Unit.CACHED_INPUT_TEXT_TOKEN: 25 / PER_M,
            Unit.TOOL_TEXT_TOKEN: 25 / PER_M,
            Unit.FILE_SEARCH_REQUEST: 0.3,
            Unit.INPUT_AUDIO_SECOND: 0.0264,
            Unit.OUTPUT_AUDIO_SECOND: 0.0203,
        },
    ),
    "speech-realtime-max-tts-live": ModelSpec(
        id="speech-realtime-max-tts-live",
        display_name="Speech Realtime Max TTS Live",
        provider=ModelProviderEnum.YANDEX,
        kind=ModelKind.REALTIME,
        rpm=100,
        currency=CurrencyEnum.RUB,
        rates={
            Unit.INPUT_TEXT_TOKEN: 300 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 500 / PER_M,
            Unit.CACHED_INPUT_TEXT_TOKEN: 75 / PER_M,
            Unit.TOOL_TEXT_TOKEN: 75 / PER_M,
            Unit.FILE_SEARCH_REQUEST: 0.3,
            Unit.INPUT_AUDIO_SECOND: 0.0264,
            Unit.OUTPUT_AUDIO_SECOND: 0.05,
        },
        voices=tuple(YandexVoiceEnum),
    ),
    "speechkit-stt-streaming": ModelSpec(
        id="speechkit-stt-streaming",
        display_name="SpeechKit Streaming STT",
        provider=ModelProviderEnum.YANDEX,
        kind=ModelKind.TRANSCRIPTION,
        rpm=100,
        currency=CurrencyEnum.RUB,
        rates={Unit.INPUT_AUDIO_SECOND: 0.1626 / 15},
    ),
    "speechkit-tts-v3": ModelSpec(
        id="speechkit-tts-v3",
        display_name="SpeechKit TTS v3",
        provider=ModelProviderEnum.YANDEX,
        kind=ModelKind.SYNTHESIS,
        rpm=100,
        currency=CurrencyEnum.RUB,
        rates={Unit.SYNTHESIS_REQUEST: 0.1626},
    ),
    "speechkit-livetts-v3": ModelSpec(
        id="speechkit-livetts-v3",
        display_name="SpeechKit LiveTTS v3",
        provider=ModelProviderEnum.YANDEX,
        kind=ModelKind.SYNTHESIS,
        rpm=100,
        currency=CurrencyEnum.RUB,
        rates={Unit.SYNTHESIS_REQUEST: 0.25},
    ),
    "gpt-6-sol": ModelSpec(
        id="gpt-6-sol",
        display_name="GPT-6 Sol",
        provider=ModelProviderEnum.OPENAI,
        kind=ModelKind.CHAT,
        rpm=500,
        rates={
            Unit.INPUT_TEXT_TOKEN: 2.0 / PER_M,
            Unit.CACHED_INPUT_TEXT_TOKEN: 0.20 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 10.0 / PER_M,
        },
    ),
    "yandexgpt-5.1": ModelSpec(
        id="yandexgpt-5.1",
        display_name="YandexGPT Pro 5.1",
        provider=ModelProviderEnum.YANDEX,
        kind=ModelKind.CHAT,
        rpm=200,
        currency=CurrencyEnum.RUB,
        rates={
            Unit.INPUT_TEXT_TOKEN: 800 / PER_M,
            Unit.CACHED_INPUT_TEXT_TOKEN: 800 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 800 / PER_M,
            Unit.TOOL_TEXT_TOKEN: 200 / PER_M,
            Unit.FILE_SEARCH_REQUEST: 0.3,
        },
    ),
    "aliceai-llm": ModelSpec(
        id="aliceai-llm",
        display_name="Alice AI LLM",
        provider=ModelProviderEnum.YANDEX,
        kind=ModelKind.CHAT,
        rpm=200,
        currency=CurrencyEnum.RUB,
        rates={
            Unit.INPUT_TEXT_TOKEN: 500 / PER_M,
            Unit.CACHED_INPUT_TEXT_TOKEN: 500 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 1200 / PER_M,
            Unit.TOOL_TEXT_TOKEN: 130 / PER_M,
            Unit.FILE_SEARCH_REQUEST: 0.3,
        },
    ),
    "aliceai-llm-flash": ModelSpec(
        id="aliceai-llm-flash",
        display_name="Alice AI LLM Flash",
        provider=ModelProviderEnum.YANDEX,
        kind=ModelKind.CHAT,
        rpm=200,
        currency=CurrencyEnum.RUB,
        rates={
            Unit.INPUT_TEXT_TOKEN: 100 / PER_M,
            Unit.CACHED_INPUT_TEXT_TOKEN: 25 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 200 / PER_M,
            Unit.TOOL_TEXT_TOKEN: 25 / PER_M,
            Unit.FILE_SEARCH_REQUEST: 0.3,
        },
    ),
    "deepseek-v4.1-flash": ModelSpec(
        id="deepseek-v4.1-flash",
        display_name="DeepSeek V4.1 Flash",
        provider=ModelProviderEnum.YANDEX,
        kind=ModelKind.CHAT,
        rpm=200,
        currency=CurrencyEnum.RUB,
        rates={
            Unit.INPUT_TEXT_TOKEN: 300 / PER_M,
            Unit.CACHED_INPUT_TEXT_TOKEN: 75 / PER_M,
            Unit.OUTPUT_TEXT_TOKEN: 500 / PER_M,
            Unit.TOOL_TEXT_TOKEN: 75 / PER_M,
            Unit.FILE_SEARCH_REQUEST: 0.3,
        },
    ),
}

DEFAULT_CHAT_MODEL = "gpt-6-sol"
DEFAULT_AGENT_MODEL = "aliceai-llm-flash"
POST_CALL_MODEL = "deepseek-v4.1-flash"
DEFAULT_TRANSCRIPTION_MODEL = "gpt-transcribe"
STREAMING_STT_MODEL = "speechkit-stt-streaming"
SYNTHESIS_MODEL = "speechkit-livetts-v3"
SYNTHESIS_CHARS_PER_REQUEST = 250
STT_BILLING_BLOCK_SECONDS = 15

REALTIME_TO_CHAT_MODEL: dict[str, str] = {
    "gpt-realtime-2.1": "gpt-6-sol",
    "speech-realtime-max-tts-live": "deepseek-v4.1-flash",
}


def synthesis_requests(text: str) -> int:
    return max(1, math.ceil(len(text) / SYNTHESIS_CHARS_PER_REQUEST))


def stt_billed_seconds(seconds: float) -> int:
    return max(1, math.ceil(seconds / STT_BILLING_BLOCK_SECONDS)) * STT_BILLING_BLOCK_SECONDS


def price_usage(model_id: str, units: dict[Unit, float]) -> float:
    spec = MODEL_REGISTRY.get(model_id)
    if spec is None:
        raise KeyError(f"Unknown model '{model_id}'. Available: {list(MODEL_REGISTRY)}")
    return sum((qty * spec.rates.get(unit, 0.0) for unit, qty in units.items()), 0.0)


def serialize_units(units: dict[Unit, float]) -> dict[str, float]:
    return {unit.value: qty for unit, qty in units.items() if qty}


def voices_for(model: str) -> tuple[str, ...]:
    spec = MODEL_REGISTRY.get(model)
    return spec.voices if spec else ()
