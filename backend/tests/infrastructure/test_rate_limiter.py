import asyncio
import time
from contextlib import asynccontextmanager

import pytest
from redis.exceptions import RedisError

from src.enums.telephony import TelephonyProviderEnum
from src.infrastructure.rate_limiter import BUCKET_TTL_SECONDS, RateLimitConfig, RateLimiter


@pytest.mark.parametrize("provider", list(TelephonyProviderEnum))
def test_every_telephony_provider_has_a_rate_limit(provider):
    key, rate, capacity = RateLimitConfig.get_telephony_rate_limit(provider)
    assert isinstance(key, str) and key
    assert isinstance(rate, float) and rate > 0
    assert isinstance(capacity, int) and capacity >= 1


async def test_acquire_allows_first_request(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:first_request")

    allowed, retry_after = await RateLimiter.acquire(key, rate=1.0, capacity=1)

    assert allowed is True
    assert retry_after == 0.0


async def test_acquire_blocks_second_immediate_request(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:second_immediate")

    allowed1, _ = await RateLimiter.acquire(key, rate=1.0, capacity=1)
    assert allowed1 is True

    allowed2, retry_after = await RateLimiter.acquire(key, rate=1.0, capacity=1)
    assert allowed2 is False
    assert retry_after > 0


async def test_acquire_allows_request_after_refill(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:after_refill")

    allowed1, _ = await RateLimiter.acquire(key, rate=1.0, capacity=1)
    assert allowed1 is True

    await asyncio.sleep(1.1)

    allowed2, retry_after = await RateLimiter.acquire(key, rate=1.0, capacity=1)
    assert allowed2 is True
    assert retry_after == 0.0


async def test_acquire_with_burst_capacity(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:burst")

    allowed1, _ = await RateLimiter.acquire(key, rate=1.0, capacity=3)
    allowed2, _ = await RateLimiter.acquire(key, rate=1.0, capacity=3)
    allowed3, _ = await RateLimiter.acquire(key, rate=1.0, capacity=3)

    assert allowed1 is True
    assert allowed2 is True
    assert allowed3 is True

    allowed4, retry_after = await RateLimiter.acquire(key, rate=1.0, capacity=3)
    assert allowed4 is False
    assert retry_after > 0


async def test_acquire_with_higher_rate(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:higher_rate")

    results = []
    for _ in range(5):
        allowed, _ = await RateLimiter.acquire(key, rate=5.0, capacity=5)
        results.append(allowed)

    assert all(results)

    allowed, _ = await RateLimiter.acquire(key, rate=5.0, capacity=5)
    assert allowed is False


async def test_acquire_returns_correct_retry_after(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:retry_after")

    await RateLimiter.acquire(key, rate=1.0, capacity=1)

    _, retry_after = await RateLimiter.acquire(key, rate=1.0, capacity=1)

    assert 0.5 < retry_after <= 1.0


async def test_campaign_reserve_leaves_one_shared_dial_token(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:campaign_reserve")
    for _ in range(4):
        await RateLimiter.wait_for_token(key, rate=0.001, capacity=5, timeout=0, reserved_tokens=1)
    with pytest.raises(TimeoutError):
        await RateLimiter.wait_for_token(key, rate=0.001, capacity=5, timeout=0, reserved_tokens=1)
    await RateLimiter.wait_for_token(key, rate=0.001, capacity=5, timeout=0, reserved_tokens=0)
    with pytest.raises(TimeoutError):
        await RateLimiter.wait_for_token(key, rate=0.001, capacity=5, timeout=0, reserved_tokens=0)


async def test_wait_for_token_returns_immediately_when_available(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:wait_immediate")

    start = time.time()
    await RateLimiter.wait_for_token(key, rate=1.0, capacity=1, timeout=5.0, reserved_tokens=0)
    elapsed = time.time() - start

    assert elapsed < 0.5


async def test_wait_for_token_waits_for_refill(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:wait_refill")

    await RateLimiter.acquire(key, rate=1.0, capacity=1)

    start = time.time()
    await RateLimiter.wait_for_token(key, rate=1.0, capacity=1, timeout=5.0, reserved_tokens=0)
    elapsed = time.time() - start

    assert 0.9 < elapsed < 2.0


async def test_get_bucket_status_empty(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:status_empty")

    status = await RateLimiter.get_bucket_status(key)

    assert status["tokens"] is None
    assert status["last_update"] is None


async def test_get_bucket_status_after_acquire(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:status_after")

    await RateLimiter.acquire(key, rate=1.0, capacity=5)
    status = await RateLimiter.get_bucket_status(key)

    assert status["tokens"] is not None
    assert 3.5 <= status["tokens"] <= 4.5
    assert status["last_update"] is not None


async def test_reset_bucket(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:reset")

    await RateLimiter.acquire(key, rate=1.0, capacity=1)
    await RateLimiter.acquire(key, rate=1.0, capacity=1)

    allowed, _ = await RateLimiter.acquire(key, rate=1.0, capacity=1)
    assert allowed is False

    await RateLimiter.reset_bucket(key)

    allowed, _ = await RateLimiter.acquire(key, rate=1.0, capacity=1)
    assert allowed is True


async def test_acquire_sets_fixed_bucket_ttl(clean_rate_limit_key, redis_client):
    key = clean_rate_limit_key("test:rate_limit:ttl")

    await RateLimiter.acquire(key, rate=1.0, capacity=1)

    assert 0 < await redis_client.ttl(f"{key}:tokens") <= BUCKET_TTL_SECONDS


def test_default_config_values():
    assert RateLimitConfig.LIVEKIT_CALLS_PER_SECOND == 3.0
    assert RateLimitConfig.LIVEKIT_BURST_CAPACITY == 5
    assert RateLimitConfig.LLM_BURST_CAPACITY == 10


async def test_sequential_requests_respect_limit(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:sequential")

    for _ in range(3):
        allowed, _ = await RateLimiter.acquire(key, rate=1.0, capacity=3)
        assert allowed is True

    allowed, retry_after = await RateLimiter.acquire(key, rate=1.0, capacity=3)
    assert allowed is False
    assert retry_after > 0


async def test_waiters_eventually_succeed(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:wait_sequential")

    await RateLimiter.acquire(key, rate=2.0, capacity=1)

    start = time.time()
    await RateLimiter.wait_for_token(key, rate=2.0, capacity=1, timeout=5.0, reserved_tokens=0)
    elapsed = time.time() - start

    assert elapsed >= 0.4


async def test_concurrent_acquire_respects_capacity(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:concurrent")
    capacity = 5

    num_requests = 20
    tasks = [RateLimiter.acquire(key, rate=1.0, capacity=capacity) for _ in range(num_requests)]
    results = await asyncio.gather(*tasks)

    allowed_count = sum(1 for allowed, _ in results if allowed)

    assert allowed_count == capacity


async def test_concurrent_acquire_with_single_capacity(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:concurrent_single")

    num_requests = 10
    tasks = [RateLimiter.acquire(key, rate=1.0, capacity=1) for _ in range(num_requests)]
    results = await asyncio.gather(*tasks)

    allowed_count = sum(1 for allowed, _ in results if allowed)
    assert allowed_count == 1


async def test_concurrent_wait_for_token_serializes_properly(clean_rate_limit_key):
    key = clean_rate_limit_key("test:rate_limit:concurrent_wait")

    await RateLimiter.acquire(key, rate=2.0, capacity=1)

    start = time.time()
    tasks = [RateLimiter.wait_for_token(key, rate=2.0, capacity=1, timeout=5.0, reserved_tokens=0) for _ in range(3)]
    await asyncio.gather(*tasks)
    elapsed = time.time() - start

    assert elapsed >= 0.5


async def test_a_redis_blip_denies_instead_of_unleashing_the_dialer(monkeypatch):
    @asynccontextmanager
    async def broken_redis():
        raise RedisError("connection reset")
        yield

    monkeypatch.setattr("src.infrastructure.rate_limiter.redis_context", broken_redis)

    allowed, retry_after = await RateLimiter.acquire("rate_limit:test:blip", rate=3.0, capacity=5)

    assert allowed is False
    assert retry_after > 0
