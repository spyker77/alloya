import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from redis.asyncio import ConnectionPool, Redis
from redis.asyncio.client import PubSub
from redis.exceptions import RedisError

from src.config import CONFIG

logger = logging.getLogger(__name__)

REDIS_POOL_MAX_CONNECTIONS = 50
PUBSUB_SUBSCRIBE_ACK_TIMEOUT = 5.0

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


async def subscribe_confirmed(pubsub: PubSub, *channels: str) -> bool:
    try:
        await pubsub.subscribe(*channels)
        for _ in channels:
            ack = await pubsub.get_message(timeout=PUBSUB_SUBSCRIBE_ACK_TIMEOUT)
            if ack is None or ack.get("type") != "subscribe":
                logger.error(f"Redis subscribe unconfirmed for {channels}: {ack}")
                return False
    except RedisError:
        logger.exception(f"Redis subscribe failed for {channels}")
        return False
    return True
