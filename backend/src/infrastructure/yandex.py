import os
from functools import cache

import httpx2
from openai import AsyncOpenAI
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings
from pydantic_ai.profiles import InlineDefsJsonSchemaTransformer
from pydantic_ai.providers.openai import OpenAIProvider

from src.ai.models import DEFAULT_AGENT_MODEL
from src.config import CONFIG
from src.infrastructure.timeweb import get_timeweb_provider

YANDEX_TIMEOUT = httpx2.Timeout(connect=5.0, read=30.0, write=30.0, pool=5.0)
YANDEX_MAX_RETRIES = 0

TIMEWEB_PROVIDER = "timeweb"


@cache
def get_yandex_provider() -> OpenAIProvider:
    return OpenAIProvider(
        openai_client=AsyncOpenAI(
            api_key=CONFIG.YANDEX_API_KEY,
            base_url=CONFIG.YANDEX_BASE_URL,
            timeout=YANDEX_TIMEOUT,
            max_retries=YANDEX_MAX_RETRIES,
        )
    )


@cache
def get_yandex_vector_store_client() -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=CONFIG.YANDEX_API_KEY,
        base_url=CONFIG.YANDEX_BASE_URL,
        project=CONFIG.YANDEX_FOLDER_ID,
        timeout=YANDEX_TIMEOUT,
        max_retries=YANDEX_MAX_RETRIES,
    )


def build_default_agent_model() -> OpenAIChatModel:
    model = os.environ.get("AGENT_MODEL_OVERRIDE") or DEFAULT_AGENT_MODEL
    if os.environ.get("AGENT_PROVIDER_OVERRIDE") == TIMEWEB_PROVIDER:
        return OpenAIChatModel(
            model,
            settings=OpenAIChatModelSettings(openai_reasoning_effort="none"),
            provider=get_timeweb_provider(),
        )
    return OpenAIChatModel(
        f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{model}/latest",
        provider=get_yandex_provider(),
        profile={"json_schema_transformer": InlineDefsJsonSchemaTransformer},
    )
