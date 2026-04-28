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
from src.infrastructure.db import db_context
from src.infrastructure.redis import redis_context
from src.models.call import Call
from src.models.user import User
from src.schemas.call import CallResponse
from src.schemas.live_events import LiveCallStartedData, LiveCallStartedEvent, LiveTranscriptMessage
from src.security.auth import accept_websocket_with_protocol, authenticate_demo_websocket, authenticate_websocket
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
        # Starlette raises RuntimeError (not WebSocketDisconnect) when receive() is called after disconnect.
        # ``from None`` — the conversion is intentional; the original RuntimeError would just be noise.
        raise WebSocketDisconnect(code=1000) from None


async def _run_with_disconnect_detection(forward_coro, websocket: WebSocket) -> bool:
    # Both pubsub.listen() and websocket.send_json() block — without a concurrent reader,
    # a client close frame goes undetected until the next Redis event arrives (may never).
    # Returns True if forward_coro finished, raises WebSocketDisconnect if client left first.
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
        # Capture the exception object in a local so the narrowing sticks for the
        # ``raise``; two separate ``.exception()`` calls each return ``BaseException | None``
        # independently, which isn't a narrowing pyright/mypy can carry across.
        exc = forward_task.exception()
        if exc is not None:
            raise exc

    return False


@router.websocket("/ws")
async def live_monitoring_websocket(websocket: WebSocket):
    live_manager: LiveConnectionManager = websocket.app.state.live_manager

    # Authenticate the user.
    try:
        user = await authenticate_websocket(websocket)
        if not user:
            await websocket.close(code=4001, reason="Недействительный токен")
            return

        if not user.workspace_id:
            await websocket.close(code=4003, reason="User has no workspace")
            return

        workspace_id = user.workspace_id

    except Exception:
        logger.warning("WebSocket auth failed")
        await websocket.close(code=4001, reason="Authentication failed")
        return

    await accept_websocket_with_protocol(websocket)
    await live_manager.connect(websocket, workspace_id)

    try:
        # Send initial active_calls event (empty - calls will follow as call_started events).
        await websocket.send_json({"type": "active_calls", "calls": [], "timestamp": utcnow_iso()})

        # Send processing calls from DB with their messages.
        await _send_processing_calls_from_db(websocket, workspace_id)

        # Keep connection alive and handle incoming messages.
        await _websocket_message_loop(websocket, user)

    except WebSocketDisconnect:
        logger.info(f"WebSocket disconnected for user {user.id}")
    except Exception:
        logger.exception(f"WebSocket error for user {user.id}")
    finally:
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
                LiveTranscriptMessage(speaker=m.speaker.value, message=m.content).model_dump(mode="json")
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


async def _handle_subscribe_call(websocket: WebSocket, user: User, data: dict) -> None:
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
            .where(Call.id == call_uuid, Call.workspace_id == user.workspace_id)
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


async def _websocket_message_loop(websocket: WebSocket, user: User) -> None:
    while True:
        try:
            data = await websocket.receive_json()
            logger.debug(f"Received message from user {user.id}: {data}")

            msg_type = data.get("type")
            if msg_type == "ping":
                await websocket.send_json({"type": "pong", "timestamp": utcnow_iso()})
            elif msg_type == "subscribe_call":
                try:
                    await _handle_subscribe_call(websocket, user, data)
                except Exception:
                    logger.warning(f"subscribe_call failed for user {user.id}")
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
        except Exception:
            logger.debug("Error in WebSocket message loop")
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
async def listen_to_call(websocket: WebSocket, call_id: UUID):
    # Streams live PCM16 8kHz audio to the browser.
    try:
        user = await authenticate_websocket(websocket)
        if not user or not user.workspace_id:
            await websocket.close(code=4001, reason="Authentication failed")
            return
    except Exception:
        logger.warning("Listen WebSocket auth failed")
        await websocket.close(code=4001, reason="Authentication failed")
        return

    async with db_context() as db:
        result = await db.execute(select(Call).where(Call.id == call_id, Call.workspace_id == user.workspace_id))
        call = result.scalar_one_or_none()

    if not call:
        await websocket.close(code=4004, reason="Звонок не найден")
        return

    if call.status != CallStatusEnum.PROCESSING:
        await websocket.close(code=4010, reason="Call is not active")
        return

    await accept_websocket_with_protocol(websocket)

    # Subscribe to audio + live channel (live channel needed for call_ended detection).
    audio_channel = f"{LiveConnectionManager.AUDIO_CHANNEL_PREFIX}{call_id}"
    live_channel = f"{LiveConnectionManager.CHANNEL_PREFIX}ws:{user.workspace_id}"

    async with redis_context() as redis:
        pubsub = redis.pubsub()

        try:
            await pubsub.subscribe(audio_channel, live_channel)
            await websocket.send_json({"type": "listening_started", "call_id": str(call_id)})
            logger.info(f"User {user.id} started listening to call {call_id}")

            await _run_with_disconnect_detection(
                _forward_listen_events(pubsub, str(call_id), audio_channel, live_channel, websocket),
                websocket,
            )

        except WebSocketDisconnect:
            logger.info(f"Listen WebSocket disconnected for call {call_id}")
        except Exception:
            logger.exception(f"Error in listen WebSocket for call {call_id}")
        finally:
            await pubsub.unsubscribe()
            await pubsub.aclose()
            logger.info(f"User {user.id} stopped listening to call {call_id}")


async def _forward_demo_events(pubsub, call_id: str, websocket: WebSocket) -> None:
    async for message in pubsub.listen():
        if message["type"] != "message":
            continue

        try:
            event = orjson.loads(message["data"])
        except Exception:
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
async def demo_transcript(websocket: WebSocket, call_id: UUID):
    """Public read-only transcript stream for website demo calls.

    When the WebSocket disconnects before the call ends (dialog closed,
    tab closed, browser crash, etc.), the call is automatically hung up.
    Demo calls have no other viewer — the WebSocket IS the user's only
    connection, so disconnect always means "stop the call".
    """
    # 1. Authenticate demo token and verify call_id matches.
    token_call_id = authenticate_demo_websocket(websocket)
    if not token_call_id or token_call_id != call_id:
        await websocket.close(code=4001, reason="Invalid demo token")
        return

    # 2. Load the call to get workspace_id for Valkey channel subscription.
    async with db_context() as db:
        result = await db.execute(select(Call).where(Call.id == call_id))
        call = result.scalar_one_or_none()

    if not call:
        await websocket.close(code=4004, reason="Звонок не найден")
        return

    workspace_id = call.workspace_id

    # 3. Accept connection.
    await accept_websocket_with_protocol(websocket)

    # 4. Subscribe to workspace live channel and filter for this call's events.
    live_channel = f"{LiveConnectionManager.CHANNEL_PREFIX}ws:{workspace_id}"
    call_ended_naturally = False

    async with redis_context() as redis:
        pubsub = redis.pubsub()

        try:
            await pubsub.subscribe(live_channel)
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
        finally:
            await pubsub.unsubscribe()
            await pubsub.aclose()

            # If the client disconnected before the call ended, hang up the call.
            if not call_ended_naturally:
                await hangup_demo_call(call_id)

            logger.info(f"Demo transcript ended for call {call_id}")
