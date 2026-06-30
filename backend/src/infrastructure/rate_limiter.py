import asyncio
import logging
import random
import time

from redis.exceptions import RedisError

from src.ai.models import MODEL_REGISTRY
from src.enums.telephony import TelephonyProviderEnum
from src.infrastructure.redis import redis_context

logger = logging.getLogger(__name__)

# Redis expiry for idle token-bucket state — only needs to outlive any plausible refill gap.
BUCKET_TTL_SECONDS = 300

# Atomic token-bucket in a single Redis round trip — no race conditions.
TOKEN_BUCKET_SCRIPT = """
local tokens_key = KEYS[1]
local timestamp_key = KEYS[2]
local rate = tonumber(ARGV[1])
local capacity = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])

local last_tokens = tonumber(redis.call("get", tokens_key))
if last_tokens == nil then
    last_tokens = capacity
end

local last_refreshed = tonumber(redis.call("get", timestamp_key))
if last_refreshed == nil then
    last_refreshed = now
end

local delta = math.max(0, now - last_refreshed)
local tokens = math.min(capacity, last_tokens + delta * rate)

local allowed = 0
local retry_after = 0

if tokens >= 1 then
    allowed = 1
    tokens = tokens - 1
else
    retry_after = (1 - tokens) / rate
end

redis.call("setex", tokens_key, ttl, tokens)
redis.call("setex", timestamp_key, ttl, now)

return { allowed, tostring(retry_after) }
"""


class RateLimiter:
    @staticmethod
    async def acquire(key: str, rate: float, capacity: int) -> tuple[bool, float]:
        number_of_keys = 2
        tokens_key = f"{key}:tokens"
        last_update_key = f"{key}:last_update"

        try:
            async with redis_context() as redis:
                now = time.time()
                result = await redis.eval(
                    TOKEN_BUCKET_SCRIPT,
                    number_of_keys,
                    tokens_key,
                    last_update_key,
                    rate,
                    capacity,
                    now,
                    BUCKET_TTL_SECONDS,
                )
                return (bool(result[0]), float(result[1]))
        except RedisError:
            logger.warning(f"Rate limiter Redis error on '{key}' — failing open (allowing)")
            return (True, 0.0)

    @staticmethod
    async def wait_for_token(key: str, rate: float, capacity: int, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while True:
            allowed, retry_after = await RateLimiter.acquire(key, rate, capacity)
            if allowed:
                return

            if time.monotonic() >= deadline:
                raise TimeoutError(f"Rate limiter timeout after {timeout}s waiting for token on key '{key}'")

            # Add jitter (±10%) to prevent thundering herd.
            remaining = deadline - time.monotonic()
            sleep_time = min(retry_after, 1.0, remaining) * random.uniform(0.9, 1.1)
            await asyncio.sleep(sleep_time)

    @staticmethod
    async def get_bucket_status(key: str) -> dict[str, float | None]:
        async with redis_context() as redis:
            tokens_key = f"{key}:tokens"
            last_update_key = f"{key}:last_update"

            tokens_str = await redis.get(tokens_key)
            last_update_str = await redis.get(last_update_key)

            if tokens_str is None:
                return {"tokens": None, "last_update": None}

            return {"tokens": float(tokens_str), "last_update": float(last_update_str) if last_update_str else None}

    @staticmethod
    async def reset_bucket(key: str) -> None:
        async with redis_context() as redis:
            tokens_key = f"{key}:tokens"
            last_update_key = f"{key}:last_update"
            await redis.delete(tokens_key, last_update_key)
            logger.info(f"Reset rate limit bucket: {key}")


class RateLimitConfig:
    VOXIMPLANT_CALLS_PER_SECOND = 5.0
    VOXIMPLANT_BURST_CAPACITY = 10
    LIVEKIT_CALLS_PER_SECOND = 3.0
    LIVEKIT_BURST_CAPACITY = 5
    LLM_BURST_CAPACITY = 10

    @staticmethod
    def get_global_voximplant_rate_limit_key() -> str:
        return "rate_limit:voximplant:global"

    @staticmethod
    def get_global_livekit_rate_limit_key() -> str:
        return "rate_limit:livekit:global"

    @staticmethod
    def get_telephony_rate_limit(provider: TelephonyProviderEnum) -> tuple[str, float, int]:
        match provider:
            case TelephonyProviderEnum.VOXIMPLANT:
                return (
                    RateLimitConfig.get_global_voximplant_rate_limit_key(),
                    RateLimitConfig.VOXIMPLANT_CALLS_PER_SECOND,
                    RateLimitConfig.VOXIMPLANT_BURST_CAPACITY,
                )
            case TelephonyProviderEnum.LIVEKIT:
                return (
                    RateLimitConfig.get_global_livekit_rate_limit_key(),
                    RateLimitConfig.LIVEKIT_CALLS_PER_SECOND,
                    RateLimitConfig.LIVEKIT_BURST_CAPACITY,
                )
            case _:
                raise ValueError(f"No telephony rate limit configured for provider {provider!r}")

    @staticmethod
    def get_llm_key(model: str) -> str:
        return f"rate_limit:llm:{model}"

    @staticmethod
    def get_llm_rate(model: str) -> tuple[float, int]:
        if model not in MODEL_REGISTRY:
            raise ValueError(f"Unknown LLM model '{model}'. Available: {list(MODEL_REGISTRY)}")
        return (MODEL_REGISTRY[model].rpm / 60.0, RateLimitConfig.LLM_BURST_CAPACITY)
