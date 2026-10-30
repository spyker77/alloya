import asyncio
import logging
from uuid import UUID

import orjson
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from src.enums.common import WorkspaceRoleEnum
from src.enums.live import LiveMessageTypeEnum
from src.enums.telephony import CallStatusEnum
from src.enums.websocket import WebSocketCloseEnum
from src.infrastructure.db import db_context
from src.infrastructure.redis import redis_context, subscribe_confirmed
from src.infrastructure.tenancy import bind_workspace, release_workspace
from src.models.call import Call
from src.schemas.call import CallResponse
from src.schemas.live_events import (
    LiveActiveCallsEvent,
    LiveCallSnapshotEvent,
    LiveCallStartedData,
    LiveCallStartedEvent,
    LivePongEvent,
)
from src.security.auth import (
    AuthContext,
    accept_websocket_with_protocol,
    authenticate_websocket,
    reject_websocket,
    still_authorized,
)
from src.services.call import CallService
from src.services.call_session import CallSessionService
from src.services.live import LiveConnectionManager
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
        raise WebSocketDisconnect(code=1000) from None


async def _run_with_disconnect_detection(forward_coro, websocket: WebSocket) -> bool:
    forward_task = asyncio.create_task(forward_coro)
    disconnect_task = asyncio.create_task(_wait_for_ws_disconnect(websocket))

    try:
        done, _ = await asyncio.wait([forward_task, disconnect_task], return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (forward_task, disconnect_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(forward_task, disconnect_task, return_exceptions=True)

    if forward_task in done and not forward_task.cancelled() and not forward_task.exception():
        return True

    if disconnect_task in done and not disconnect_task.cancelled():
        disconnect_task.result()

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
        auth = await authenticate_websocket(websocket, WorkspaceRoleEnum.VIEWER)
    except Exception:
        logger.exception("Live WebSocket auth error")
        await reject_websocket(websocket, WebSocketCloseEnum.INTERNAL_ERROR)
        return

    if not auth:
        logger.warning("Live WebSocket auth failed")
        await reject_websocket(websocket, WebSocketCloseEnum.AUTH_FAILED)
        return

    workspace_id = auth.workspace.workspace_id
    workspace_token = bind_workspace(workspace_id)
    await live_manager.connect(websocket, workspace_id)

    try:
        await websocket.send_json(LiveActiveCallsEvent().model_dump(mode="json"))

        await _send_processing_calls_from_db(websocket, workspace_id)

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
        calls = await CallSessionService(db).get_all_active_sessions_with_call_data(workspace_id)

    for call in calls:
        event = LiveCallStartedEvent(
            call_id=call["call_id"],
            data=LiveCallStartedData.model_validate(call | {"status": CallStatusEnum.PROCESSING}),
        )
        await websocket.send_json(event.model_dump(mode="json"))


async def _handle_subscribe_call(websocket: WebSocket, auth: AuthContext, data: dict) -> None:
    call_id_str = data.get("call_id", "")
    not_found = LiveCallSnapshotEvent(call_id=str(call_id_str), call=None, found=False).model_dump(mode="json")

    try:
        call_uuid = UUID(call_id_str)
    except ValueError, AttributeError:
        await websocket.send_json(not_found)
        return

    async with db_context() as db:
        call = await CallService(db).get_call_for_workspace(call_uuid, auth.workspace.workspace_id)

        if not call:
            await websocket.send_json(not_found)
            return

        snapshot = LiveCallSnapshotEvent(call_id=str(call.id), call=CallResponse.model_validate(call), found=True)

    await websocket.send_json(snapshot.model_dump(mode="json"))


async def _websocket_message_loop(websocket: WebSocket, auth: AuthContext) -> None:
    while True:
        try:
            data = await websocket.receive_json()

            msg_type = data.get("type")
            if msg_type == "ping":
                if not await still_authorized(auth, WorkspaceRoleEnum.VIEWER):
                    logger.warning(f"Live WebSocket authorization revoked for user {auth.user.id}")
                    await reject_websocket(websocket, WebSocketCloseEnum.AUTH_FAILED)
                    return
                await websocket.send_json(LivePongEvent().model_dump(mode="json"))
            elif msg_type == "subscribe_call":
                try:
                    await _handle_subscribe_call(websocket, auth, data)
                except Exception:
                    logger.warning(f"subscribe_call failed for user {auth.user.id}")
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
                    return
            except Exception:
                pass


@router.websocket("/ws/listen/{call_id}")
async def listen_to_call(websocket: WebSocket, call_id: UUID) -> None:
    """Транслирует звук активного звонка в браузер для прослушивания в реальном времени."""
    await accept_websocket_with_protocol(websocket)

    try:
        auth = await authenticate_websocket(websocket, WorkspaceRoleEnum.VIEWER)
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
