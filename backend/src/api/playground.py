import logging
from uuid import UUID

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from src.handlers.chat_playground import ChatPlaygroundHandler
from src.handlers.web_call import WebCallHandler
from src.infrastructure.db import db_context
from src.security.auth import accept_websocket_with_protocol, authenticate_websocket
from src.services.call import CallService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/playground", tags=["playground"])


@router.websocket("/web-call")
async def web_call_websocket(websocket: WebSocket, assistant_id: UUID = Query(...)):
    """
    WebSocket endpoint for browser-based voice calls.

    The browser sends/receives audio via WebSocket:
    - Send: {"type": "audio", "audio": "<base64 PCM16 24kHz>"}
    - Send: {"type": "end"} to end the call
    - Receive: {"type": "audio", "audio": "<base64 PCM16 24kHz>"}
    - Receive: {"type": "transcript", "speaker": "user"|"assistant", "text": "..."}
    - Receive: {"type": "call_ended", "reason": "..."}
    """
    user = await authenticate_websocket(websocket)
    if not user:
        await websocket.close(code=4001, reason="Недействительный токен")
        return

    await accept_websocket_with_protocol(websocket)

    try:
        async with db_context() as db:
            call_service = CallService(db)
            config = await call_service.load_assistant_config(assistant_id, user.workspace_id)

            if not config:
                await websocket.send_json({"type": "error", "message": "Ассистент не найден"})
                await websocket.close(code=4004, reason="Ассистент не найден")
                return

            handler = WebCallHandler(
                websocket=websocket,
                assistant_config=config,
                user_id=user.id,
                assistant_id=assistant_id,
            )
            await handler.handle_session()

    except WebSocketDisconnect:
        logger.info("Web call WebSocket disconnected")
    except Exception as e:
        logger.exception("Error in web call WebSocket")
        try:
            await websocket.send_json({"type": "error", "message": str(e)})
        except Exception as send_error:
            logger.debug(f"Failed to send error to client: {send_error}")
    finally:
        try:
            await websocket.close()
        except Exception as close_error:
            logger.debug(f"Failed to close WebSocket: {close_error}")


@router.websocket("/chat")
async def chat_websocket(websocket: WebSocket, assistant_id: UUID = Query(...)):
    """
    WebSocket endpoint for text-based chat testing.

    The browser sends/receives messages via WebSocket:
    - Send: {"type": "message", "content": "Hello!"}
    - Send: {"type": "end"} to end the session
    - Receive: {"type": "response.start"}
    - Receive: {"type": "response.delta", "content": "..."}
    - Receive: {"type": "response.done", "content": "..."}
    """
    user = await authenticate_websocket(websocket)
    if not user:
        await websocket.close(code=4001, reason="Недействительный токен")
        return

    await accept_websocket_with_protocol(websocket)

    try:
        async with db_context() as db:
            call_service = CallService(db)
            config = await call_service.load_assistant_config(assistant_id, user.workspace_id)

            if not config:
                await websocket.send_json({"type": "error", "message": "Ассистент не найден"})
                await websocket.close(code=4004, reason="Ассистент не найден")
                return

            handler = ChatPlaygroundHandler(
                websocket=websocket,
                assistant_config=config,
                user_id=user.id,
                assistant_id=assistant_id,
            )
            await handler.handle_session()

    except WebSocketDisconnect:
        logger.info("Chat WebSocket disconnected")
    except Exception as e:
        logger.exception("Error in chat WebSocket")
        try:
            await websocket.send_json({"type": "error", "message": str(e)})
        except Exception as send_error:
            logger.debug(f"Failed to send error to client: {send_error}")
    finally:
        try:
            await websocket.close()
        except Exception as close_error:
            logger.debug(f"Failed to close WebSocket: {close_error}")
