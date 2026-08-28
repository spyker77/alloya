import asyncio
import contextlib
import logging
from uuid import UUID

import orjson
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.enums.live import LiveMessageTypeEnum
from src.enums.telephony import CallStatusEnum
from src.enums.websocket import WebSocketCloseEnum
from src.infrastructure.db import db_context
from src.infrastructure.redis import redis_context, subscribe_confirmed
from src.infrastructure.tenancy import bind_workspace, release_workspace
from src.models.call import Call
from src.schemas.call import CallResponse
from src.schemas.live_events import LiveCallStartedData, LiveCallStartedEvent, LiveTranscriptMessage
from src.security.auth import (
    WORKSPACE_MEMBER_ROLES,
    AuthContext,
    accept_websocket_with_protocol,
    authenticate_demo_websocket,
    authenticate_websocket,
    reject_websocket,
    still_authorized,
)
from src.services.live import LiveConnectionManager, hangup_demo_call
from src.utils.time_utils import utcnow_iso

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/live", tags=["live"])


async def _wait_for_ws_disconnect(websocket: WebSocket) -> None:
    try:
        while True:
            await websocket.receive()
    except WebSocketDisconnect:
        raise
    except RuntimeError:
        # Starlette quirk: receive() after disconnect raises RuntimeError, not WebSocketDisconnect.
        raise WebSocketDisconnect(code=1000) from None


async def _run_with_disconnect_detection(forward_coro, websocket: WebSocket) -> bool:
    # Concurrent reader is required so client close is detected without a Redis event.
    forward_task = asyncio.create_task(forward_coro)
    disconnect_task = asyncio.create_task(_wait_for_ws_disconnect(websocket))

    done, pending = await asyncio.wait([forward_task, disconnect_task], return_when=asyncio.FIRST_COMPLETED)

    for task in pending:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    # Forward task finished first → call ended naturally.
    if forward_task in done and not forward_task.cancelled() and not forward_task.exception():
        return True

    # Disconnect task finished first → re-raise for the caller.
    if disconnect_task in done and not disconnect_task.cancelled():
        disconnect_task.result()  # raises WebSocketDisconnect

    # Forward task raised a non-disconnect exception — propagate it.
    if forward_task in done:
        exc = forward_task.exception()
        if exc is not None:
            raise exc

    return False


@router.websocket("/ws")
async def live_monitoring_websocket(websocket: WebSocket) -> None:
    """Поток активных звонков рабочего пространства в реальном времени: их статусы и расшифровка по мере поступления."""
    live_manager: LiveConnectionManager = websocket.app.state.live_manager

    await accept_websocket_with_protocol(websocket)

    try:
        auth = await authenticate_websocket(websocket, WORKSPACE_MEMBER_ROLES)
    except Exception:
        logger.exception("Live WebSocket auth error")
        await reject_websocket(websocket, WebSocketCloseEnum.INTERNAL_ERROR)
        return

    if not auth:
        logger.warning("Live WebSocket auth failed")
        await reject_websocket(websocket, WebSocketCloseEnum.AUTH_FAILED)
        return

    workspace_id = auth.workspace.workspace_id
    workspace_token = bind_workspace(workspace_id)  # confines every ORM read below to this workspace
    await live_manager.connect(websocket, workspace_id)

    try:
        # Send initial active_calls event (empty - calls will follow as call_started events).
        await websocket.send_json({"type": "active_calls", "calls": [], "timestamp": utcnow_iso()})

        # Send processing calls from DB with their messages.
        await _send_processing_calls_from_db(websocket, workspace_id)

        # Keep connection alive and handle incoming messages.
        await _websocket_message_loop(websocket, auth)

    except WebSocketDisconnect:
        logger.info(f"WebSocket disconnected for user {auth.user.id}")
    except Exception:
        logger.exception(f"WebSocket error for user {auth.user.id}")
    finally:
        release_workspace(workspace_token)
        await live_manager.disconnect(websocket, workspace_id)


async def _send_processing_calls_from_db(websocket: WebSocket, workspace_id) -> None:
    async with db_context() as db:
        result = await db.execute(
            select(Call)
            .options(selectinload(Call.messages))
            .where(
                Call.workspace_id == workspace_id,
                Call.status == CallStatusEnum.PROCESSING,
            )
        )
        processing_calls = result.scalars().all()

        for call in processing_calls:
            db_messages = sorted(call.messages, key=lambda m: m.sequence)
            messages = [
                LiveTranscriptMessage(speaker=m.speaker.value, kind=m.kind, message=m.content).model_dump(mode="json")
                for m in db_messages
            ]

            event = LiveCallStartedEvent(
                call_id=str(call.id),
                data=LiveCallStartedData(
                    called_number=call.called_number,
                    outgoing_number=call.outgoing_number,
                    direction=call.direction.value,
                    assistant_id=str(call.assistant_id) if call.assistant_id else None,
                    started_at=(call.started_at or call.created_at).isoformat()
                    if (call.started_at or call.created_at)
                    else None,
                    status=call.status.value,
                    messages=messages,
                ),
            )
            await websocket.send_json(event.model_dump(mode="json"))


