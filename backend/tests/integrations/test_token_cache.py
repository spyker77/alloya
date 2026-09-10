import asyncio
from unittest.mock import AsyncMock

import httpx2
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from src.integrations import token_cache
from src.integrations.base import IntegrationAuthError, IntegrationTransientError
from src.integrations.bnovo.client import BnovoClient
from src.integrations.iiko.client import IikoCloudClient
from src.integrations.token_cache import _key, get_or_fetch_token, invalidate_cached_token


def test_key_does_not_contain_credential_material():
    secret = "00000000-0000-0000-0000-000000000000"
    key = _key("iiko", secret)
    assert secret not in key
    assert key.startswith("integration:iiko:token:")


def test_key_is_stable_for_same_credential():
    assert _key("iiko", "abc") == _key("iiko", "abc")


def test_key_differs_per_provider():
    assert _key("iiko", "abc") != _key("bnovo", "abc")


def test_key_differs_per_credential():
    assert _key("iiko", "abc") != _key("iiko", "abd")


async def test_invalidate_requires_fresh_coordinated_fetch(token_cache_backend):
    fetch = AsyncMock(side_effect=["jwt-old", "jwt-new"])
    assert await get_or_fetch_token("bnovo", "42:secret", 60, fetch, 1) == "jwt-old"
    await invalidate_cached_token("bnovo", "42:secret")
    assert await get_or_fetch_token("bnovo", "42:secret", 60, fetch, 1) == "jwt-new"
    assert fetch.await_count == 2


async def test_cache_isolates_providers(token_cache_backend):
    for provider in ("iiko", "bnovo"):
        fetch = AsyncMock(return_value=f"{provider}-token")
        assert await get_or_fetch_token(provider, "shared-login", 60, fetch, 1) == f"{provider}-token"
        fetch.assert_awaited_once()
    for provider in ("iiko", "bnovo"):
        fetch = AsyncMock()
        assert await get_or_fetch_token(provider, "shared-login", 60, fetch, 1) == f"{provider}-token"
        fetch.assert_not_awaited()


async def test_refresh_failure_releases_lease_for_waiter_retry(token_cache_backend):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fail():
        entered.set()
        await release.wait()
        raise IntegrationAuthError("rejected")

    first = asyncio.create_task(get_or_fetch_token("iiko", "credential", 60, fail, 1))
    await entered.wait()
    succeed = AsyncMock(return_value="retried")
    second = asyncio.create_task(get_or_fetch_token("iiko", "credential", 60, succeed, 1))
    release.set()
    with pytest.raises(IntegrationAuthError):
        await first
    assert await asyncio.wait_for(second, 1) == "retried"
    assert await token_cache_backend.get(_key("iiko", "credential")) == "retried"
    succeed.assert_awaited_once()
    assert not any(key.endswith(":refresh") for key in token_cache_backend.values)


@pytest.mark.parametrize("cancel_owner", [False, True])
async def test_cancelled_refresh_owner_or_waiter_leaves_no_hung_waiter(token_cache_backend, cancel_owner):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fetch():
        entered.set()
        await release.wait()
        return "leader"

    first = asyncio.create_task(get_or_fetch_token("iiko", "credential", 60, fetch, 1))
    await entered.wait()
    second = asyncio.create_task(get_or_fetch_token("iiko", "credential", 60, AsyncMock(return_value="waiter"), 1))
    await asyncio.sleep(0)
    cancelled = first if cancel_owner else second
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    release.set()
    survivor = second if cancel_owner else first
    expected = "waiter" if cancel_owner else "leader"
    assert await asyncio.wait_for(survivor, 1) == expected
    assert await token_cache_backend.get(_key("iiko", "credential")) == expected
    assert not any(key.endswith(":refresh") for key in token_cache_backend.values)


async def test_refresh_deadline_bounds_slow_fetch_and_next_attempt_can_retry(token_cache_backend):
    cancelled = asyncio.Event()

    async def slow():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    with pytest.raises(IntegrationTransientError, match="timed out"):
        await asyncio.wait_for(get_or_fetch_token("iiko", "credential", 60, slow, 0.02), 0.5)
    assert cancelled.is_set()
    assert not token_cache_backend.values
    assert await get_or_fetch_token("iiko", "credential", 60, AsyncMock(return_value="retry"), 1) == "retry"
    options = token_cache_backend.lock_options[0]
    assert options["thread_local"] is False
    assert options["timeout"] > options["blocking_timeout"] == 0.02


