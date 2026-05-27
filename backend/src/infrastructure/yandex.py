import httpx
from openai import AsyncOpenAI
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from src.ai.models import DEFAULT_AGENT_MODEL
from src.config import CONFIG

YANDEX_BASE_URL = "https://ai.api.cloud.yandex.net/v1"

# Tight per-phase timeout + no SDK retries → ~30s cap on Yandex stalls (default would be 30min).
YANDEX_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=30.0, pool=5.0)
YANDEX_MAX_RETRIES = 0

_yandex_provider: OpenAIProvider | None = None
_yandex_vector_store_client: AsyncOpenAI | None = None


def get_yandex_provider() -> OpenAIProvider:
    global _yandex_provider
    if _yandex_provider is None:
        _yandex_provider = OpenAIProvider(
            openai_client=AsyncOpenAI(
                api_key=CONFIG.YANDEX_API_KEY,
                base_url=YANDEX_BASE_URL,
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
            base_url=YANDEX_BASE_URL,
            project=CONFIG.YANDEX_FOLDER_ID,
            timeout=YANDEX_TIMEOUT,
            max_retries=YANDEX_MAX_RETRIES,
        )
    return _yandex_vector_store_client


def build_default_agent_model() -> OpenAIChatModel:
    return OpenAIChatModel(
        f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{DEFAULT_AGENT_MODEL}/latest",
        provider=get_yandex_provider(),
    )