async def _handle_subscribe_call(websocket: WebSocket, auth: AuthContext, data: dict) -> None:
    call_id_str = data.get("call_id", "")
    snapshot_base = {
        "type": LiveMessageTypeEnum.CALL_SNAPSHOT.value,
        "call_id": call_id_str,
        "call": None,
        "found": False,
        "timestamp": utcnow_iso(),
    }

    try:
        call_uuid = UUID(call_id_str)
    except ValueError, AttributeError:
        await websocket.send_json(snapshot_base)
        return

    async with db_context() as db:
        result = await db.execute(
            select(Call)
            .options(selectinload(Call.messages))
            .where(Call.id == call_uuid, Call.workspace_id == auth.workspace.workspace_id)
        )
        call = result.scalar_one_or_none()

        if not call:
            await websocket.send_json(snapshot_base)
            return

        # Serialize while the session is still open to avoid detached-instance issues.
        call_data = CallResponse.model_validate(call).model_dump(mode="json")

    await websocket.send_json(
        {
            "type": LiveMessageTypeEnum.CALL_SNAPSHOT.value,
            "call_id": str(call_data["id"]),
            "call": call_data,
            "found": True,
            "timestamp": utcnow_iso(),
        }
    )


async def _websocket_message_loop(websocket: WebSocket, auth: AuthContext) -> None:
    while True:
        try:
            data = await websocket.receive_json()

            msg_type = data.get("type")
            if msg_type == "ping":
                if not await still_authorized(auth, WORKSPACE_MEMBER_ROLES):
                    logger.warning(f"Live WebSocket authorization revoked for user {auth.user.id}")
                    await reject_websocket(websocket, WebSocketCloseEnum.AUTH_FAILED)
                    return
                await websocket.send_json({"type": "pong", "timestamp": utcnow_iso()})
            elif msg_type == "subscribe_call":
                try:
                    await _handle_subscribe_call(websocket, auth, data)
                except Exception:
                    logger.warning(f"subscribe_call failed for user {auth.user.id}")
                    # Send error snapshot so the client doesn't hang waiting.
                    await websocket.send_json(
                        {
                            "type": LiveMessageTypeEnum.CALL_SNAPSHOT.value,
                            "call_id": data.get("call_id", ""),
                            "call": None,
                            "found": False,
                            "timestamp": utcnow_iso(),
                        }
                    )
        except WebSocketDisconnect:
            raise
        except Exception as e:
            logger.warning(f"Live monitoring WS message loop dropped for user {auth.user.id}: {e}")
            break


async def _forward_listen_events(pubsub, call_id: str, audio_channel: str, live_channel: str, websocket: WebSocket):
    async for message in pubsub.listen():
        if message["type"] != "message":
            continue

        channel = message["channel"]

        if channel == audio_channel:
            await websocket.send_json({"type": "audio", "audio": message["data"]})

        elif channel == live_channel:
            try:
                event = orjson.loads(message["data"])
                if event.get("type") == LiveMessageTypeEnum.CALL_ENDED and event.get("call_id") == call_id:
                    await websocket.send_json({"type": LiveMessageTypeEnum.CALL_ENDED})
                    return  # call ended naturally
            except Exception:
                pass


