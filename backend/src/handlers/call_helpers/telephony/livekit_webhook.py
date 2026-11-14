import hmac
import logging
import time

from fastapi import HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from livekit import rtc
from pydantic import BaseModel, Field, ValidationError, field_validator

from src.config import CONFIG
from src.enums.telephony import EndCallReasonEnum
from src.handlers.call_helpers.telephony.base import InboundCallWebhook
from src.utils.phone import normalize_to_e164
from src.utils.webhook_signing import (
    SIGNATURE_HEADER,
    SIGNATURE_TOLERANCE_SECONDS,
    TIMESTAMP_HEADER,
    compute_signature,
)

logger = logging.getLogger(__name__)

OUTBOUND_DISPOSITIONS = {
    rtc.DisconnectReason.USER_UNAVAILABLE: EndCallReasonEnum.DIAL_UNAVAILABLE,
    rtc.DisconnectReason.CONNECTION_TIMEOUT: EndCallReasonEnum.NO_ANSWER,
    rtc.DisconnectReason.USER_REJECTED: EndCallReasonEnum.DIAL_REJECTED,
    rtc.DisconnectReason.SIP_TRUNK_FAILURE: EndCallReasonEnum.SIP_TRUNK_FAILURE,
}


def disconnect_reason_to_end_reason(reason: int | None) -> EndCallReasonEnum | None:
    return OUTBOUND_DISPOSITIONS.get(reason)


def _to_e164(value: str) -> str:
    return normalize_to_e164(value) or value


class LiveKitInboundRequest(BaseModel):
    platform_ingress: bool = False
    trunk_id: str = Field(default="", description="LiveKit-selected SIP trunk ID supplied by the bridge")
    caller: str = Field(..., description="E.164 ANI — from the SIP participant's sip.phoneNumber")
    called: str = Field(..., description="Called DID from sip.trunkPhoneNumber")
    session_id: str = Field(min_length=1, description="LiveKit room name (the bridge echoes it in the WS 'start')")

    @field_validator("caller", "called")
    @classmethod
    def _coerce_e164(cls, v: str) -> str:
        return _to_e164(v)


class LiveKitInboundResponse(BaseModel):
    call_id: str = Field(description="Our internal Call UUID; embedded in the ws_url media-stream path for correlation")
    ws_url: str = Field(description="``wss://`` media-stream URL the bridge connects for bidirectional audio")
    stream_token: str = Field(description="HMAC token the bridge sends as Authorization: Bearer on that URL")


def _problem_detail(status_code: int, title: str, detail: str, error_code: str | None = None) -> JSONResponse:
    body: dict[str, object] = {
        "type": f"{CONFIG.PUBLIC_BASE_URL.rstrip('/')}/problems/{error_code or 'unknown'}",
        "title": title,
        "status": status_code,
        "detail": detail,
    }
    if error_code:
        body["error_code"] = error_code
    return JSONResponse(content=body, status_code=status_code, media_type="application/problem+json")


class LiveKitWebhookAdapter:
    async def verify_signature(self, request: Request) -> bool:
        if not CONFIG.LIVEKIT_WEBHOOK_SECRET:
            logger.error("LIVEKIT_WEBHOOK_SECRET is not set — rejecting inbound webhook (fail closed).")
            return False

        signature = request.headers.get(SIGNATURE_HEADER, "")
        timestamp = request.headers.get(TIMESTAMP_HEADER, "")
        if not signature or not timestamp:
            return False

        try:
            age = abs(int(time.time()) - int(timestamp))
        except ValueError:
            return False
        if age > SIGNATURE_TOLERANCE_SECONDS:
            logger.warning(f"LiveKit webhook timestamp {age}s outside tolerance — rejecting (replay?).")
            return False

        body = await request.body()
        expected = compute_signature(CONFIG.LIVEKIT_WEBHOOK_SECRET, timestamp, body)
        return hmac.compare_digest(expected, signature)

    async def parse_inbound(self, request: Request) -> InboundCallWebhook:
        try:
            payload = await request.json()
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="invalid_livekit_webhook_body",
            ) from e
        try:
            parsed = LiveKitInboundRequest.model_validate(payload)
        except ValidationError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=e.errors()) from e

        return InboundCallWebhook(
            platform_ingress=parsed.platform_ingress,
            trunk_id=parsed.trunk_id,
            called=parsed.called,
            caller=parsed.caller,
            session_id=parsed.session_id,
        )

    def build_success_response(self, call_id: str, ws_url: str, stream_token: str) -> Response:
        body = LiveKitInboundResponse(call_id=call_id, ws_url=ws_url, stream_token=stream_token)
        return JSONResponse(content=body.model_dump(), status_code=status.HTTP_200_OK)

    def build_rejection_response(self, error_code: str, message: str) -> Response:
        return _problem_detail(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            title="Inbound call rejected",
            detail=message,
            error_code=error_code,
        )
