import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response, WebSocket, status
from sqlalchemy import select

from src.config import CONFIG
from src.dependencies import CallSvc
from src.enums.websocket import WebSocketCloseEnum
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.telephony.base import TelephonyWebhookAdapter
from src.handlers.call_helpers.telephony.livekit_backend import livekit_backend_websocket_url
from src.handlers.call_helpers.telephony.livekit_control import LiveKitControlClient
from src.handlers.call_helpers.telephony.livekit_provider import LiveKitProvider
from src.handlers.call_helpers.telephony.livekit_sip_trunks import outbound_call_id
from src.handlers.call_helpers.telephony.livekit_webhook import LiveKitWebhookAdapter, disconnect_reason_to_end_reason
from src.infrastructure.db import db_context
from src.models.call import Call
from src.schemas.call import AssistantConfigSnapshot
from src.security.auth import bearer_token, reject_handshake, reject_websocket
from src.security.jwt import create_stream_token, decode_stream_token
from src.services.call import CallService
from src.services.call_session import CallSessionService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhook", tags=["webhook"])


def _media_stream_url(call_id: UUID) -> str:
    return livekit_backend_websocket_url(
        CONFIG.LIVEKIT_BACKEND_BASE_URL,
        f"/api/webhook/call/{call_id}/media-stream",
    )


async def _handle_inbound_via_adapter(
    request: Request,
    adapter: TelephonyWebhookAdapter,
    call_service: CallSvc,
) -> Response:
    if not await adapter.verify_signature(request):
        logger.warning(f"Inbound webhook signature mismatch (adapter={type(adapter).__name__})")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_webhook_signature")

    inbound = await adapter.parse_inbound(request)
    logger.info(
        f"Incoming call (adapter={type(adapter).__name__}, session_id={inbound.session_id})",
    )

    outbound = await call_service.get_outbound_call_for_bridge(inbound.session_id)
    if outbound is not None:
        logger.info(f"LiveKit bridge attaching to existing outbound call {outbound.id}")
        return adapter.build_success_response(
            call_id=str(outbound.id),
            ws_url=_media_stream_url(outbound.id),
            stream_token=create_stream_token(outbound.id),
        )

    if outbound_call_id(inbound.session_id) is not None:
        return adapter.build_rejection_response("call_closed", "Звонок уже недоступен")

    result = await call_service.process_inbound_call(
        called_number=inbound.called,
        calling_number=inbound.caller,
        call_sid=inbound.session_id,
        trunk_id=inbound.trunk_id,
        platform_ingress=inbound.platform_ingress,
    )

    if not result.success:
        logger.warning(f"Incoming call rejected: {result.error_code.value}")
        return adapter.build_rejection_response(
            error_code=result.error_code.value,
            message=result.error_message or "Сервис временно недоступен.",
        )

    call = result.call
    logger.info(f"Created incoming call record {call.id} for workspace {call.workspace_id}")

    return adapter.build_success_response(
        call_id=str(call.id),
        ws_url=_media_stream_url(call.id),
        stream_token=create_stream_token(call.id),
    )


@router.post("/call/attach")
async def handle_bridge_attach(request: Request, call_service: CallSvc) -> Response:
    """Служебный вебхук приёма входящего звонка: создаёт запись звонка и подключает голосовой канал ассистента либо отклоняет вызов."""
    return await _handle_inbound_via_adapter(
        request=request,
        adapter=LiveKitWebhookAdapter(),
        call_service=call_service,
    )


@router.post("/call/disposition")
async def handle_outbound_disposition(request: Request, call_service: CallSvc) -> Response:
    """Служебный вебхук результата исходящего звонка: сохраняет известную причину недозвона."""
    adapter = LiveKitWebhookAdapter()
    if not await adapter.verify_signature(request):
        logger.warning("Outbound-disposition webhook signature mismatch")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_webhook_signature")
    try:
        payload = await request.json()
        call_id = outbound_call_id(str(payload["call_id"]))
    except (ValueError, KeyError, TypeError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid_disposition_body") from e
    if call_id is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid_disposition_body")
    reason = disconnect_reason_to_end_reason(payload.get("disconnect_reason"))
    if reason is not None:
        await CallService.finalize_unanswered_outbound(call_service.db, call_id, reason)
    return Response(status_code=status.HTTP_200_OK)


@router.websocket("/call/{call_id}/media-stream")
async def handle_media_stream(call_id: UUID, websocket: WebSocket) -> None:
    """Служебный WebSocket-канал аудиопотока звонка: ведёт голосовой диалог ассистента в реальном времени. Требует токен потока."""
    token = bearer_token(websocket.headers)
    token_call_id = decode_stream_token(token) if token else None
    if token_call_id != call_id:
        logger.warning(f"Media-stream rejected: invalid/missing token for call {call_id}")
        await reject_handshake(websocket)
        return

    shutdown_event = getattr(websocket.app.state, "shutdown_event", None)
    if shutdown_event is not None and shutdown_event.is_set():
        logger.info(f"Media-stream rejected: pod draining, call {call_id}")
        await reject_handshake(websocket)
        return

    await websocket.accept()

    live_manager = getattr(websocket.app.state, "live_manager", None)

    async with db_context() as db:
        result = await db.execute(select(Call).where(Call.id == call_id))
        call = result.scalar_one_or_none()

    if not call:
        logger.error(f"Call {call_id} not found for media stream")
        await reject_websocket(websocket, WebSocketCloseEnum.NOT_FOUND)
        return

    if not call.assistant_config:
        logger.error(f"Call {call_id} has no assistant configuration")
        await reject_websocket(websocket, WebSocketCloseEnum.NO_ASSISTANT_CONFIG)
        return

    snapshot = AssistantConfigSnapshot(**call.assistant_config)
    concurrency = None
    async with db_context() as db:
        assistant_config = await CallService(db).prepare_assistant_config(snapshot)
        session_service = CallSessionService(db)
        call_session = await session_service.activate_session(call_id, assistant_config.model_dump(mode="json"))
        if call_session is not None:
            call.assistant_config = assistant_config.model_dump(mode="json")
            try:
                concurrency = {
                    "platform": await session_service.count_active(),
                    "workspace": await session_service.count_active(call.workspace_id),
                }
            except Exception:
                logger.warning(f"Failed to count active sessions for call {call_id}", exc_info=True)

    if call_session is None:
        logger.warning(f"Media-stream rejected: call {call_id} has no claimable session")
        await reject_websocket(websocket, WebSocketCloseEnum.CALL_NOT_ACTIVE)
        return

    logger.info(f"Starting WebSocket handler for call {call_id} with config: {assistant_config.name}")

    handler = CallWebSocketHandler(
        str(call_id),
        call,
        websocket,
        assistant_config,
        LiveKitProvider(),
        LiveKitControlClient(),
        call_session,
        live_manager,
    )
    handler.state.concurrency = concurrency
    await handler.handle_call()