@router.websocket("/ws/listen/{call_id}")
async def listen_to_call(websocket: WebSocket, call_id: UUID) -> None:
    """Транслирует звук активного звонка в браузер для прослушивания в реальном времени."""
    await accept_websocket_with_protocol(websocket)

    try:
        auth = await authenticate_websocket(websocket, WORKSPACE_MEMBER_ROLES)
    except Exception:
        logger.exception("Listen WebSocket auth error")
        await reject_websocket(websocket, WebSocketCloseEnum.INTERNAL_ERROR)
        return

    if not auth:
        logger.warning("Listen WebSocket auth failed")
        await reject_websocket(websocket, WebSocketCloseEnum.AUTH_FAILED)
        return

    workspace_id = auth.workspace.workspace_id

    async with db_context() as db:
        result = await db.execute(select(Call).where(Call.id == call_id, Call.workspace_id == workspace_id))
        call = result.scalar_one_or_none()

    if not call:
        await reject_websocket(websocket, WebSocketCloseEnum.NOT_FOUND)
        return

    if call.status != CallStatusEnum.PROCESSING:
        await reject_websocket(websocket, WebSocketCloseEnum.CALL_NOT_ACTIVE)
        return

    workspace_token = bind_workspace(workspace_id)

    # Subscribe to audio + live channel (live channel needed for call_ended detection).
    audio_channel = f"{LiveConnectionManager.AUDIO_CHANNEL_PREFIX}{call_id}"
    live_channel = f"{LiveConnectionManager.CHANNEL_PREFIX}ws:{workspace_id}"

    async with redis_context() as redis:
        pubsub = redis.pubsub()

        try:
            if not await subscribe_confirmed(pubsub, audio_channel, live_channel):
                await reject_websocket(websocket, WebSocketCloseEnum.STREAM_UNAVAILABLE)
                return
            await websocket.send_json({"type": "listening_started", "call_id": str(call_id)})
            logger.info(f"User {auth.user.id} started listening to call {call_id}")

            await _run_with_disconnect_detection(
                _forward_listen_events(pubsub, str(call_id), audio_channel, live_channel, websocket),
                websocket,
            )

        except WebSocketDisconnect:
            logger.info(f"Listen WebSocket disconnected for call {call_id}")
        except Exception:
            logger.exception(f"Error in listen WebSocket for call {call_id}")
        finally:
            release_workspace(workspace_token)
            await pubsub.unsubscribe()
            await pubsub.aclose()
            logger.info(f"User {auth.user.id} stopped listening to call {call_id}")


async def _forward_demo_events(pubsub, call_id: str, websocket: WebSocket) -> None:
    async for message in pubsub.listen():
        if message["type"] != "message":
            continue

        try:
            event = orjson.loads(message["data"])
        except Exception as e:
            logger.warning(f"Malformed pubsub event on demo channel: {e}")
            continue

        if event.get("call_id") != call_id:
            continue

        event_type = event.get("type")

        if event_type == LiveMessageTypeEnum.TRANSCRIPT_UPDATE:
            await websocket.send_json(event)
        elif event_type == LiveMessageTypeEnum.CALL_ENDED:
            await websocket.send_json(event)
            return  # call ended naturally


@router.websocket("/ws/demo/{call_id}")
async def demo_transcript(websocket: WebSocket, call_id: UUID) -> None:
    """Транслирует расшифровку демо-звонка в реальном времени. Закрытие до дозвона отменяет звонок."""
    # Disconnect only cancels a QUEUED call; a live call keeps running (mobile backgrounds the page on answer).
    await accept_websocket_with_protocol(websocket)

    token_call_id = authenticate_demo_websocket(websocket)
    if not token_call_id or token_call_id != call_id:
        await reject_websocket(websocket, WebSocketCloseEnum.AUTH_FAILED)
        return

    # 2. Load the call to get workspace_id for Valkey channel subscription.
    async with db_context() as db:
        result = await db.execute(select(Call).where(Call.id == call_id))
        call = result.scalar_one_or_none()

    if not call:
        await reject_websocket(websocket, WebSocketCloseEnum.NOT_FOUND)
        return

    workspace_id = call.workspace_id

    # 4. Subscribe to workspace live channel and filter for this call's events.
    live_channel = f"{LiveConnectionManager.CHANNEL_PREFIX}ws:{workspace_id}"
    call_ended_naturally = False

    async with redis_context() as redis:
        pubsub = redis.pubsub()

        try:
            if not await subscribe_confirmed(pubsub, live_channel):
                await reject_websocket(websocket, WebSocketCloseEnum.STREAM_UNAVAILABLE)
                return
            await websocket.send_json({"type": "demo_connected", "call_id": str(call_id)})
            logger.info(f"Demo transcript started for call {call_id}")

            call_ended_naturally = await _run_with_disconnect_detection(
                _forward_demo_events(pubsub, str(call_id), websocket),
                websocket,
            )

        except WebSocketDisconnect:
            logger.info(f"Demo transcript WebSocket disconnected for call {call_id}")
        except Exception:
            logger.exception(f"Error in demo transcript WebSocket for call {call_id}")
            with contextlib.suppress(Exception):
                await reject_websocket(websocket, WebSocketCloseEnum.INTERNAL_ERROR)
        finally:
            await pubsub.unsubscribe()
            await pubsub.aclose()

            # If the client disconnected before the call ended, hang up the call.
            if not call_ended_naturally:
                await hangup_demo_call(call_id)

            logger.info(f"Demo transcript ended for call {call_id}")
