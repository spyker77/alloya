import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from time import monotonic
from uuid import UUID, uuid4

import orjson
from fastapi import WebSocket
from redis.asyncio import Redis
from redis.asyncio.client import PubSub

from src.config import CONFIG
from src.enums.live import WhisperDeliveryStatusEnum
from src.enums.telephony import PhoneNumberStatusEnum
from src.infrastructure.redis import redis_context, subscribe_confirmed
from src.schemas.live_events import (
    BaseLiveEvent,
    LivePhoneStatusChangedEvent,
    LiveWhisperAvailabilityEvent,
    LiveWhisperRequest,
    LiveWhisperResponse,
    WhisperCommand,
    WhisperReply,
)

logger = logging.getLogger(__name__)

WhisperListener = Callable[[str], Awaitable[WhisperDeliveryStatusEnum]]
WhisperAvailability = Callable[[], bool]
WHISPER_RECEIPT_TTL = 300.0
WHISPER_RECEIPT_LIMIT = 512
MAX_PENDING_WHISPER_REQUESTS = 128


@dataclass
class WhisperReceipt:
    text: str
    result: asyncio.Future[WhisperDeliveryStatusEnum]
    expires_at: float


async def publish_workspace_event(workspace_id: UUID, event: BaseLiveEvent) -> None:
    try:
        payload = event.model_dump(mode="json")
        async with redis_context() as redis:
            channel = f"{LiveConnectionManager.CHANNEL_PREFIX}ws:{workspace_id}"
            await redis.publish(channel, orjson.dumps(payload).decode())
    except Exception as e:
        logger.warning(f"Failed to publish workspace event {event.type}: {e}")


async def _whisper_request(call_id: UUID, command: WhisperCommand) -> WhisperReply:
    fallback = WhisperReply(request_id=command.request_id, available=False, status=WhisperDeliveryStatusEnum.TIMEOUT)
    try:
        async with asyncio.timeout(LiveConnectionManager.WHISPER_DELIVERY_TIMEOUT + 2), redis_context() as redis:
            reply_channel = f"{LiveConnectionManager.WHISPER_REPLY_PREFIX}{call_id}:{command.request_id}"
            async with redis.pubsub() as pubsub:
                if not await subscribe_confirmed(pubsub, reply_channel):
                    return fallback
                await redis.publish(
                    f"{LiveConnectionManager.WHISPER_CHANNEL_PREFIX}{call_id}",
                    command.model_dump_json(),
                )
                async for message in pubsub.listen():
                    if message["type"] != "message":
                        continue
                    reply = WhisperReply.model_validate_json(message["data"])
                    if reply.request_id == command.request_id:
                        return reply
    except TimeoutError:
        return fallback
    except Exception:
        logger.exception(f"Whisper request failed for call {call_id}")
        return fallback.model_copy(update={"status": WhisperDeliveryStatusEnum.FAILED})
    return fallback


async def publish_whisper(call_id: UUID, workspace_id: UUID, request: LiveWhisperRequest) -> LiveWhisperResponse:
    reply = await _whisper_request(
        call_id,
        WhisperCommand(
            request_id=request.request_id,
            workspace_id=workspace_id,
            text=request.text,
        ),
    )
    return LiveWhisperResponse(request_id=request.request_id, status=reply.status or WhisperDeliveryStatusEnum.FAILED)


async def get_whisper_availability(call_id: UUID, workspace_id: UUID) -> bool:
    reply = await _whisper_request(call_id, WhisperCommand(request_id=uuid4(), workspace_id=workspace_id, text=None))
    return reply.available


async def publish_whisper_availability(workspace_id: UUID, call_id: UUID, available: bool) -> None:
    await publish_workspace_event(workspace_id, LiveWhisperAvailabilityEvent(call_id=str(call_id), available=available))


async def publish_phone_status_changed(workspace_id: UUID, phone_id: UUID, status: PhoneNumberStatusEnum) -> None:
    await publish_workspace_event(
        workspace_id,
        LivePhoneStatusChangedEvent(phone_id=str(phone_id), status=status.value),
    )


