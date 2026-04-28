"""Twilio inbound HTTP webhook adapter.

Twilio's webhook protocol is fixed by Twilio: ``application/x-www-form-urlencoded``
body with ``From`` / ``To`` / ``CallSid`` fields, signed via ``X-Twilio-Signature``,
and the response must be TwiML XML. We don't get to redesign any of it.
This adapter is the place where that protocol stops mattering — everything
upstream (route handler, service layer) sees only the normalized
``InboundCallWebhook`` shape.

Signature validation uses Twilio's official ``RequestValidator``, which
re-derives the HMAC by concatenating ``url + sorted(form_params) + auth_token``.
We pass the *full* incoming URL including scheme + host + query — Twilio
signs whatever URL it actually called, so any reverse-proxy rewrite
(Caddy stripping ``X-Forwarded-Proto`` etc.) MUST be configured to leave
the URL Twilio sees intact, or the signature won't match.
"""

import logging

from fastapi import HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse
from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import Connect, VoiceResponse

from src.config import CONFIG
from src.handlers.call_helpers.telephony.base import InboundCallWebhook

logger = logging.getLogger(__name__)


class TwilioWebhookAdapter:
    """``TelephonyWebhookAdapter`` implementation for Twilio voice webhooks."""

    async def verify_signature(self, request: Request) -> bool:
        # Production deployments MUST configure ``TWILIO_AUTH_TOKEN``. In
        # local dev / tests it can be empty — the adapter logs a single
        # warning and lets the request through (so the harness still works
        # without faking signatures).
        if not CONFIG.TWILIO_AUTH_TOKEN:
            logger.warning(
                "Twilio webhook signature check skipped — TWILIO_AUTH_TOKEN is not set. "
                "Configure it in production to prevent webhook spoofing."
            )
            return True

        signature = request.headers.get("X-Twilio-Signature", "")
        if not signature:
            return False

        # Twilio signs ``url + sorted(form_kv_pairs)``. ``str(request.url)``
        # is what Starlette parsed from the request line + Host header,
        # which is what Twilio sees on the wire (assuming Caddy preserves
        # the original Host).
        form = await request.form()
        params = {key: str(value) for key, value in form.items()}

        validator = RequestValidator(CONFIG.TWILIO_AUTH_TOKEN)
        return validator.validate(str(request.url), params, signature)

    async def parse_inbound(self, request: Request) -> InboundCallWebhook:
        form = await request.form()
        called = str(form.get("To", "")).strip()
        caller = str(form.get("From", "")).strip()
        session_id = str(form.get("CallSid", "")).strip()

        # Twilio always sends all three for a voice call. Anything missing
        # means we're being called by something pretending to be Twilio,
        # or Twilio's contract changed without a heads-up — both warrant a
        # 400 with a clear hint rather than a 500 deeper down.
        missing = [name for name, value in (("To", called), ("From", caller), ("CallSid", session_id)) if not value]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Missing required Twilio webhook field(s): {', '.join(missing)}",
            )

        return InboundCallWebhook(called=called, caller=caller, session_id=session_id)

    def build_success_response(self, *, call_id: str, ws_url: str, host: str) -> Response:
        # Twilio reads the TwiML and acts on it: ``<Connect><Stream/>`` opens
        # a Media Streams WebSocket from Twilio's network into our backend.
        # ``ws_url`` is already a wss:// URL — Twilio will use it verbatim.
        response = VoiceResponse()
        connect = Connect()
        connect.stream(url=ws_url)
        response.append(connect)
        return HTMLResponse(content=str(response), media_type="application/xml")

    def build_rejection_response(self, *, error_code: str, message: str) -> Response:
        # Twilio's contract is "speak this, then hang up". The end user
        # hears the message; ``error_code`` is for our logs only.
        response = VoiceResponse()
        response.say(message, language="ru-RU")
        response.hangup()
        return HTMLResponse(content=str(response), media_type="application/xml")

    def build_queued_response(self, *, workspace_id: str, host: str) -> Response:
        # Twilio's TwiML ``<Enqueue>`` parks the caller in a named queue;
        # the wait-handler URL plays hold music + redirects when capacity
        # frees up. Mirrors the previous handler's behaviour exactly.
        response = VoiceResponse()
        response.enqueue(
            f"workspace_{workspace_id}",
            wait_url=f"https://{host}/api/webhook/queue/{workspace_id}/wait",
            wait_url_method="POST",
        )
        return HTMLResponse(content=str(response), media_type="application/xml")
