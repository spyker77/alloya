import logging
from uuid import UUID

from fastapi import APIRouter, Form, HTTPException, Request, Response, WebSocket, status
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from twilio.twiml.voice_response import VoiceResponse

from src.config import CONFIG
from src.dependencies import CallSvc
from src.enums.telephony import InboundCallErrorEnum, TelephonyProviderEnum, TwilioCallStatusEnum
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.telephony.base import TelephonyWebhookAdapter
from src.handlers.call_helpers.telephony.factory import (
    create_telephony_control,
    create_telephony_provider,
    create_telephony_webhook_adapter,
)
from src.infrastructure.db import db_context
from src.infrastructure.twilio import get_twilio_client
from src.models.call import Call
from src.models.phone_number import PhoneNumber
from src.schemas.call import AssistantConfig
from src.security.jwt import create_stream_token, decode_stream_token
from src.taskiq.tasks.website import handle_crawl_failure_task, process_crawl_results_task

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhook", tags=["webhook"])


def _media_stream_url(call_id: UUID, host: str) -> str:
    """Canonical wss:// URL of the media-stream endpoint for one call.

    Embeds a short-lived HMAC-signed token (``?token=…``) bound to ``call_id``;
    the WS handler verifies it on connect. Twilio/Voximplant don't sign their
    media streams, so this is our defense against UUID-knower attacks.
    """
    token = create_stream_token(call_id)
    return f"wss://{host}/api/webhook/call/{call_id}/media-stream?token={token}"


async def _handle_inbound_via_adapter(
    request: Request,
    adapter: TelephonyWebhookAdapter,
    call_service: CallSvc,
) -> Response:
    """Shared inbound flow: verify signature → parse → dispatch → respond.

    Every provider follows the same shape (auth, parse, business decision,
    provider-shaped response). The adapter handles the provider-specific
    edges; this helper is the only place the lifecycle lives, so we can't
    skip a step on one provider and not the other.
    """
    if not await adapter.verify_signature(request):
        logger.warning(f"Inbound webhook signature mismatch (adapter={type(adapter).__name__})")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_webhook_signature")

    inbound = await adapter.parse_inbound(request)
    logger.info(
        f"Incoming call (adapter={type(adapter).__name__}, session_id={inbound.session_id})",
    )

    result = await call_service.process_inbound_call(
        called_number=inbound.called,
        calling_number=inbound.caller,
        call_sid=inbound.session_id,
    )

    host = CONFIG.DOMAIN or request.url.hostname or "localhost"

    if not result.success:
        if result.error_code == InboundCallErrorEnum.PHONE_AT_CAPACITY and result.phone_record:
            logger.info(f"Phone at capacity, queueing caller (session_id={inbound.session_id})")
            return adapter.build_queued_response(workspace_id=str(result.phone_record.workspace_id), host=host)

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


@router.post("/call/incoming")
async def handle_twilio_incoming_call(
    request: Request,
    call_service: CallSvc,
    # PascalCase form params declared so OpenAPI documents the Twilio
    # contract; the adapter re-reads them from ``request.form()`` because
    # signature verification needs the raw form before parsing.
    From: str = Form(...),
    To: str = Form(...),
    CallSid: str = Form(...),
) -> Response:
    """Twilio Voice inbound webhook (TwiML form → TwiML response)."""
    return await _handle_inbound_via_adapter(
        request=request,
        adapter=create_telephony_webhook_adapter(TelephonyProviderEnum.TWILIO),
        call_service=call_service,
    )


@router.post("/call/scenario")
async def handle_voximplant_scenario_inbound(request: Request, call_service: CallSvc) -> Response:
    """Voximplant VoxEngine inbound webhook (JSON → JSON / problem+json).

    Backward-compat invariant: once shipped, the request and response
    field sets may evolve only additively. New optional fields are fine;
    removing or renaming any of ``caller / called / session_id /
    call_id / ws_url`` would force a coordinated VoxEngine scenario
    redeploy at every customer that's connected — coordinate carefully
    if you ever need to.
    """
    return await _handle_inbound_via_adapter(
        request=request,
        adapter=create_telephony_webhook_adapter(TelephonyProviderEnum.VOXIMPLANT),
        call_service=call_service,
    )


@router.post("/call/{call_id}/outgoing")
async def handle_outgoing_call(call_id: UUID, request: Request, call_service: CallSvc) -> Response:
    twilio_adapter = create_telephony_webhook_adapter(TelephonyProviderEnum.TWILIO)
    if not await twilio_adapter.verify_signature(request):
        logger.warning(f"Outgoing webhook signature mismatch (call_id={call_id})")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_webhook_signature")

    call = await call_service.get_call_by_id(call_id)
    if not call:
        logger.warning(f"Outgoing call webhook for unknown call {call_id}")
        response = VoiceResponse()
        response.say("Sorry, this call cannot be connected.")
        response.hangup()
        return HTMLResponse(content=str(response), media_type="application/xml")

    host = CONFIG.DOMAIN or request.url.hostname or "localhost"
    # Outgoing-call webhook is Twilio-only; build TwiML directly rather than going
    # through ``_handle_inbound_via_adapter`` (which expects an inbound payload).
    return twilio_adapter.build_success_response(
        call_id=str(call_id),
        ws_url=_media_stream_url(call_id, host),
        host=host,
    )