class LiveConnectionManager:
    CHANNEL_PREFIX = "alloya:live:"
    AUDIO_CHANNEL_PREFIX = "alloya:audio:"
    WHISPER_CHANNEL_PREFIX = "alloya:whisper:"
    WHISPER_REPLY_PREFIX = "alloya:whisper-reply:"
    WHISPER_DELIVERY_TIMEOUT = 10.0
    DASHBOARD_SEND_TIMEOUT = 5.0
    SUBSCRIBE_CONFIRM_TIMEOUT = 10.0

    def __init__(self):
        self._sub_redis: Redis | None = None
        self._subscriber_task: asyncio.Task | None = None
        self._subscribed = asyncio.Event()

        self.active_connections: dict[str, list[WebSocket]] = {}
        self.whisper_listeners: dict[str, list[tuple[WhisperListener, WhisperAvailability, UUID]]] = {}
        self._whisper_receipts: dict[tuple[str, UUID, UUID], WhisperReceipt] = {}
        self._whisper_tasks: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        self._sub_redis = Redis.from_url(CONFIG.REDIS_URL, decode_responses=True)

        try:
            await self._sub_redis.ping()
        except Exception as e:
            logger.warning(f"Initial Valkey ping failed ({e}); subscriber will reconnect lazily")

        self._subscriber_task = asyncio.create_task(self._subscriber_loop())
        if await self.wait_until_subscribed(self.SUBSCRIBE_CONFIRM_TIMEOUT):
            logger.info("Started Valkey Pub/Sub subscriber for live updates")
        else:
            logger.warning(
                f"Pub/Sub subscription unconfirmed after {self.SUBSCRIBE_CONFIRM_TIMEOUT}s — "
                f"messages published before it lands are dropped, the subscriber keeps retrying"
            )

    async def wait_until_subscribed(self, timeout: float) -> bool:
        try:
            async with asyncio.timeout(timeout):
                await self._subscribed.wait()
        except TimeoutError:
            return False
        return True

    @property
    def subscribed(self) -> bool:
        return self._subscribed.is_set()

    async def stop(self) -> None:
        if self._subscriber_task:
            self._subscriber_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._subscriber_task

        tasks = list(self._whisper_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._close_sub_redis()
        logger.info("LiveConnectionManager stopped")

    async def _close_sub_redis(self) -> None:
        redis, self._sub_redis = self._sub_redis, None
        if redis:
            with suppress(Exception):
                await redis.aclose()

    async def _subscriber_loop(self) -> None:
        backoff = 1.0
        max_backoff = 30.0

        while True:
            try:
                if not self._sub_redis:
                    self._sub_redis = Redis.from_url(CONFIG.REDIS_URL, decode_responses=True)
                    await self._sub_redis.ping()
                    logger.info("Subscriber connected to Valkey")

                pubsub = self._sub_redis.pubsub()
                try:
                    await pubsub.psubscribe(f"{self.CHANNEL_PREFIX}*", f"{self.WHISPER_CHANNEL_PREFIX}*")
                    self._subscribed.set()
                    await self._listen(pubsub)
                finally:
                    self._subscribed.clear()
                    with suppress(Exception):
                        await pubsub.aclose()
            except asyncio.CancelledError:
                return
            except Exception as e:
                logger.warning(f"Pub/Sub subscriber disconnected: {e}, reconnecting in {backoff:.0f}s")
                await self._close_sub_redis()
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, max_backoff)
            else:
                backoff = 1.0

    async def _listen(self, pubsub: PubSub) -> None:
        async for message in pubsub.listen():
            if message["type"] != "pmessage":
                continue

            channel = message["channel"]

            if channel.startswith(self.WHISPER_CHANNEL_PREFIX):
                if len(self._whisper_tasks) >= MAX_PENDING_WHISPER_REQUESTS:
                    continue
                call_id = channel[len(self.WHISPER_CHANNEL_PREFIX) :]
                if call_id not in self.whisper_listeners and not any(
                    key[0] == call_id for key in self._whisper_receipts
                ):
                    continue
                task = asyncio.create_task(self._serve_whisper(call_id, message["data"]))
                self._whisper_tasks.add(task)
                task.add_done_callback(self._whisper_tasks.discard)
                continue

            try:
                data = orjson.loads(message["data"])
            except Exception as e:
                logger.warning(f"Malformed Pub/Sub message, skipping: {e}")
                continue

            if ":ws:" in channel:
                workspace_id = channel.split(":ws:")[-1]
                await self._deliver_to_local_connections(workspace_id, data)

    async def add_whisper_listener(
        self,
        call_id: UUID,
        listener: WhisperListener,
        available: WhisperAvailability,
        workspace_id: UUID,
    ) -> None:
        cid = str(call_id)
        async with self._lock:
            self.whisper_listeners.setdefault(cid, []).append((listener, available, workspace_id))

    async def remove_whisper_listener(self, call_id: UUID, listener: WhisperListener) -> None:
        cid = str(call_id)
        async with self._lock:
            listeners = self.whisper_listeners.get(cid)
            if listeners is None:
                return
            listeners[:] = [entry for entry in listeners if entry[0] != listener]
            if not listeners:
                del self.whisper_listeners[cid]

    async def _serve_whisper(self, call_id: str, payload: str) -> None:
        try:
            command = WhisperCommand.model_validate_json(payload)
            reply = await self._deliver_whisper(call_id, command)
            if reply is not None:
                async with redis_context() as redis:
                    await redis.publish(
                        f"{self.WHISPER_REPLY_PREFIX}{call_id}:{command.request_id}", reply.model_dump_json()
                    )
        except Exception:
            logger.exception(f"Whisper command failed for call {call_id}")

    async def _deliver_whisper(self, call_id: str, command: WhisperCommand) -> WhisperReply | None:
        key = (call_id, command.workspace_id, command.request_id)
        async with self._lock:
            listeners = list(self.whisper_listeners.get(call_id, []))
            if any(owner != command.workspace_id for _, _, owner in listeners):
                return WhisperReply(
                    request_id=command.request_id,
                    available=False,
                    status=WhisperDeliveryStatusEnum.UNAVAILABLE,
                )
            now = monotonic()
            self._whisper_receipts = {
                k: receipt
                for k, receipt in self._whisper_receipts.items()
                if not receipt.result.done() or receipt.expires_at > now
            }
            receipt = self._whisper_receipts.get(key)
            if not listeners and receipt is None:
                return None
            available = len(listeners) == 1 and listeners[0][1]()
            reply = WhisperReply(request_id=command.request_id, available=available)
            if command.text is None:
                return reply
            if receipt is not None:
                if receipt.text != command.text:
                    return reply.model_copy(update={"status": WhisperDeliveryStatusEnum.FAILED})
                owns_delivery = False
            else:
                if len(self._whisper_receipts) >= WHISPER_RECEIPT_LIMIT:
                    return reply.model_copy(update={"status": WhisperDeliveryStatusEnum.UNAVAILABLE})
                receipt = WhisperReceipt(command.text, asyncio.get_running_loop().create_future(), now)
                self._whisper_receipts[key] = receipt
                owns_delivery = True

        if owns_delivery:
            status = WhisperDeliveryStatusEnum.UNAVAILABLE
            try:
                if available:
                    async with asyncio.timeout(self.WHISPER_DELIVERY_TIMEOUT):
                        status = WhisperDeliveryStatusEnum(await listeners[0][0](command.text))
            except TimeoutError:
                status = WhisperDeliveryStatusEnum.TIMEOUT
            except asyncio.CancelledError:
                receipt.result.set_result(WhisperDeliveryStatusEnum.TIMEOUT)
                receipt.expires_at = monotonic() + WHISPER_RECEIPT_TTL
                raise
            except Exception:
                logger.exception(f"Whisper delivery failed for call {call_id}")
                status = WhisperDeliveryStatusEnum.FAILED
            receipt.result.set_result(status)
            receipt.expires_at = monotonic() + WHISPER_RECEIPT_TTL
        status = await asyncio.shield(receipt.result)
        return reply.model_copy(update={"status": status})

    async def _deliver_to_local_connections(self, workspace_id: str, message: dict) -> None:
        async with self._lock:
            connections = list(self.active_connections.get(workspace_id, []))

        dead_connections = []
        for connection in connections:
            try:
                async with asyncio.timeout(self.DASHBOARD_SEND_TIMEOUT):
                    await connection.send_json(message)
            except TimeoutError:
                logger.warning(f"Dashboard send timed out after {self.DASHBOARD_SEND_TIMEOUT}s; dropping connection")
                dead_connections.append(connection)
                with contextlib.suppress(Exception):
                    await connection.close()
            except Exception:
                dead_connections.append(connection)

        if not dead_connections:
            return
        async with self._lock:
            live = self.active_connections.get(workspace_id, [])
            for dead in dead_connections:
                if dead in live:
                    live.remove(dead)

    async def connect(self, websocket: WebSocket, workspace_id: UUID) -> None:
        wid = str(workspace_id)
        async with self._lock:
            if wid not in self.active_connections:
                self.active_connections[wid] = []
            self.active_connections[wid].append(websocket)
        logger.info(f"Live monitoring WebSocket connected for workspace {wid}")

    async def disconnect(self, websocket: WebSocket, workspace_id: UUID) -> None:
        wid = str(workspace_id)
        async with self._lock:
            if wid in self.active_connections:
                if websocket in self.active_connections[wid]:
                    self.active_connections[wid].remove(websocket)
                if not self.active_connections[wid]:
                    del self.active_connections[wid]
        logger.info(f"Live monitoring WebSocket disconnected for workspace {wid}")

    async def publish_audio(self, call_id: UUID, audio_b64: str) -> None:
        try:
            async with redis_context() as redis:
                channel = f"{self.AUDIO_CHANNEL_PREFIX}{call_id}"
                await redis.publish(channel, audio_b64)
        except Exception as e:
            logger.warning(f"Failed to publish live audio for call {call_id}: {e}")
