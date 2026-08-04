from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from redis.asyncio import ConnectionPool, Redis

from src.config import CONFIG

REDIS_POOL_MAX_CONNECTIONS = 50

_redis_pool: ConnectionPool | None = None


def _get_pool() -> ConnectionPool:
    global _redis_pool
    if _redis_pool is None:
        _redis_pool = ConnectionPool.from_url(
            CONFIG.REDIS_URL,
            decode_responses=True,
            max_connections=REDIS_POOL_MAX_CONNECTIONS,
            retry_on_timeout=True,
            socket_connect_timeout=5,
            socket_timeout=5,
        )
    return _redis_pool


async def get_redis() -> AsyncGenerator[Redis]:
    client = Redis(connection_pool=_get_pool())
    try:
        yield client
    finally:
        await client.aclose()


async def close_redis_pool() -> None:
    global _redis_pool
    if _redis_pool is not None:
        await _redis_pool.aclose()
        _redis_pool = None


redis_context = asynccontextmanager(get_redis)
