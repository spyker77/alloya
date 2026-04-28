import logging

from fastapi import HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse
from twilio.request_validator import RequestValidator
from twilio.twiml.voice_response import Connect, VoiceResponse

from src.config import CONFIG
from src.handlers.call_helpers.telephony.base import InboundCallWebhook

logger = logging.getLogger(__name__)


class TwilioWebhookAdapter:
    async def verify_signature(self, request: Request) -> bool:
        if not CONFIG.TWILIO_AUTH_TOKEN:
            logger.warning(
                "Twilio webhook signature check skipped — TWILIO_AUTH_TOKEN is not set. "
                "Configure it in production to prevent webhook spoofing."
            )
            return True

        signature = request.headers.get("X-Twilio-Signature", "")
        if not signature:
            return False

        form = await request.form()
        params = {key: str(value) for key, value in form.items()}

        validator = RequestValidator(CONFIG.TWILIO_AUTH_TOKEN)
        return validator.validate(str(request.url), params, signature)

    async def parse_inbound(self, request: Request) -> InboundCallWebhook:
        form = await request.form()
        called = str(form.get("To", "")).strip()
        caller = str(form.get("From", "")).strip()
        session_id = str(form.get("CallSid", "")).strip()

        missing = [name for name, value in (("To", called), ("From", caller), ("CallSid", session_id)) if not value]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Missing required Twilio webhook field(s): {', '.join(missing)}",
            )

        return InboundCallWebhook(called=called, caller=caller, session_id=session_id)

    def build_success_response(self, *, call_id: str, ws_url: str, host: str) -> Response:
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
        response = VoiceResponse()
        response.enqueue(
            f"workspace_{workspace_id}",
            wait_url=f"https://{host}/api/webhook/queue/{workspace_id}/wait",
            wait_url_method="POST",
        )
        return HTMLResponse(content=str(response), media_type="application/xml")
