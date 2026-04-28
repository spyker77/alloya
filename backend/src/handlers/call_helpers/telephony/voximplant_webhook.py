"""Voximplant inbound HTTP webhook adapter.

Unlike Twilio's webhook (which Twilio defines), Voximplant inbound is a
contract we own end-to-end: the VoxEngine scenario is JS code WE write
that POSTs JSON to OUR endpoint. The shape, the auth scheme, the response
codec — all of it is up to us. We've chosen:

  - ``application/json`` request body, Pydantic-validated.
  - HMAC-SHA256 over the raw request body, hex-digest in
    ``X-Alloya-Signature`` header. Symmetric secret in
    ``VOXIMPLANT_WEBHOOK_SECRET`` — shared with the VoxEngine scenario.
  - ``application/json`` response on success (``{call_id, ws_url}``).
  - ``application/problem+json`` per RFC 9457 on rejection.

The HMAC scheme is custom because Voximplant doesn't ship a webhook
signing primitive of its own. Picking SHA256 (not SHA1) and a header
name we control means we don't inherit anyone else's legacy choices.

Backward-compat invariant for this contract: once shipped, fields may
only be added (optional), never removed or renamed. The corresponding
VoxEngine scenarios run inside Voximplant's cloud at customer accounts
that we don't necessarily redeploy in lock-step with our backend.
"""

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
    """Request body POSTed by the VoxEngine scenario when a call comes in.

    Field names are deliberately the same as the WebSocket "start" event
    payload so a developer reading either side sees consistent vocabulary.
    """

    caller: str = Field(min_length=1, description="E.164 ANI of the caller")
    called: str = Field(min_length=1, description="E.164 DID being dialed")
    session_id: str = Field(min_length=1, description="VoxEngine call session ID for log correlation")


class VoximplantInboundResponse(BaseModel):
    """Successful response — tells the scenario where to stream media."""

    call_id: str = Field(description="Our internal Call UUID; the scenario echoes it in the WS 'start' event")
    ws_url: str = Field(description="``wss://`` URL the scenario should connect for bidirectional audio")


def _problem_detail(*, status_code: int, title: str, detail: str, error_code: str | None = None) -> JSONResponse:
    """Build an RFC 9457 ``application/problem+json`` response.

    Centralizing the shape keeps every rejection identical: a stable
    ``type`` URI per error class, a human ``title``, machine-readable
    ``error_code`` for log indexing, and the human-readable ``detail``
    that ends up in the scenario's logs (and, indirectly, in our crash
    rate — so it's worth keeping informative without leaking internals).
    """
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
    """``TelephonyWebhookAdapter`` implementation for the Voximplant
    VoxEngine inbound flow."""

    SIGNATURE_HEADER = "X-Alloya-Signature"

    async def verify_signature(self, request: Request) -> bool:
        # Same dev-mode behaviour as the Twilio adapter — empty secret
        # logs and lets the request through. Production deployments
        # configure ``VOXIMPLANT_WEBHOOK_SECRET`` and the VoxEngine
        # scenario uses the same string to compute its signature.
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
        # 422 (semantic rejection) rather than 400 (malformed) — the
        # request is well-formed, we just refuse to handle it for a
        # business reason (unknown DID, no assistant attached, etc.).
        return _problem_detail(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            title="Inbound call rejected",
            detail=message,
            error_code=error_code,
        )

    def build_queued_response(self, *, workspace_id: str, host: str) -> Response:
        # Voximplant doesn't have a built-in caller-queue concept the way
        # Twilio's ``<Enqueue>`` does; the scenario would have to poll us
        # back for a slot. Until we build that, treat capacity-full like
        # a rejection so the caller hears a clear "try again" rather than
        # silently waiting on hold music that doesn't exist.
        return _problem_detail(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            title="No capacity",
            detail=("Все линии заняты. Пожалуйста, попробуйте позвонить через несколько минут."),
            error_code="phone_at_capacity",
        )
