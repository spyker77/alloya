import logging

from qdrant_client import AsyncQdrantClient

from src.config import CONFIG

logger = logging.getLogger(__name__)

_client: AsyncQdrantClient | None = None


def get_qdrant_client() -> AsyncQdrantClient:
    global _client
    if _client is None:
        _client = AsyncQdrantClient(host=CONFIG.QDRANT_HOST, port=CONFIG.QDRANT_PORT)
        logger.info(f"Connected to Qdrant at {CONFIG.QDRANT_HOST}:{CONFIG.QDRANT_PORT}")
    return _client


async def close_qdrant_client() -> None:
    global _client
    if _client is not None:
        await _client.close()
        _client = None
        logger.info("Qdrant client connection closed")
