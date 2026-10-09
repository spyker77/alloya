from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from redis.exceptions import RedisError

from src.infrastructure.db import db_context
from src.services.api_key import API_KEY_CACHE_PREFIX, API_KEY_CACHE_TTL, APIKeyService
from src.utils.time_utils import utcnow


async def test_create_api_key(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Test Key",
        created_by_user_id=test_user.user.id,
    )

    assert api_key is not None
    assert api_key.name == "Test Key"
    assert api_key.workspace_id == test_user.workspace_id
    assert api_key.is_active is True
    assert api_key.expires_at is None
    assert len(plain_key) > 0
    assert api_key.key_prefix == plain_key[:8]


async def test_create_api_key_with_expiry(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, _ = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Expiring Key",
        expires_in_days=30,
        created_by_user_id=test_user.user.id,
    )

    assert api_key.expires_at is not None
    expected_expiry = utcnow() + timedelta(days=30)
    assert abs((api_key.expires_at - expected_expiry).total_seconds()) < 60


async def test_validate_api_key_success(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Validate Me",
        created_by_user_id=test_user.user.id,
    )

    validated = await api_key_service.validate_api_key(plain_key)

    assert validated is not None
    assert validated.id == api_key.id
    assert validated.last_used_at is not None


async def test_validate_api_key_cache_hit(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Cache Test",
        created_by_user_id=test_user.user.id,
    )

    validated1 = await api_key_service.validate_api_key(plain_key)
    assert validated1 is not None
    assert validated1.id == api_key.id

    validated2 = await api_key_service.validate_api_key(plain_key)
    assert validated2 is not None
    assert validated2.id == api_key.id


async def test_validate_api_key_throttles_recent_last_used(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Throttle Recent",
        created_by_user_id=test_user.user.id,
    )
    recent = utcnow() - timedelta(seconds=5)
    api_key.last_used_at = recent
    await db_session.commit()

    validated = await api_key_service.validate_api_key(plain_key)

    assert validated is not None
    assert validated.last_used_at < utcnow() - timedelta(seconds=1)


async def test_validate_api_key_updates_stale_last_used(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Stale Update",
        created_by_user_id=test_user.user.id,
    )
    api_key.last_used_at = utcnow() - timedelta(minutes=5)
    await db_session.commit()

    validated = await api_key_service.validate_api_key(plain_key)

    assert validated is not None
    assert validated.last_used_at > utcnow() - timedelta(seconds=10)


async def test_validate_api_key_invalid(db_session, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    validated = await api_key_service.validate_api_key("invalid_key")

    assert validated is None


async def test_validate_api_key_deactivated(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Deactivated Key",
        created_by_user_id=test_user.user.id,
    )
    await api_key_service.deactivate_api_key(api_key.id, test_user.workspace_id)

    validated = await api_key_service.validate_api_key(plain_key)

    assert validated is None


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("elapsed", [timedelta(), timedelta(days=1)])
async def test_validate_api_key_expired(redis_client, test_user, db_session, monkeypatch, cached, elapsed):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Expired Key",
        expires_in_days=1,
        created_by_user_id=test_user.user.id,
    )
    if cached:
        assert await api_key_service.validate_api_key(plain_key) is not None
    now = api_key.expires_at + elapsed
    monkeypatch.setattr("src.services.api_key.utcnow", lambda: now)
    assert await api_key_service.validate_api_key(plain_key) is None
    await db_session.refresh(api_key)
    assert api_key.is_active is False


async def test_get_api_key_by_id(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, _ = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Find Me",
        created_by_user_id=test_user.user.id,
    )

    found = await api_key_service.get_api_key_by_id(api_key.id, test_user.workspace_id)

    assert found is not None
    assert found.id == api_key.id
    assert found.name == "Find Me"


@pytest.mark.parametrize(
    "method, expected",
    [
        ("get_api_key_by_id", None),
        ("rotate_api_key", None),
        ("deactivate_api_key", False),
    ],
    ids=["get", "rotate", "deactivate"],
)
async def test_not_found(db_session, redis_client, test_user, method, expected):
    api_key_service = APIKeyService(db_session, redis_client)
    result = await getattr(api_key_service, method)(uuid4(), test_user.workspace_id)

    assert result is expected


@pytest.mark.parametrize(
    "method, expected",
    [
        ("get_api_key_by_id", None),
        ("rotate_api_key", None),
        ("deactivate_api_key", False),
    ],
    ids=["get", "rotate", "deactivate"],
)
async def test_wrong_workspace(db_session, redis_client, test_user, create_test_user, method, expected):
    api_key_service = APIKeyService(db_session, redis_client)
    other_user = await create_test_user()
    api_key, _ = await api_key_service.create_api_key(
        other_user.workspace_id,
        "Other's Key",
        created_by_user_id=other_user.user.id,
    )

    result = await getattr(api_key_service, method)(api_key.id, test_user.workspace_id)

    assert result is expected


