from openai import AsyncOpenAI
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from src.config import CONFIG

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_HEADERS = {"HTTP-Referer": "https://alloya.ru", "X-Title": "Alloya"}

_openrouter_provider: OpenAIProvider | None = None


def get_openrouter_provider() -> OpenAIProvider:
    global _openrouter_provider
    if _openrouter_provider is None:
        _openrouter_provider = OpenAIProvider(
            openai_client=AsyncOpenAI(
                api_key=CONFIG.OPENROUTER_API_KEY,
                base_url=OPENROUTER_BASE_URL,
                default_headers=OPENROUTER_HEADERS,
            )
        )
    return _openrouter_provider


def build_openrouter_model(model_id: str) -> OpenAIChatModel:
    return OpenAIChatModel(model_id, provider=get_openrouter_provider())
