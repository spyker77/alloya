import logging
from contextlib import suppress
from uuid import UUID

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from src.enums.common import WorkspaceRoleEnum
from src.enums.websocket import WebSocketCloseEnum
from src.handlers.web_call import WebCallHandler
from src.infrastructure.db import db_context
from src.infrastructure.tenancy import bind_workspace, release_workspace
from src.security.auth import (
    accept_websocket_with_protocol,
    authenticate_websocket,
    reject_websocket,
)
from src.services.billing import can_workspace_make_calls
from src.services.call import CallService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/playground", tags=["playground"])


@router.websocket("/web-call")
async def web_call_websocket(websocket: WebSocket, assistant_id: UUID = Query(...)) -> None:
    """
    Голосовой звонок ассистенту из браузера через WebSocket.

    Требует авторизации, активной подписки и положительного баланса.
    Клиент шлёт аудио ({"type": "audio"}) и {"type": "end"}; в ответ
    приходят аудио, расшифровка реплик ({"type": "transcript"}) и
    {"type": "call_ended"}.
    """
    await accept_websocket_with_protocol(websocket)

    try:
        auth = await authenticate_websocket(websocket, WorkspaceRoleEnum.MEMBER)
    except Exception:
        logger.exception("Playground WebSocket auth error")
        await reject_websocket(websocket, WebSocketCloseEnum.INTERNAL_ERROR)
        return

    if not auth:
        await reject_websocket(websocket, WebSocketCloseEnum.AUTH_FAILED)
        return

    workspace_token = bind_workspace(auth.workspace.workspace_id)

    try:
        async with db_context() as db:
            config = await CallService(db).load_assistant_config(assistant_id, auth.workspace.workspace_id)
            if config:
                allowed, billing_reason = await can_workspace_make_calls(db, auth.workspace.workspace_id)

        if not config:
            await websocket.send_json({"type": "error", "message": "Ассистент не найден"})
            await reject_websocket(websocket, WebSocketCloseEnum.NOT_FOUND)
            return

        if not allowed:
            logger.info(f"Playground blocked for workspace {auth.workspace.workspace_id}: {billing_reason}")
            await websocket.send_json(
                {
                    "type": "error",
                    "message": "Тестирование недоступно: проверьте подписку и баланс.",
                }
            )
            await reject_websocket(websocket, WebSocketCloseEnum.BILLING_BLOCKED)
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
    except Exception:
        logger.exception("Error in web call WebSocket")
        with suppress(Exception):
            await websocket.send_json(
                {
                    "type": "error",
                    "message": "Звонок прерван из-за технической ошибки. Попробуйте ещё раз",
                }
            )
        with suppress(Exception):
            await reject_websocket(websocket, WebSocketCloseEnum.INTERNAL_ERROR)
    finally:
        release_workspace(workspace_token)
        with suppress(Exception):
            await websocket.close()
