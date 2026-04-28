import asyncio
import logging
from contextlib import suppress
from uuid import UUID

import orjson
from fastapi import WebSocket
from redis.asyncio import Redis
from redis.asyncio.client import PubSub
from sqlalchemy import select

from src.config import CONFIG
from src.enums.telephony import CallStatusEnum, EndCallReasonEnum, PhoneNumberStatusEnum, TwilioCallStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.redis import redis_context
from src.infrastructure.twilio import get_twilio_client
from src.models.call import Call
from src.schemas.live_events import BaseLiveEvent, LivePhoneStatusChangedEvent
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


async def publish_workspace_event(workspace_id: UUID, event: BaseLiveEvent) -> None:
    # ONLY public API for publishing live events. Fire-and-forget — exceptions suppressed.
    try:
        payload = event.model_dump(mode="json")
        async with redis_context() as redis:
            channel = f"{LiveConnectionManager.CHANNEL_PREFIX}ws:{workspace_id}"
            await redis.publish(channel, orjson.dumps(payload).decode())
    except Exception as e:
        logger.warning(f"Failed to publish workspace event {event.type}: {e}")


async def publish_phone_status_changed(workspace_id: UUID, phone_id: UUID, status: PhoneNumberStatusEnum) -> None:
    await publish_workspace_event(
        workspace_id,
        LivePhoneStatusChangedEvent(phone_id=str(phone_id), status=status.value),
    )


async def hangup_demo_call(call_id: UUID) -> None:
    # Best-effort: terminates demo call when viewer disconnects.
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

            elif call.status == CallStatusEnum.PROCESSING and call.call_sid:
                try:
                    client = get_twilio_client()
                    await client.calls(call.call_sid).update_async(status=TwilioCallStatusEnum.COMPLETED)
                except Exception as e:
                    logger.warning(f"Failed to terminate Twilio call for demo {call_id}: {e}")

                call.status = CallStatusEnum.COMPLETED
                call.ended_at = utcnow()
                call.end_call_reason = EndCallReasonEnum.USER_HANGUP
                await db.commit()
                logger.info(f"Demo call {call_id} hung up (viewer disconnected)")

    except Exception as e:
        logger.warning(f"Error hanging up demo call {call_id}: {e}")


class LiveConnectionManager:
    # Tracks per-process WebSocket connections; relays Pub/Sub events.
    # For outbound workspace-event broadcast use module-level publish_workspace_event.

    CHANNEL_PREFIX = "alloya:live:"
    AUDIO_CHANNEL_PREFIX = "alloya:audio:"
    WHISPER_CHANNEL_PREFIX = "alloya:whisper:"

    def __init__(self):
        self._sub_redis: Redis | None = None
        self._subscriber_task: asyncio.Task | None = None

        # workspace_id (str) -> list of WebSocket connections in this process.
        self.active_connections: dict[str, list[WebSocket]] = {}
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        # Eagerly create the subscriber connection before traffic; reconnection is lazy.
        self._sub_redis = Redis.from_url(CONFIG.REDIS_URL, decode_responses=True)
        await self._sub_redis.ping()
        self._subscriber_task = asyncio.create_task(self._subscriber_loop())
        logger.info("Started Valkey Pub/Sub subscriber for live updates")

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
                    await pubsub.psubscribe(f"{self.CHANNEL_PREFIX}*")
                    await self._listen(pubsub)
                finally:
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

            try:
                channel = message["channel"]
                data = orjson.loads(message["data"])
            except Exception as e:
                logger.warning(f"Malformed Pub/Sub message, skipping: {e}")
                continue

            # Channel format: "alloya:live:ws:{workspace_id}"
            if ":ws:" in channel:
                workspace_id = channel.split(":ws:")[-1]
                await self._deliver_to_local_connections(workspace_id, data)

    async def _deliver_to_local_connections(self, workspace_id: str, message: dict) -> None:
        async with self._lock:
            connections = self.active_connections.get(workspace_id, [])
            dead_connections = []

            for connection in connections:
                try:
                    await connection.send_json(message)
                except Exception as e:
                    logger.debug(f"Failed to send to connection: {e}")
                    dead_connections.append(connection)

            for dead in dead_connections:
                if dead in self.active_connections.get(workspace_id, []):
                    self.active_connections[workspace_id].remove(dead)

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

    async def publish_whisper(self, call_id: UUID, text: str) -> None:
        try:
            async with redis_context() as redis:
                channel = f"{self.WHISPER_CHANNEL_PREFIX}{call_id}"
                await redis.publish(channel, text)
        except Exception:
            # Low-frequency (per utterance), so a full traceback is fine here.
            logger.exception(f"Failed to publish live whisper for call {call_id}")
