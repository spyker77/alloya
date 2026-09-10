import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable

from redis.exceptions import RedisError

from src.infrastructure.redis import redis_context
from src.integrations.base import VENDOR_TIMEOUT_SECONDS, IntegrationTransientError

logger = logging.getLogger(__name__)

TOKEN_LOCK_RELEASE_TIMEOUT_SECONDS = 1.0


def _key(provider: str, credential_material: str) -> str:
    digest = hashlib.sha256(credential_material.encode()).hexdigest()[:16]
    return f"integration:{provider}:token:{digest}"


async def get_or_fetch_token(
    provider: str,
    credential_material: str,
    ttl_seconds: int,
    fetch_token: Callable[[], Awaitable[str]],
    timeout_seconds: float,
) -> str:
    key = _key(provider, credential_material)
    timeout = min(timeout_seconds, VENDOR_TIMEOUT_SECONDS)
    try:
        async with asyncio.timeout(timeout), redis_context() as redis:
            value = await redis.get(key)
            if value is not None:
                return value.decode() if isinstance(value, bytes) else str(value)
            lock = redis.lock(
                f"{key}:refresh",
                timeout=timeout + 2 * TOKEN_LOCK_RELEASE_TIMEOUT_SECONDS,
                blocking_timeout=timeout,
                thread_local=False,
            )
            if not await lock.acquire():
                raise IntegrationTransientError(f"{provider} token refresh is busy")
            try:
                value = await redis.get(key)
                if value is not None:
                    return value.decode() if isinstance(value, bytes) else str(value)
                token = await fetch_token()
                await redis.set(key, token, ex=ttl_seconds)
                return token
            finally:
                try:
                    async with asyncio.timeout(TOKEN_LOCK_RELEASE_TIMEOUT_SECONDS):
                        await lock.release()
                except RedisError, TimeoutError:
                    logger.warning(f"Token refresh lease release failed for {provider}")
    except RedisError as exc:
        raise IntegrationTransientError(f"{provider} token cache is unavailable") from exc
    except TimeoutError as exc:
        raise IntegrationTransientError(f"{provider} token refresh timed out") from exc


async def invalidate_cached_token(provider: str, credential_material: str) -> None:
    try:
        async with redis_context() as redis:
            await redis.delete(_key(provider, credential_material))
    except RedisError:
        logger.warning(f"Token cache invalidation failed for {provider} — best-effort, skipping")
