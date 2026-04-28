import hashlib
import hmac
import logging

from fastapi import HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from src.config import CONFIG
from src.handlers.call_helpers.telephony.base import InboundCallWebhook

logger = logging.getLogger(__name__)


class VoximplantInboundRequest(BaseModel):
    caller: str = Field(min_length=1, description="E.164 ANI of the caller")
    called: str = Field(min_length=1, description="E.164 DID being dialed")
    session_id: str = Field(min_length=1, description="VoxEngine call session ID for log correlation")


class VoximplantInboundResponse(BaseModel):
    call_id: str = Field(description="Our internal Call UUID; the scenario echoes it in the WS 'start' event")
    ws_url: str = Field(description="``wss://`` URL the scenario should connect for bidirectional audio")


def _problem_detail(*, status_code: int, title: str, detail: str, error_code: str | None = None) -> JSONResponse:
    body: dict[str, object] = {
        "type": f"https://alloya.ru/problems/{error_code or 'unknown'}",
        "title": title,
        "status": status_code,
        "detail": detail,
    }
    if error_code:
        body["error_code"] = error_code
    return JSONResponse(content=body, status_code=status_code, media_type="application/problem+json")


class VoximplantWebhookAdapter:
    SIGNATURE_HEADER = "X-Alloya-Signature"

    async def verify_signature(self, request: Request) -> bool:
        if not CONFIG.VOXIMPLANT_WEBHOOK_SECRET:
            logger.warning("Voximplant webhook signature check skipped — VOXIMPLANT_WEBHOOK_SECRET is not set.")
            return True

        signature = request.headers.get(self.SIGNATURE_HEADER, "")
        if not signature:
            return False

        body = await request.body()
        expected = hmac.new(
            CONFIG.VOXIMPLANT_WEBHOOK_SECRET.encode("utf-8"),
            body,
            hashlib.sha256,
        ).hexdigest()
        # Constant-time compare — guards against the timing-attack class
        # of weakness even though hex digests are short.
        return hmac.compare_digest(expected, signature)

    async def parse_inbound(self, request: Request) -> InboundCallWebhook:
        try:
            payload = await request.json()
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Voximplant webhook body is not valid JSON: {exc}",
            ) from exc
        try:
            parsed = VoximplantInboundRequest.model_validate(payload)
        except ValidationError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.errors()) from exc

        return InboundCallWebhook(called=parsed.called, caller=parsed.caller, session_id=parsed.session_id)

    def build_success_response(self, *, call_id: str, ws_url: str, host: str) -> Response:
        body = VoximplantInboundResponse(call_id=call_id, ws_url=ws_url)
        return JSONResponse(content=body.model_dump(), status_code=status.HTTP_200_OK)

    def build_rejection_response(self, *, error_code: str, message: str) -> Response:
        return _problem_detail(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            title="Inbound call rejected",
            detail=message,
            error_code=error_code,
        )

    def build_queued_response(self, *, workspace_id: str, host: str) -> Response:
        return _problem_detail(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            title="No capacity",
            detail=("Все линии заняты. Пожалуйста, попробуйте позвонить через несколько минут."),
            error_code="phone_at_capacity",
        )
