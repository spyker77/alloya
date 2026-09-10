import asyncio
import contextlib
import logging
from typing import Annotated
from uuid import UUID

import orjson
from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.enums.common import WorkspaceRoleEnum
from src.enums.live import LiveMessageTypeEnum
from src.enums.telephony import CALL_TERMINAL_STATUSES, CallStatusEnum, MessageKindEnum, SpeakerEnum
from src.enums.websocket import WebSocketCloseEnum
from src.infrastructure.db import db_context
from src.infrastructure.redis import redis_context, subscribe_confirmed
from src.infrastructure.tenancy import bind_workspace, release_workspace
from src.models.call import Call
from src.schemas.call import CallResponse
from src.schemas.live_events import (
    DemoCallData,
    DemoCallSnapshotData,
    DemoCallSnapshotEvent,
    DemoTranscriptMessage,
    LiveCallStartedData,
    LiveCallStartedEvent,
    LiveTranscriptMessage,
)
from src.security.auth import (
    AuthContext,
    accept_websocket_with_protocol,
    authenticate_demo_websocket,
    authenticate_websocket,
    reject_websocket,
    still_authorized,
)
from src.security.jwt import DEMO_TOKEN_TTL, decode_demo_token, security
from src.services.call_state import cancel_pending_call
from src.services.live import LiveConnectionManager
from src.utils.time_utils import utcnow_iso

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/live", tags=["live"])


@router.post("/demo/{call_id}/cancel")
async def cancel_demo_call(
    call_id: UUID,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)],
) -> DemoCallData:
    """Отменяет ещё не начавшийся демо-звонок по его токену. Возвращает текущий статус без завершения активного звонка."""
    if credentials is None or decode_demo_token(credentials.credentials) != call_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Недействительный токен")
    async with db_context() as db:
        await cancel_pending_call(db, call_id)
        call = (await db.execute(select(Call).where(Call.id == call_id))).scalar_one_or_none()
        if call is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Звонок не найден")
        return DemoCallData.model_validate(call)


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
        await websocket.send_json({"type": "active_calls", "calls": [], "timestamp": utcnow_iso()})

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
                LiveTranscriptMessage(
                    speaker=m.speaker.value,
                    kind=m.kind,
                    message=m.content,
                    sequence=m.sequence,
                    created_at=m.created_at,
                    updated_at=m.updated_at,
                    audio_offset_ms=m.audio_offset_ms,
                    action_outcome=m.action_outcome,
                ).model_dump(mode="json")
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
                if not await still_authorized(auth, WorkspaceRoleEnum.VIEWER):
                    logger.warning(f"Live WebSocket authorization revoked for user {auth.user.id}")
                    await reject_websocket(websocket, WebSocketCloseEnum.AUTH_FAILED)
                    return
                await websocket.send_json({"type": "pong", "timestamp": utcnow_iso()})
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


def _public_demo_message(message) -> DemoTranscriptMessage | None:
    projected = DemoTranscriptMessage.model_validate(message)
    if projected.kind != MessageKindEnum.SPEECH or projected.speaker not in (
        SpeakerEnum.CALLER,
        SpeakerEnum.ASSISTANT,
        SpeakerEnum.OPERATOR,
    ):
        return None
    return projected


async def _send_demo_snapshot(websocket: WebSocket, call_id: UUID, workspace_id: UUID) -> bool:
    async with db_context() as db:
        result = await db.execute(
            select(Call)
            .options(selectinload(Call.messages))
            .where(Call.id == call_id, Call.workspace_id == workspace_id)
        )
        call = result.scalar_one_or_none()
        if not call:
            await reject_websocket(websocket, WebSocketCloseEnum.NOT_FOUND)
            return True
        messages = [
            projected
            for message in sorted(call.messages, key=lambda row: row.sequence)
            if (projected := _public_demo_message(message)) is not None
        ]
        snapshot = DemoCallSnapshotEvent(
            call_id=str(call_id),
            call=DemoCallSnapshotData(**DemoCallData.model_validate(call).model_dump(), messages=messages),
        )
        final = call.status in CALL_TERMINAL_STATUSES and (
            call.status != CallStatusEnum.COMPLETED or call.outcome is not None
        )
    await websocket.send_json(snapshot.model_dump(mode="json"))
    if final:
        await websocket.close()
    return final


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
            projected = _public_demo_message(event.get("message"))
            if projected is not None:
                await websocket.send_json(
                    {
                        "type": event_type,
                        "call_id": call_id,
                        "message": projected.model_dump(mode="json"),
                    }
                )
        elif event_type == LiveMessageTypeEnum.CALL_ENDED:
            await websocket.send_json(
                {
                    "type": event_type,
                    "call_id": call_id,
                    "data": DemoCallData.model_validate(event.get("data")).model_dump(mode="json"),
                }
            )
            return


@router.websocket("/ws/demo/{call_id}")
async def demo_transcript(websocket: WebSocket, call_id: UUID) -> None:
    """Восстанавливает публичную расшифровку демо-звонка и транслирует её обновления. Отключение не отменяет звонок."""
    await accept_websocket_with_protocol(websocket)

    token_call_id = authenticate_demo_websocket(websocket)
    if not token_call_id or token_call_id != call_id:
        await reject_websocket(websocket, WebSocketCloseEnum.AUTH_FAILED)
        return

    async with db_context() as db:
        result = await db.execute(select(Call).where(Call.id == call_id))
        call = result.scalar_one_or_none()

    if not call:
        await reject_websocket(websocket, WebSocketCloseEnum.NOT_FOUND)
        return

    workspace_id = call.workspace_id

    live_channel = f"{LiveConnectionManager.CHANNEL_PREFIX}ws:{workspace_id}"
    async with redis_context() as redis:
        pubsub = redis.pubsub()

        try:
            if not await subscribe_confirmed(pubsub, live_channel):
                await reject_websocket(websocket, WebSocketCloseEnum.STREAM_UNAVAILABLE)
                return
            async with asyncio.timeout(DEMO_TOKEN_TTL.total_seconds()):
                if await _send_demo_snapshot(websocket, call_id, workspace_id):
                    return
                logger.info(f"Demo transcript started for call {call_id}")
                if await _run_with_disconnect_detection(
                    _forward_demo_events(pubsub, str(call_id), websocket),
                    websocket,
                ):
                    await websocket.close()

        except WebSocketDisconnect:
            logger.info(f"Demo transcript WebSocket disconnected for call {call_id}")
        except TimeoutError:
            await reject_websocket(websocket, WebSocketCloseEnum.STREAM_UNAVAILABLE)
        except Exception:
            logger.exception(f"Error in demo transcript WebSocket for call {call_id}")
            with contextlib.suppress(Exception):
                await reject_websocket(websocket, WebSocketCloseEnum.INTERNAL_ERROR)
        finally:
            await pubsub.unsubscribe()
            await pubsub.aclose()

            logger.info(f"Demo transcript ended for call {call_id}")
