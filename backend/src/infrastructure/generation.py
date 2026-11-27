from functools import cache

import httpx2
from openai import APIConnectionError, APIStatusError, AsyncOpenAI
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings
from pydantic_ai.profiles import InlineDefsJsonSchemaTransformer
from pydantic_ai.providers.openai import OpenAIProvider

from src.ai.models import MODEL_REGISTRY, TEXT_MODEL_ORDER
from src.config import CONFIG
from src.enums.assistant import ModelProviderEnum
from src.infrastructure.yandex import build_yandex_agent_model, get_yandex_vector_store_client, yandex_model_uri


def generation_fallback(model: str) -> str | None:
    primary, backup = TEXT_MODEL_ORDER
    if model != primary:
        return None
    match MODEL_REGISTRY[backup].provider:
        case ModelProviderEnum.YANDEX:
            return backup if CONFIG.YANDEX_API_KEY and CONFIG.YANDEX_FOLDER_ID else None
        case ModelProviderEnum.SELECTEL:
            return backup if CONFIG.SELECTEL_API_KEY else None
        case _:
            raise ValueError("Unsupported fallback text provider")


def is_retryable_generation_error(error: Exception) -> bool:
    if isinstance(error, APIStatusError) and any(
        value in ("insufficient_quota", "billing_hard_limit_reached") for value in (error.code, error.type)
    ):
        return False
    return isinstance(error, (APIConnectionError, httpx2.TransportError)) or (
        isinstance(error, APIStatusError) and error.status_code in (429, 500, 502, 503, 504)
    )


@cache
def get_selectel_client() -> AsyncOpenAI:
    if not CONFIG.SELECTEL_API_KEY:
        raise ValueError("SELECTEL_API_KEY is required for the selected text model")
    return AsyncOpenAI(
        api_key=CONFIG.SELECTEL_API_KEY,
        base_url=CONFIG.SELECTEL_BASE_URL,
        max_retries=0,
        timeout=httpx2.Timeout(connect=5.0, read=30.0, write=30.0, pool=5.0),
    )


def get_generation_client(model: str) -> AsyncOpenAI:
    match MODEL_REGISTRY[model].provider:
        case ModelProviderEnum.YANDEX:
            return get_yandex_vector_store_client()
        case ModelProviderEnum.SELECTEL:
            return get_selectel_client()
        case _:
            raise ValueError("Unsupported serving text provider")


def generation_model_name(model: str) -> str:
    match MODEL_REGISTRY[model].provider:
        case ModelProviderEnum.YANDEX:
            return yandex_model_uri(model)
        case ModelProviderEnum.SELECTEL:
            return model
        case _:
            raise ValueError("Unsupported serving text provider")


def build_agent_model(model: str) -> OpenAIChatModel:
    if MODEL_REGISTRY[model].provider is ModelProviderEnum.YANDEX:
        return build_yandex_agent_model(model)
    return OpenAIChatModel(
        generation_model_name(model),
        provider=OpenAIProvider(openai_client=get_generation_client(model)),
        settings=OpenAIChatModelSettings(openai_reasoning_effort="none"),
        profile={"json_schema_transformer": InlineDefsJsonSchemaTransformer},
    )
