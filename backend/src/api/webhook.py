import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response, WebSocket, status
from sqlalchemy import select

from src.config import CONFIG
from src.dependencies import CallSvc
from src.enums.telephony import DEFAULT_TELEPHONY_PROVIDER, TelephonyProviderEnum
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.telephony.base import TelephonyWebhookAdapter
from src.handlers.call_helpers.telephony.factory import (
    create_telephony_control,
    create_telephony_provider,
    create_telephony_webhook_adapter,
)
from src.handlers.call_helpers.telephony.livekit_webhook import disconnect_reason_to_end_reason
from src.infrastructure.db import db_context
from src.models.call import Call
from src.models.phone_number import PhoneNumber
from src.schemas.call import AssistantConfig
from src.security.jwt import create_stream_token, decode_stream_token
from src.services.call import CallService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhook", tags=["webhook"])


def _media_stream_url(call_id: UUID, host: str) -> str:
    # HMAC token guards against UUID-knower attacks; providers don't sign media streams.
    token = create_stream_token(call_id)
    return f"wss://{host}/api/webhook/call/{call_id}/media-stream?token={token}"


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

    host = CONFIG.DOMAIN

    outbound = await call_service.get_outbound_call_for_bridge(inbound.session_id)
    if outbound is not None:
        logger.info(f"LiveKit bridge attaching to existing outbound call {outbound.id}")
        return adapter.build_success_response(
            call_id=str(outbound.id),
            ws_url=_media_stream_url(outbound.id, host),
            host=host,
        )

    result = await call_service.process_inbound_call(
        called_number=inbound.called,
        calling_number=inbound.caller,
        call_sid=inbound.session_id,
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
        ws_url=_media_stream_url(call.id, host),
        host=host,
    )


@router.post("/call/scenario")
async def handle_voximplant_scenario_inbound(request: Request, call_service: CallSvc) -> Response:
    """Служебный вебхук приёма входящего звонка: создаёт запись звонка и подключает голосовой канал ассистента либо отклоняет вызов."""
    # Additive-only field evolution: renaming caller/called/session_id/call_id/ws_url breaks deployed VoxEngine scenarios.
    return await _handle_inbound_via_adapter(
        request=request,
        adapter=create_telephony_webhook_adapter(TelephonyProviderEnum.VOXIMPLANT),
        call_service=call_service,
    )


@router.post("/call/attach")
async def handle_bridge_attach(request: Request, call_service: CallSvc) -> Response:
    """Служебный вебхук приёма входящего звонка: создаёт запись звонка и подключает голосовой канал ассистента либо отклоняет вызов."""
    return await _handle_inbound_via_adapter(
        request=request,
        adapter=create_telephony_webhook_adapter(TelephonyProviderEnum.LIVEKIT),
        call_service=call_service,
    )


@router.post("/call/disposition")
async def handle_outbound_disposition(request: Request, call_service: CallSvc) -> Response:
    """Служебный вебхук результата исходящего звонка: фиксирует «не ответил/занято» и запускает автоперезвон при включённой настройке."""
    adapter = create_telephony_webhook_adapter(TelephonyProviderEnum.LIVEKIT)
    if not await adapter.verify_signature(request):
        logger.warning("Outbound-disposition webhook signature mismatch")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_webhook_signature")
    try:
        payload = await request.json()
        call_id = UUID(payload["call_id"])
    except (ValueError, KeyError, TypeError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid disposition body") from e
    reason = disconnect_reason_to_end_reason(payload.get("disconnect_reason"))
    if reason is not None:  # None == answered/unknown -> the in-call handler owns finalization
        await CallService.finalize_unanswered_outbound(call_service.db, call_id, reason)
    return Response(status_code=status.HTTP_200_OK)


@router.websocket("/call/{call_id}/media-stream")
async def handle_media_stream(call_id: UUID, websocket: WebSocket) -> None:
    """Служебный WebSocket-канал аудиопотока звонка: ведёт голосовой диалог ассистента в реальном времени. Требует токен потока."""
    auth = websocket.headers.get("authorization", "")
    token = auth[7:].strip() if auth[:7].lower() == "bearer " else websocket.query_params.get("token", "")
    token_call_id = decode_stream_token(token) if token else None
    if token_call_id != call_id:
        logger.warning(f"Media-stream rejected: invalid/missing token for call {call_id}")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid stream token")
        return

    shutdown_event = getattr(websocket.app.state, "shutdown_event", None)
    if shutdown_event is not None and shutdown_event.is_set():
        logger.info(f"Media-stream rejected: pod draining, call {call_id}")
        await websocket.close(code=status.WS_1013_TRY_AGAIN_LATER, reason="Server draining")
        return

    await websocket.accept()

    live_manager = getattr(websocket.app.state, "live_manager", None)

    async with db_context() as db:
        result = await db.execute(
            select(Call, PhoneNumber.provider)
            .outerjoin(PhoneNumber, Call.phone_number_id == PhoneNumber.id)
            .where(Call.id == call_id)
        )
        row = result.one_or_none()
        if row is None:
            call, provider = None, None
        else:
            call, provider = row

    if not call:
        logger.error(f"Call {call_id} not found for media stream")
        await websocket.close(code=4004, reason="Звонок не найден")
        return

    if not call.assistant_config:
        logger.error(f"Call {call_id} has no assistant configuration")
        await websocket.close(code=4005, reason="Call has no assistant configuration")
        return

    assistant_config = AssistantConfig(**call.assistant_config)
    logger.info(f"Starting WebSocket handler for call {call_id} with config: {assistant_config.name}")

    # Fall back to our own media edge when the call has no resolvable provider (test/demo, null phone).
    telephony_kind = provider or DEFAULT_TELEPHONY_PROVIDER
    telephony = create_telephony_provider(telephony_kind)
    telephony_control = create_telephony_control(telephony_kind)

    handler = CallWebSocketHandler(
        str(call_id),
        call,
        websocket,
        assistant_config,
        telephony,
        telephony_control,
        live_manager,
    )
    await handler.handle_call()
