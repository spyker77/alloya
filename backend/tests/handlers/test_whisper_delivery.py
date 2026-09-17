import asyncio
import inspect
from unittest.mock import AsyncMock
from uuid import uuid4

import orjson
import pytest
from sqlalchemy import select

from src.enums.live import WhisperDeliveryStatusEnum
from src.enums.telephony import CallStatusEnum
from src.handlers.call_helpers.control_plane import WHISPER_PREFIX
from src.infrastructure.db import db_context
from src.infrastructure.redis import REDIS_POOL_MAX_CONNECTIONS, redis_context
from src.models.message import Message
from src.schemas.live_events import LiveWhisperRequest
from src.services.live import LiveConnectionManager, publish_whisper

from ._factories import make_call_handler


async def until(predicate, timeout: float = 20.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        outcome = predicate()
        if inspect.isawaitable(outcome):
            outcome = await outcome
        if outcome or loop.time() >= deadline:
            return bool(outcome)
        await asyncio.sleep(0.02)


def client_fields(line: str) -> dict[str, str]:
    return dict(part.split("=", 1) for part in line.split() if "=" in part)


async def kill_own_pubsub_clients() -> int:
    killed = 0
    async with redis_context() as redis:
        database = client_fields(await redis.execute_command("CLIENT", "INFO"))["db"]
        listing = await redis.execute_command("CLIENT", "LIST", "TYPE", "pubsub")
        for line in listing.splitlines():
            client = client_fields(line)
            if client["db"] == database:
                killed += await redis.execute_command("CLIENT", "KILL", "ID", client["id"])
    return killed


@pytest.fixture
def brief_whisper_deadline(monkeypatch):
    monkeypatch.setattr(LiveConnectionManager, "WHISPER_DELIVERY_TIMEOUT", 0.2)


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


async def _stored_count(call_id) -> bool:
    return bool(await stored_messages(call_id))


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

    receipt = await publish_whisper(
        call_a.id,
        call_a.workspace_id,
        LiveWhisperRequest(request_id=uuid4(), text="Предложи скидку"),
    )
    assert receipt.status is WhisperDeliveryStatusEnum.DELIVERED

    assert await until(lambda: bool(handler_a.state.messages))
    assert await until(lambda: _stored_count(call_a.id))

    assert await stored_messages(call_a.id) == ["Предложи скидку"]
    assert await injected_texts(handler_a) == [f"{WHISPER_PREFIX} Предложи скидку"]

    assert await stored_messages(call_b.id) == []
    assert await injected_texts(handler_b) == []
    assert handler_b.state.messages == []


async def test_whisper_stops_when_the_call_ends(live_manager, create_call, brief_whisper_deadline):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    handler = whisper_handler(call)
    handler.live_manager = live_manager

    async with handler._call_resources():
        await handler.register_whisper_listener()
        assert str(call.id) in live_manager.whisper_listeners

    assert str(call.id) not in live_manager.whisper_listeners

    receipt = await publish_whisper(
        call.id,
        call.workspace_id,
        LiveWhisperRequest(request_id=uuid4(), text="Слишком поздно"),
    )
    assert receipt.status is not WhisperDeliveryStatusEnum.DELIVERED
    await asyncio.sleep(0.3)

    assert await stored_messages(call.id) == []
    assert await injected_texts(handler) == []


async def test_whisper_stops_when_the_call_enters_monitor_mode(live_manager, create_call, brief_whisper_deadline):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    handler = whisper_handler(call)
    handler.live_manager = live_manager
    await handler.register_whisper_listener()

    await handler.enter_monitor_mode("+79995556677")

    assert str(call.id) not in live_manager.whisper_listeners

    receipt = await publish_whisper(
        call.id,
        call.workspace_id,
        LiveWhisperRequest(request_id=uuid4(), text="Оператор уже говорит"),
    )
    assert receipt.status is not WhisperDeliveryStatusEnum.DELIVERED
    await asyncio.sleep(0.3)

    assert await stored_messages(call.id) == []


async def test_whisper_delivery_resumes_after_valkey_drops_the_subscriber(
    live_manager,
    create_call,
    brief_whisper_deadline,
):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    handler = whisper_handler(call)
    handler.live_manager = live_manager
    await handler.register_whisper_listener()

    before = await publish_whisper(call.id, call.workspace_id, LiveWhisperRequest(request_id=uuid4(), text="До обрыва"))
    assert before.status is WhisperDeliveryStatusEnum.DELIVERED
    assert await until(lambda: len(handler.state.messages) == 1)

    killed = await kill_own_pubsub_clients()
    assert killed >= 1

    assert await until(lambda: live_manager._sub_redis is None, timeout=5.0)

    request = LiveWhisperRequest(request_id=uuid4(), text="После обрыва")

    async def whisper_lands() -> bool:
        receipt = await publish_whisper(call.id, call.workspace_id, request)
        return receipt.status is WhisperDeliveryStatusEnum.DELIVERED

    resumed = False
    for _ in range(30):
        if await whisper_lands():
            resumed = True
            break
    assert resumed
    assert len(handler.state.messages) == 2
    assert await stored_messages(call.id) == ["До обрыва", "После обрыва"]


async def test_a_stuck_listener_does_not_deafen_the_other_calls(live_manager, brief_whisper_deadline):
    stuck_entered = asyncio.Event()
    stuck_id, healthy_id = uuid4(), uuid4()
    workspace_id = uuid4()
    healthy_received: list[str] = []

    async def stuck(text: str) -> WhisperDeliveryStatusEnum:
        stuck_entered.set()
        await asyncio.Event().wait()

    async def healthy(text: str) -> WhisperDeliveryStatusEnum:
        healthy_received.append(text)
        return WhisperDeliveryStatusEnum.DELIVERED

    await live_manager.add_whisper_listener(stuck_id, stuck, lambda: True, workspace_id)
    await live_manager.add_whisper_listener(healthy_id, healthy, lambda: True, workspace_id)

    pending = asyncio.create_task(
        publish_whisper(
            stuck_id,
            workspace_id,
            LiveWhisperRequest(request_id=uuid4(), text="зависнет"),
        ),
    )
    try:
        await asyncio.wait_for(stuck_entered.wait(), timeout=5.0)
        receipt = await publish_whisper(
            healthy_id,
            workspace_id,
            LiveWhisperRequest(request_id=uuid4(), text="должно дойти"),
        )
        assert receipt.status is WhisperDeliveryStatusEnum.DELIVERED
        assert healthy_received == ["должно дойти"]
    finally:
        stuck_receipt = await pending
    assert stuck_receipt.status is WhisperDeliveryStatusEnum.TIMEOUT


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
    workspace_id = uuid4()
    call_ids = [uuid4() for _ in range(REDIS_POOL_MAX_CONNECTIONS + 10)]

    def sink_for(call_id):
        async def sink(text: str) -> WhisperDeliveryStatusEnum:
            received.setdefault(str(call_id), []).append(text)
            return WhisperDeliveryStatusEnum.DELIVERED

        return sink

    sinks = {call_id: sink_for(call_id) for call_id in call_ids}
    for call_id in call_ids:
        await live_manager.add_whisper_listener(call_id, sinks[call_id], lambda: True, workspace_id)

    assert len(live_manager.whisper_listeners) == len(call_ids)

    for _ in range(3):
        assert await ping_through_shared_pool() is True

    for call_id in call_ids:
        receipt = await publish_whisper(
            call_id,
            workspace_id,
            LiveWhisperRequest(request_id=uuid4(), text=f"whisper-{call_id}"),
        )
        assert receipt.status is WhisperDeliveryStatusEnum.DELIVERED

    assert await until(lambda: sum(len(v) for v in received.values()) == len(call_ids), timeout=30.0)
    assert all(received[str(call_id)] == [f"whisper-{call_id}"] for call_id in call_ids)

    for call_id in call_ids:
        await live_manager.remove_whisper_listener(call_id, sinks[call_id])
    assert live_manager.whisper_listeners == {}


async def test_start_does_not_return_before_the_subscription_can_receive():
    manager = LiveConnectionManager()

    await manager.start()
    subscribed_the_instant_start_returned = manager.subscribed

    try:
        assert subscribed_the_instant_start_returned
    finally:
        await manager.stop()


async def test_a_dropped_subscription_stops_claiming_to_be_subscribed():
    manager = LiveConnectionManager()
    await manager.start()
    try:
        assert manager.subscribed
        manager._subscriber_task.cancel()
        assert await until(lambda: not manager.subscribed)
    finally:
        await manager.stop()
