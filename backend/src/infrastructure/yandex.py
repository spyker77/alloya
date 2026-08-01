import os

import httpx
from openai import AsyncOpenAI
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings
from pydantic_ai.providers.openai import OpenAIProvider

from src.ai.models import DEFAULT_AGENT_MODEL
from src.config import CONFIG
from src.infrastructure.timeweb import get_timeweb_provider

# Tight per-phase timeout + no SDK retries → ~30s cap on Yandex stalls (default would be 30min).
YANDEX_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=30.0, pool=5.0)
YANDEX_MAX_RETRIES = 0

# The agent-model seam has exactly one alternative provider, and it is for evaluation only.
TIMEWEB_PROVIDER = "timeweb"

_yandex_provider: OpenAIProvider | None = None
_yandex_vector_store_client: AsyncOpenAI | None = None


def get_yandex_provider() -> OpenAIProvider:
    global _yandex_provider
    if _yandex_provider is None:
        _yandex_provider = OpenAIProvider(
            openai_client=AsyncOpenAI(
                api_key=CONFIG.YANDEX_API_KEY,
                base_url=CONFIG.YANDEX_BASE_URL,
                timeout=YANDEX_TIMEOUT,
                max_retries=YANDEX_MAX_RETRIES,
            )
        )
    return _yandex_provider


def get_yandex_vector_store_client() -> AsyncOpenAI:
    # Separate client: Vector Stores + Responses need the `project` (folder) header;
    # chat path uses the folder in the model id and must not set the header.
    global _yandex_vector_store_client
    if _yandex_vector_store_client is None:
        _yandex_vector_store_client = AsyncOpenAI(
            api_key=CONFIG.YANDEX_API_KEY,
            base_url=CONFIG.YANDEX_BASE_URL,
            project=CONFIG.YANDEX_FOLDER_ID,
            timeout=YANDEX_TIMEOUT,
            max_retries=YANDEX_MAX_RETRIES,
        )
    return _yandex_vector_store_client


def build_default_agent_model() -> OpenAIChatModel:
    model = os.environ.get("AGENT_MODEL_OVERRIDE") or DEFAULT_AGENT_MODEL
    if os.environ.get("AGENT_PROVIDER_OVERRIDE") == TIMEWEB_PROVIDER:
        return OpenAIChatModel(
            model,
            settings=OpenAIChatModelSettings(openai_reasoning_effort="none"),
            provider=get_timeweb_provider(),
        )
    return OpenAIChatModel(f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{model}/latest", provider=get_yandex_provider())
