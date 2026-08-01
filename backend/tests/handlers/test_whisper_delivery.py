import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import orjson
from sqlalchemy import select

from src.enums.telephony import CallStatusEnum
from src.handlers.call_helpers.control_plane import WHISPER_PREFIX
from src.infrastructure.db import db_context
from src.infrastructure.redis import redis_context
from src.models.message import Message
from src.services.live import publish_whisper

from ._factories import make_call_handler

POOL_MAX_CONNECTIONS = 50


async def until(predicate, timeout: float = 5.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return predicate()


def whisper_handler(call):
    handler = make_call_handler(call=call, call_id=str(call.id))
    handler.assistant_config.recording_enabled = False
    handler.provider_ws = AsyncMock()
    handler.provider_ws.state.name = "OPEN"
    handler.finalize_call_once = AsyncMock()
    return handler


async def injected_texts(handler) -> list[str]:
    texts = []
    for sent in handler.provider_ws.send.call_args_list:
        item = orjson.loads(sent[0][0])
        if item.get("type") == "conversation.item.create":
            texts.append(item["item"]["content"][0]["text"])
    return texts


async def stored_messages(call_id) -> list[str]:
    async with db_context() as db:
        result = await db.execute(select(Message).where(Message.call_id == call_id).order_by(Message.sequence))
        return [m.content for m in result.scalars().all()]


async def ping_through_shared_pool() -> bool:
    async with redis_context() as redis:
        return await redis.ping()


async def test_whisper_reaches_only_the_addressed_call(live_manager, create_call):
    call_a = await create_call(status=CallStatusEnum.PROCESSING)
    call_b = await create_call(status=CallStatusEnum.PROCESSING)
    handler_a = whisper_handler(call_a)
    handler_b = whisper_handler(call_b)

    handler_a.live_manager = live_manager
    handler_b.live_manager = live_manager
    await handler_a.register_whisper_listener()
    await handler_b.register_whisper_listener()

    await publish_whisper(call_a.id, "Предложи скидку")

    assert await until(lambda: bool(handler_a.state.messages))

    assert await stored_messages(call_a.id) == ["[WHISPER] Предложи скидку"]
    assert await injected_texts(handler_a) == [f"{WHISPER_PREFIX} Предложи скидку"]

    assert await stored_messages(call_b.id) == []
    assert await injected_texts(handler_b) == []
    assert handler_b.state.messages == []


async def test_whisper_stops_when_the_call_ends(live_manager, create_call):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    handler = whisper_handler(call)
    handler.live_manager = live_manager

    async with handler._call_resources():
        await handler.register_whisper_listener()
        assert str(call.id) in live_manager.whisper_listeners

    assert str(call.id) not in live_manager.whisper_listeners

    await publish_whisper(call.id, "Слишком поздно")
    await asyncio.sleep(0.3)

    assert await stored_messages(call.id) == []
    assert await injected_texts(handler) == []


async def test_whisper_stops_when_the_call_enters_monitor_mode(live_manager, create_call):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    handler = whisper_handler(call)
    handler.live_manager = live_manager
    await handler.register_whisper_listener()

    await handler.enter_monitor_mode()

    assert str(call.id) not in live_manager.whisper_listeners

    await publish_whisper(call.id, "Оператор уже говорит")
    await asyncio.sleep(0.3)

    assert await stored_messages(call.id) == []


async def test_whisper_delivery_resumes_after_valkey_drops_the_subscriber(live_manager, create_call):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    handler = whisper_handler(call)
    handler.live_manager = live_manager
    await handler.register_whisper_listener()

    await publish_whisper(call.id, "До обрыва")
    assert await until(lambda: len(handler.state.messages) == 1)

    async with redis_context() as redis:
        killed = await redis.execute_command("CLIENT", "KILL", "TYPE", "pubsub")
    assert killed >= 1

    assert await until(lambda: live_manager._sub_redis is None, timeout=5.0)

    async def whisper_lands() -> bool:
        await publish_whisper(call.id, "После обрыва")
        return await until(lambda: len(handler.state.messages) == 2, timeout=1.0)

    resumed = False
    for _ in range(30):
        if await whisper_lands():
            resumed = True
            break
    assert resumed

    assert await stored_messages(call.id) == ["[WHISPER] До обрыва", "[WHISPER] После обрыва"]


async def test_a_stuck_listener_does_not_deafen_the_other_calls(live_manager):
    live_manager.WHISPER_DELIVERY_TIMEOUT = 0.2
    stuck_entered = asyncio.Event()
    stuck_id, healthy_id = uuid4(), uuid4()
    healthy_received: list[str] = []

    async def stuck(text: str) -> None:
        stuck_entered.set()
        await asyncio.Event().wait()

    async def healthy(text: str) -> None:
        healthy_received.append(text)

    await live_manager.add_whisper_listener(stuck_id, stuck)
    await live_manager.add_whisper_listener(healthy_id, healthy)

    await publish_whisper(stuck_id, "зависнет")
    await asyncio.wait_for(stuck_entered.wait(), timeout=5.0)

    await publish_whisper(healthy_id, "должно дойти")
    assert await until(lambda: healthy_received == ["должно дойти"])


async def test_deregistering_twice_is_harmless(live_manager, create_call):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    handler = whisper_handler(call)
    handler.live_manager = live_manager
    await handler.register_whisper_listener()

    await handler.unregister_whisper_listener()
    await handler.unregister_whisper_listener()

    assert live_manager.whisper_listeners == {}


async def test_whisper_listeners_do_not_consume_shared_pool_connections(live_manager):
    received: dict[str, list[str]] = {}
    call_ids = [uuid4() for _ in range(POOL_MAX_CONNECTIONS + 10)]

    def sink_for(call_id):
        async def sink(text: str) -> None:
            received.setdefault(str(call_id), []).append(text)

        return sink

    sinks = {call_id: sink_for(call_id) for call_id in call_ids}
    for call_id in call_ids:
        await live_manager.add_whisper_listener(call_id, sinks[call_id])

    assert len(live_manager.whisper_listeners) == len(call_ids)

    pings = await asyncio.gather(*(ping_through_shared_pool() for _ in range(40)), return_exceptions=True)
    assert pings == [True] * 40

    for call_id in call_ids:
        await publish_whisper(call_id, f"whisper-{call_id}")

    assert await until(lambda: sum(len(v) for v in received.values()) == len(call_ids))
    assert all(received[str(call_id)] == [f"whisper-{call_id}"] for call_id in call_ids)

    for call_id in call_ids:
        await live_manager.remove_whisper_listener(call_id, sinks[call_id])
    assert live_manager.whisper_listeners == {}
