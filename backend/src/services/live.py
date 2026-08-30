import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from uuid import UUID

import orjson
from fastapi import WebSocket
from redis.asyncio import Redis
from redis.asyncio.client import PubSub
from sqlalchemy import select

from src.config import CONFIG
from src.enums.telephony import CallStatusEnum, PhoneNumberStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.redis import redis_context
from src.models.call import Call
from src.schemas.live_events import BaseLiveEvent, LivePhoneStatusChangedEvent

logger = logging.getLogger(__name__)

WhisperListener = Callable[[str], Awaitable[None]]


async def publish_workspace_event(workspace_id: UUID, event: BaseLiveEvent) -> None:
    # ONLY public API for publishing live events. Fire-and-forget — exceptions suppressed.
    try:
        payload = event.model_dump(mode="json")
        async with redis_context() as redis:
            channel = f"{LiveConnectionManager.CHANNEL_PREFIX}ws:{workspace_id}"
            await redis.publish(channel, orjson.dumps(payload).decode())
    except Exception as e:
        logger.warning(f"Failed to publish workspace event {event.type}: {e}")


async def publish_whisper(call_id: UUID, text: str) -> None:
    async with redis_context() as redis:
        channel = f"{LiveConnectionManager.WHISPER_CHANNEL_PREFIX}{call_id}"
        await redis.publish(channel, text)


async def publish_phone_status_changed(workspace_id: UUID, phone_id: UUID, status: PhoneNumberStatusEnum) -> None:
    await publish_workspace_event(
        workspace_id,
        LivePhoneStatusChangedEvent(phone_id=str(phone_id), status=status.value),
    )


async def hangup_demo_call(call_id: UUID) -> None:
    try:
        async with db_context() as db:
            result = await db.execute(select(Call).where(Call.id == call_id))
            call = result.scalar_one_or_none()

            if not call:
                return

            if call.status == CallStatusEnum.QUEUED:
                call.status = CallStatusEnum.CANCELLED
                await db.commit()
                logger.info(f"Demo call {call_id} cancelled (viewer disconnected)")

    except Exception as e:
        logger.warning(f"Error hanging up demo call {call_id}: {e}")


class LiveConnectionManager:
    CHANNEL_PREFIX = "alloya:live:"
    AUDIO_CHANNEL_PREFIX = "alloya:audio:"
    WHISPER_CHANNEL_PREFIX = "alloya:whisper:"
    WHISPER_DELIVERY_TIMEOUT = 10.0
    DASHBOARD_SEND_TIMEOUT = 5.0
    SUBSCRIBE_CONFIRM_TIMEOUT = 10.0

    def __init__(self):
        self._sub_redis: Redis | None = None
        self._subscriber_task: asyncio.Task | None = None
        self._subscribed = asyncio.Event()

        # workspace_id (str) -> list of WebSocket connections in this process.
        self.active_connections: dict[str, list[WebSocket]] = {}
        self.whisper_listeners: dict[str, list[WhisperListener]] = {}
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        # Eagerly create the subscriber connection before traffic; reconnection is lazy.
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
                await self._deliver_whisper(channel[len(self.WHISPER_CHANNEL_PREFIX) :], message["data"])
                continue

            try:
                data = orjson.loads(message["data"])
            except Exception as e:
                logger.warning(f"Malformed Pub/Sub message, skipping: {e}")
                continue

            # Channel format: "alloya:live:ws:{workspace_id}"
            if ":ws:" in channel:
                workspace_id = channel.split(":ws:")[-1]
                await self._deliver_to_local_connections(workspace_id, data)

    async def add_whisper_listener(self, call_id: UUID, listener: WhisperListener) -> None:
        cid = str(call_id)
        async with self._lock:
            self.whisper_listeners.setdefault(cid, []).append(listener)

    async def remove_whisper_listener(self, call_id: UUID, listener: WhisperListener) -> None:
        cid = str(call_id)
        async with self._lock:
            listeners = self.whisper_listeners.get(cid)
            if listeners is None:
                return
            if listener in listeners:
                listeners.remove(listener)
            if not listeners:
                del self.whisper_listeners[cid]

    async def _deliver_whisper(self, call_id: str, text: str) -> None:
        async with self._lock:
            listeners = list(self.whisper_listeners.get(call_id, []))

        for listener in listeners:
            try:
                async with asyncio.timeout(self.WHISPER_DELIVERY_TIMEOUT):
                    await listener(text)
            except TimeoutError:
                logger.warning(f"Whisper delivery timed out after {self.WHISPER_DELIVERY_TIMEOUT}s for call {call_id}")
            except Exception:
                logger.exception(f"Whisper delivery failed for call {call_id}")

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
        # PCM16 8kHz, base64-encoded.
        try:
            async with redis_context() as redis:
                channel = f"{self.AUDIO_CHANNEL_PREFIX}{call_id}"
                await redis.publish(channel, audio_b64)
        except Exception as e:
            # Best-effort. Fires ~50/sec — warning (not exception) avoids traceback spam if Valkey down.
            logger.warning(f"Failed to publish live audio for call {call_id}: {e}")