async def test_list_api_keys(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    for i in range(5):
        await api_key_service.create_api_key(
            test_user.workspace_id,
            f"Key {i}",
            created_by_user_id=test_user.user.id,
        )

    keys, total = await api_key_service.list_api_keys(test_user.workspace_id, page=1, page_size=10)

    assert total == 5
    assert len(keys) == 5


async def test_list_api_keys_pagination(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    for i in range(5):
        await api_key_service.create_api_key(
            test_user.workspace_id,
            f"Key {i}",
            created_by_user_id=test_user.user.id,
        )

    keys, total = await api_key_service.list_api_keys(test_user.workspace_id, page=1, page_size=2)

    assert total == 5
    assert len(keys) == 2


async def test_list_api_keys_only_active(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    key1, _ = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Active",
        created_by_user_id=test_user.user.id,
    )
    key2, _ = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Deactivated",
        created_by_user_id=test_user.user.id,
    )
    await api_key_service.deactivate_api_key(key2.id, test_user.workspace_id)

    keys, total = await api_key_service.list_api_keys(test_user.workspace_id, page=1, page_size=10)

    assert total == 1
    assert keys[0].id == key1.id


async def test_list_api_keys_user_isolation(db_session, redis_client, test_user, create_test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    other_user = await create_test_user()
    await api_key_service.create_api_key(
        test_user.workspace_id,
        "My Key",
        created_by_user_id=test_user.user.id,
    )
    await api_key_service.create_api_key(
        other_user.workspace_id,
        "Other's Key",
        created_by_user_id=other_user.user.id,
    )

    keys, total = await api_key_service.list_api_keys(test_user.workspace_id, page=1, page_size=10)

    assert total == 1
    assert keys[0].name == "My Key"


async def test_rotate_api_key(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, old_plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Rotate Me",
        created_by_user_id=test_user.user.id,
    )
    old_hash = api_key.key_hash

    result = await api_key_service.rotate_api_key(api_key.id, test_user.workspace_id)

    assert result is not None
    rotated_key, new_plain_key = result
    assert new_plain_key != old_plain_key
    assert rotated_key.key_hash != old_hash
    assert rotated_key.rotated_at is not None


async def test_rotate_api_key_invalidates_old_key(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, old_plain_key = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Rotate Me",
        created_by_user_id=test_user.user.id,
    )
    await api_key_service.rotate_api_key(api_key.id, test_user.workspace_id)

    validated = await api_key_service.validate_api_key(old_plain_key)

    assert validated is None


async def test_deactivate_api_key(db_session, redis_client, test_user):
    api_key_service = APIKeyService(db_session, redis_client)
    api_key, _ = await api_key_service.create_api_key(
        test_user.workspace_id,
        "Delete Me",
        created_by_user_id=test_user.user.id,
    )

    success = await api_key_service.deactivate_api_key(api_key.id, test_user.workspace_id)

    assert success is True


@pytest.mark.parametrize("rotate", [False, True])
async def test_key_retirement_survives_cache_failure(
    db_session,
    redis_client,
    test_user,
    monkeypatch,
    fresh_session_db,
    rotate,
):
    service = APIKeyService(db_session, redis_client)
    key, secret = await service.create_api_key(test_user.workspace_id, "Cache failure", test_user.user.id)
    assert await service.validate_api_key(secret) is not None
    monkeypatch.setattr(redis_client, "delete", AsyncMock(side_effect=RedisError("Cache unavailable")))
    if rotate:
        result = await service.rotate_api_key(key.id, test_user.workspace_id)
        assert result is not None
        replacement = result[1]
    else:
        assert await service.deactivate_api_key(key.id, test_user.workspace_id)
    async with db_context() as independent:
        validator = APIKeyService(independent, redis_client)
        assert await validator.validate_api_key(secret) is None
        if rotate:
            assert await validator.validate_api_key(replacement) is not None


async def test_a_rotated_secret_cannot_reenter_through_late_cache_repopulation(
    db_session,
    redis_client,
    test_user,
    fresh_session_db,
):
    service = APIKeyService(db_session, redis_client)
    key, secret = await service.create_api_key(test_user.workspace_id, "Rotation ordering", test_user.user.id)
    assert await service.validate_api_key(secret) is not None
    cache_key = f"{API_KEY_CACHE_PREFIX}{service.hash_key(secret)}"
    cached = await redis_client.get(cache_key)
    assert cached is not None
    result = await service.rotate_api_key(key.id, test_user.workspace_id)
    assert result is not None
    async with db_context() as independent:
        validator = APIKeyService(independent, redis_client)
        assert await validator.validate_api_key(secret) is None
        await redis_client.set(cache_key, cached, ex=API_KEY_CACHE_TTL)
        assert await validator.validate_api_key(secret) is None
        assert await validator.validate_api_key(result[1]) is not None


async def test_hash_key_consistency(db_session, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    key = "test_key_12345"
    hash1 = api_key_service.hash_key(key)
    hash2 = api_key_service.hash_key(key)

    assert hash1 == hash2


async def test_get_prefix(db_session, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    key = "abcdefghij1234567890"
    prefix = api_key_service.get_prefix(key)

    assert prefix == "abcdefgh"
    assert len(prefix) == 8


async def test_generate_api_key_uniqueness(db_session, redis_client):
    api_key_service = APIKeyService(db_session, redis_client)
    key1 = api_key_service.generate_api_key()
    key2 = api_key_service.generate_api_key()

    assert key1 != key2
