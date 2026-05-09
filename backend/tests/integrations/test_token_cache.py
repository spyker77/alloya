from src.integrations.token_cache import _key, cache_token, get_cached_token, invalidate_cached_token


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


async def test_cache_roundtrip(redis_client):
    await cache_token("iiko", "test-login", "tok-1", ttl_seconds=60)
    assert await get_cached_token("iiko", "test-login") == "tok-1"


async def test_cache_returns_none_when_missing(redis_client):
    assert await get_cached_token("iiko", "never-cached-login") is None


async def test_invalidate_drops_cached_token(redis_client):
    await cache_token("bnovo", "42:secret", "jwt-x", ttl_seconds=60)
    assert await get_cached_token("bnovo", "42:secret") == "jwt-x"
    await invalidate_cached_token("bnovo", "42:secret")
    assert await get_cached_token("bnovo", "42:secret") is None


async def test_cache_isolates_providers(redis_client):
    await cache_token("iiko", "shared-login", "iiko-tok", ttl_seconds=60)
    await cache_token("bnovo", "shared-login", "bnovo-tok", ttl_seconds=60)
    assert await get_cached_token("iiko", "shared-login") == "iiko-tok"
    assert await get_cached_token("bnovo", "shared-login") == "bnovo-tok"
