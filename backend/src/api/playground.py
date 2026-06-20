import logging
from contextlib import suppress
from uuid import UUID

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from src.handlers.web_call import WebCallHandler
from src.infrastructure.db import db_context
from src.security.auth import accept_websocket_with_protocol, authenticate_websocket
from src.services.billing import can_workspace_make_calls
from src.services.call import CallService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/playground", tags=["playground"])


@router.websocket("/web-call")
async def web_call_websocket(websocket: WebSocket, assistant_id: UUID = Query(...)) -> None:
    """
    WebSocket endpoint for browser-based voice calls.

    The browser sends/receives audio via WebSocket:
    - Send: {"type": "audio", "audio": "<base64 PCM16 24kHz>"}
    - Send: {"type": "end"} to end the call
    - Receive: {"type": "audio", "audio": "<base64 PCM16 24kHz>"}
    - Receive: {"type": "transcript", "speaker": "user"|"assistant", "text": "..."}
    - Receive: {"type": "call_ended", "reason": "..."}
    """
    auth = await authenticate_websocket(websocket)
    if not auth:
        await websocket.close(code=4001, reason="Недействительный токен")
        return

    await accept_websocket_with_protocol(websocket)

    try:
        async with db_context() as db:
            call_service = CallService(db)
            config = await call_service.load_assistant_config(assistant_id, auth.workspace.workspace_id)

            if not config:
                await websocket.send_json({"type": "error", "message": "Ассистент не найден"})
                await websocket.close(code=4004, reason="Ассистент не найден")
                return

            allowed, billing_reason = await can_workspace_make_calls(auth.workspace.workspace_id)
            if not allowed:
                logger.info(f"Playground blocked for workspace {auth.workspace.workspace_id}: {billing_reason}")
                await websocket.send_json(
                    {
                        "type": "error",
                        "message": "Тестирование недоступно: проверьте подписку и баланс.",
                    }
                )
                await websocket.close(code=4003, reason="Тестирование недоступно")
                return

            handler = WebCallHandler(
                websocket=websocket,
                assistant_config=config,
                user_id=auth.user.id,
                assistant_id=assistant_id,
            )
            await handler.handle_session()

    except WebSocketDisconnect:
        logger.info("Web call WebSocket disconnected")
    except Exception as e:
        logger.exception("Error in web call WebSocket")
        with suppress(Exception):
            await websocket.send_json({"type": "error", "message": str(e)})
    finally:
        with suppress(Exception):
            await websocket.close()