async def test_refresh_lease_wait_is_bounded_without_vendor_fallback(token_cache_backend):
    key = f"{_key('iiko', 'credential')}:refresh"
    await token_cache_backend.set(key, b"other-owner", ex=60)
    fetch = AsyncMock(return_value="must-not-fetch")
    with pytest.raises(IntegrationTransientError):
        await asyncio.wait_for(get_or_fetch_token("iiko", "credential", 60, fetch, 0.02), 0.5)
    fetch.assert_not_awaited()
    assert await token_cache_backend.get(key) == b"other-owner"


async def test_unavailable_redis_never_fans_out_to_vendor(token_cache_backend, monkeypatch):
    monkeypatch.setattr(token_cache_backend, "get", AsyncMock(side_effect=RedisConnectionError()))
    fetch = AsyncMock(return_value="must-not-fetch")
    with pytest.raises(IntegrationTransientError, match="cache is unavailable"):
        await get_or_fetch_token("iiko", "credential", 60, fetch, 1)
    fetch.assert_not_awaited()


async def test_cached_token_needs_no_lease_or_fetch(token_cache_backend, monkeypatch):
    assert await get_or_fetch_token("iiko", "credential", 60, AsyncMock(return_value="cached"), 1) == "cached"
    monkeypatch.setattr(token_cache_backend, "lock", lambda *_args, **_kwargs: pytest.fail("cache hit must not lock"))
    fetch = AsyncMock()
    assert await get_or_fetch_token("iiko", "credential", 60, fetch, 1) == "cached"
    fetch.assert_not_awaited()


async def test_slow_lease_release_is_bounded_and_does_not_erase_cached_token(token_cache_backend, monkeypatch):
    release_started = asyncio.Event()
    make_lock = token_cache_backend.lock

    async def slow_release():
        release_started.set()
        await asyncio.Event().wait()

    def slow_lock(name, **kwargs):
        lock = make_lock(name, **kwargs)
        monkeypatch.setattr(lock, "release", slow_release)
        return lock

    monkeypatch.setattr(token_cache, "TOKEN_LOCK_RELEASE_TIMEOUT_SECONDS", 0.02)
    monkeypatch.setattr(token_cache_backend, "lock", slow_lock)
    token = await asyncio.wait_for(
        get_or_fetch_token(
            "iiko",
            "credential",
            60,
            AsyncMock(return_value="cached"),
            1,
        ),
        0.5,
    )
    assert release_started.is_set()
    assert token == "cached"
    assert await token_cache_backend.get(_key("iiko", "credential")) == "cached"
    assert token_cache_backend.lock_options[0]["timeout"] > 1


@pytest.mark.parametrize(
    ("client_class", "kwargs", "receipt"),
    [
        (IikoCloudClient, {"api_key": "key", "app_id": "app", "client_secret": "secret"}, {"token": "retry"}),
        (BnovoClient, {"account_id": 32145, "api_password": "secret"}, {"data": {"access_token": "retry"}}),
    ],
)
async def test_client_auth_deadline_cancels_transport_and_allows_new_instance_retry(
    token_cache_backend,
    client_class,
    kwargs,
    receipt,
):
    calls = []
    cancelled = asyncio.Event()

    async def handler(request):
        calls.append(request.url)
        if len(calls) == 1:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        return httpx2.Response(200, json=receipt)

    transport = httpx2.MockTransport(handler)
    first = client_class(**kwargs, transport=transport, timeout=0.02)
    with pytest.raises(IntegrationTransientError, match="timed out"):
        await asyncio.wait_for(first._ensure_token(), 0.5)
    assert cancelled.is_set()
    assert first.access_token is None
    second = client_class(**kwargs, transport=transport, timeout=0.5)
    assert await asyncio.wait_for(second._ensure_token(), 0.5) == "retry"
    assert len(calls) == 2


async def test_cache_write_failure_is_transient_and_releases_lease(token_cache_backend, monkeypatch):
    original_set = token_cache_backend.set

    async def set_value(key, value, **kwargs):
        if not kwargs.get("nx"):
            raise RedisConnectionError()
        return await original_set(key, value, **kwargs)

    monkeypatch.setattr(token_cache_backend, "set", set_value)
    with pytest.raises(IntegrationTransientError, match="cache is unavailable"):
        await get_or_fetch_token("iiko", "credential", 60, AsyncMock(return_value="uncached"), 1)
    assert not token_cache_backend.values
