from firecrawl import AsyncFirecrawl

from src.config import CONFIG

_firecrawl_client: AsyncFirecrawl | None = None


def get_firecrawl_client() -> AsyncFirecrawl:
    global _firecrawl_client
    if _firecrawl_client is None:
        _firecrawl_client = AsyncFirecrawl(api_key=CONFIG.FIRECRAWL_API_KEY, timeout=60.0)
    return _firecrawl_client
