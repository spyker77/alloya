from functools import cache

from pydantic_ai.providers.openai import OpenAIProvider

from src.config import CONFIG

TIMEWEB_BASE_URL = "https://api.timeweb.ai/v1"


@cache
def get_timeweb_provider() -> OpenAIProvider:
    return OpenAIProvider(
        api_key=CONFIG.TIMEWEB_AI_API_KEY,
        base_url=TIMEWEB_BASE_URL,
    )
