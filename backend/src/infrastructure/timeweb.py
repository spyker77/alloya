from pydantic_ai.providers.openai import OpenAIProvider

from src.config import CONFIG

TIMEWEB_BASE_URL = "https://api.timeweb.ai/v1"

_timeweb_provider: OpenAIProvider | None = None


def get_timeweb_provider() -> OpenAIProvider:
    global _timeweb_provider
    if _timeweb_provider is None:
        _timeweb_provider = OpenAIProvider(
            api_key=CONFIG.TIMEWEB_AI_API_KEY,
            base_url=TIMEWEB_BASE_URL,
        )
    return _timeweb_provider