@router.websocket("/call/{call_id}/media-stream")
async def handle_media_stream(call_id: UUID, websocket: WebSocket) -> None:
    # Auth before accept(): Twilio/Voximplant don't sign media-stream connections,
    # so we sign our own URL and verify the per-call token here.
    token = websocket.query_params.get("token", "")
    token_call_id = decode_stream_token(token) if token else None
    if token_call_id != call_id:
        logger.warning(f"Media-stream rejected: invalid/missing token for call {call_id}")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid stream token")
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

    # Fallback to Twilio — this webhook endpoint is Twilio-shaped by default.
    telephony_kind = provider or TelephonyProviderEnum.TWILIO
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


@router.post("/call/{call_id}/amd", status_code=status.HTTP_204_NO_CONTENT)
async def handle_amd_callback(
    call_id: UUID,
    request: Request,
    call_service: CallSvc,
    AnsweredBy: str = Form(...),
    MachineDetectionDuration: str = Form(default="0"),
) -> None:
    # PascalCase params match Twilio form field names.
    twilio_adapter = create_telephony_webhook_adapter(TelephonyProviderEnum.TWILIO)
    if not await twilio_adapter.verify_signature(request):
        logger.warning(f"AMD webhook signature mismatch (call_id={call_id})")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_webhook_signature")

    logger.info(f"AMD callback: call_id={call_id}, AnsweredBy={AnsweredBy}, Duration={MachineDetectionDuration}ms")

    call = await call_service.get_call_by_id(call_id)
    if not call:
        logger.warning(f"AMD callback for unknown call: {call_id}")
        return

    result = await call_service.handle_amd_callback(call, AnsweredBy)
    logger.info(f"AMD handled for call {call_id}: voicemail={result.is_voicemail}, action={result.action_taken}")


@router.post("/call/status", status_code=status.HTTP_204_NO_CONTENT)
async def handle_call_status(
    call_service: CallSvc,
    CallSid: str = Form(...),
    CallStatus: str = Form(...),
    CallDuration: str = Form(default="0"),
) -> None:
    # PascalCase params match Twilio form field names.
    logger.info(f"Twilio status callback: CallSid={CallSid}, Status={CallStatus}, Duration={CallDuration}s")

    call = await call_service.get_call_by_sid(CallSid)
    if not call:
        logger.warning(f"Status callback for unknown call_sid: {CallSid}")
        return

    await call_service.handle_status_callback(call, CallStatus, CallDuration)

    # When a call completes, check if there are queued callers waiting.
    if CallStatus == TwilioCallStatusEnum.COMPLETED and call.workspace_id:
        await _dequeue_next_caller(call.workspace_id)


@router.post("/queue/{workspace_id}/wait")
async def queue_wait_callback(workspace_id: UUID) -> HTMLResponse:
    response = VoiceResponse()
    response.say("All of our assistants are currently busy. Please hold and we will be with you shortly.")
    response.play("http://com.twilio.music.ambient.s3.amazonaws.com/gurdonark_-_Exurb.mp3")
    response.pause(length=30)
    response.redirect(f"https://{CONFIG.DOMAIN}/api/webhook/queue/{workspace_id}/wait", method="POST")
    return HTMLResponse(content=str(response), media_type="application/xml")


async def _dequeue_next_caller(workspace_id: UUID) -> None:
    try:
        client = get_twilio_client()
        queue_name = f"workspace_{workspace_id}"

        # Find the queue by name.
        all_queues = await client.queues.list_async()
        queue = next((q for q in all_queues if q.friendly_name == queue_name), None)
        if not queue:
            return

        # Get the first waiting member.
        members = await queue.members.list_async(limit=1)
        if not members:
            return

        member = members[0]

        # Redirect the queued caller to our incoming call handler.
        await member.update_async(url=f"https://{CONFIG.DOMAIN}/api/webhook/call/incoming", method="POST")
        logger.info(f"Dequeued caller {member.call_sid} from queue {queue_name}")

    except Exception:
        logger.exception(f"Failed to dequeue caller for workspace {workspace_id}")


@router.post("/crawl")
async def handle_crawl_callback(request: Request) -> None:
    payload = await request.json()
    event_type = payload.get("type")  # "crawl.completed" | "crawl.failed"
    crawl_id = payload.get("id")
    metadata = payload.get("metadata", {})
    source_id = metadata.get("source_id")

    if not source_id:
        return

    logger.info(f"Crawl webhook: type={event_type}, source_id={source_id}, crawl_id={crawl_id}")

    if event_type == "crawl.completed":
        await process_crawl_results_task.kiq(source_id, crawl_id)
    elif event_type == "crawl.failed":
        error = payload.get("error") or "Crawl failed"
        await handle_crawl_failure_task.kiq(source_id, error[:500])
