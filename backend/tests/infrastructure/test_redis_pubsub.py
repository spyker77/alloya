import contextlib
from uuid import uuid4

import pytest
from redis.exceptions import NoPermissionError

from src.infrastructure.redis import redis_context, subscribe_confirmed


def channel() -> str:
    return f"test:subscribe-confirmed:{uuid4()}"


async def test_a_real_subscription_is_confirmed():
    async with redis_context() as redis:
        pubsub = redis.pubsub()
        try:
            assert await subscribe_confirmed(pubsub, channel()) is True
        finally:
            await pubsub.aclose()


async def test_every_channel_is_confirmed():
    async with redis_context() as redis:
        pubsub = redis.pubsub()
        try:
            assert await subscribe_confirmed(pubsub, channel(), channel(), channel()) is True
        finally:
            await pubsub.aclose()


async def test_no_subscribe_acks_are_left_behind_for_the_next_reader():
    first, second = channel(), channel()
    async with redis_context() as redis:
        pubsub = redis.pubsub()
        try:
            assert await subscribe_confirmed(pubsub, first, second) is True
            await redis.publish(first, "payload")

            message = await pubsub.get_message(timeout=5.0)
            assert message["type"] == "message"
            assert message["data"] == "payload"
        finally:
            await pubsub.aclose()


async def test_a_confirmed_subscription_still_delivers_the_first_message():
    name = channel()
    async with redis_context() as redis:
        pubsub = redis.pubsub()
        try:
            assert await subscribe_confirmed(pubsub, name) is True
            await redis.publish(name, "payload")
            message = None
            while message is None or message["type"] != "message":
                message = await pubsub.get_message(timeout=5.0)
            assert message["data"] == "payload"
        finally:
            await pubsub.aclose()


async def test_an_acl_denied_subscription_is_reported_not_raised(create_acl_client):
    denied = await create_acl_client("resetchannels")
    pubsub = denied.pubsub()
    try:
        assert await subscribe_confirmed(pubsub, channel()) is False
    finally:
        with contextlib.suppress(Exception):
            await pubsub.aclose()


async def test_a_denied_channel_in_a_multi_channel_subscribe_is_reported(create_acl_client):
    partial = await create_acl_client("resetchannels", "&allowed:*")
    pubsub = partial.pubsub()
    try:
        assert await subscribe_confirmed(pubsub, "allowed:stream", "forbidden:stream") is False
    finally:
        with contextlib.suppress(Exception):
            await pubsub.aclose()


async def test_a_denied_subscribe_stays_silent_until_the_first_read(create_acl_client):
    denied = await create_acl_client("resetchannels")
    pubsub = denied.pubsub()
    try:
        await pubsub.subscribe(channel())

        with pytest.raises(NoPermissionError):
            await pubsub.get_message(timeout=5.0)
    finally:
        with contextlib.suppress(Exception):
            await pubsub.aclose()
