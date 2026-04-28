from openai import AsyncOpenAI
from pydantic_ai.providers.openai import OpenAIProvider

from src.config import CONFIG

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

OPENROUTER_DEFAULT_HEADERS = {"HTTP-Referer": "https://alloya.ru", "X-OpenRouter-Title": "Alloya"}

_openrouter_client: AsyncOpenAI | None = None
_openrouter_provider: OpenAIProvider | None = None


def get_openrouter_client() -> AsyncOpenAI:
    global _openrouter_client
    if _openrouter_client is None:
        _openrouter_client = AsyncOpenAI(
            api_key=CONFIG.OPENROUTER_API_KEY,
            base_url=OPENROUTER_BASE_URL,
            default_headers=OPENROUTER_DEFAULT_HEADERS,
            max_retries=5,
            timeout=30.0,
        )
    return _openrouter_client


async def close_openrouter_client() -> None:
    global _openrouter_client
    if _openrouter_client is not None:
        await _openrouter_client.close()
        _openrouter_client = None


def get_openrouter_provider() -> OpenAIProvider:
    global _openrouter_provider
    if _openrouter_provider is None:
        _openrouter_provider = OpenAIProvider(
            api_key=CONFIG.OPENROUTER_API_KEY,
            base_url=OPENROUTER_BASE_URL,
        )
    return _openrouter_provider
