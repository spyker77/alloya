import hashlib
import logging

from redis.exceptions import RedisError

from src.infrastructure.redis import redis_context

logger = logging.getLogger(__name__)


def _key(provider: str, credential_material: str) -> str:
    # Hash so the credential never appears in Redis keys / monitoring / dumps.
    digest = hashlib.sha256(credential_material.encode()).hexdigest()[:16]
    return f"integration:{provider}:token:{digest}"


async def get_cached_token(provider: str, credential_material: str) -> str | None:
    try:
        async with redis_context() as redis:
            value = await redis.get(_key(provider, credential_material))
    except RedisError:
        logger.warning(f"Token cache read failed for {provider} — fetching fresh")
        return None
    if value is None:
        return None
    return value.decode() if isinstance(value, bytes) else str(value)


async def cache_token(provider: str, credential_material: str, token: str, ttl_seconds: int) -> None:
    try:
        async with redis_context() as redis:
            await redis.set(_key(provider, credential_material), token, ex=ttl_seconds)
    except RedisError:
        logger.warning(f"Token cache write failed for {provider} — best-effort, skipping")


async def invalidate_cached_token(provider: str, credential_material: str) -> None:
    try:
        async with redis_context() as redis:
            await redis.delete(_key(provider, credential_material))
    except RedisError:
        logger.warning(f"Token cache invalidation failed for {provider} — best-effort, skipping")
