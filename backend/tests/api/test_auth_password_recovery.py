from unittest.mock import AsyncMock, patch

from redis.exceptions import RedisError

RECOVERY = "/auth/password/forgot"


async def test_a_redis_blip_does_not_silently_kill_password_recovery(test_client, test_user):
    with (
        patch("src.infrastructure.rate_limiter.RateLimiter.acquire", side_effect=RedisError("down")),
        patch("src.api.auth.send_password_reset_email_task.kiq", new_callable=AsyncMock) as kiq,
    ):
        response = await test_client.post(RECOVERY, json={"email": test_user.user.email})

    assert response.status_code == 200
    kiq.assert_awaited_once(), "лимитер упал — письмо не ушло, а ответ обещал ссылку"


async def test_a_dead_broker_cannot_tell_a_real_address_from_a_stranger(test_client, test_user):
    with patch("src.api.auth.send_password_reset_email_task.kiq", side_effect=RuntimeError("broker down")):
        real = await test_client.post(RECOVERY, json={"email": test_user.user.email})
        stranger = await test_client.post(RECOVERY, json={"email": "nobody@example.com"})

    assert real.status_code == stranger.status_code == 200
    assert real.json() == stranger.json()
