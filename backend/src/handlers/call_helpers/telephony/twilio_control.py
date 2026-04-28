import logging

from twilio.twiml.voice_response import VoiceResponse

from src.config import CONFIG
from src.enums.telephony import TwilioCallStatusEnum
from src.infrastructure.twilio import get_twilio_client

logger = logging.getLogger(__name__)


class TwilioControlClient:
    async def terminate_call(self, call_sid: str) -> bool:
        try:
            if not (CONFIG.TWILIO_AUTH_SID and CONFIG.TWILIO_AUTH_TOKEN and CONFIG.TWILIO_ACCOUNT_SID):
                logger.warning("Missing Twilio credentials, cannot terminate call via API")
                return False

            client = get_twilio_client()
            await client.calls(call_sid).update_async(status=TwilioCallStatusEnum.COMPLETED)
            return True
        except Exception:
            logger.exception(f"Error terminating Twilio call {call_sid}")
            return False

    async def transfer_call(self, call_sid: str, to_number: str) -> bool:
        try:
            response = VoiceResponse()
            dial = response.dial()
            dial.number(to_number)

            client = get_twilio_client()
            await client.calls(call_sid).update_async(twiml=str(response))
            return True
        except Exception:
            logger.exception(f"Error transferring call {call_sid}")
            return False

    async def send_dtmf(self, call_sid: str, digits: str) -> bool:
        try:
            client = get_twilio_client()
            await client.calls(call_sid).update_async(
                method="POST",
                twiml=f'<Response><Play digits="{digits}"/></Response>',
            )
            return True
        except Exception:
            logger.exception(f"Error sending DTMF for call {call_sid}")
            return False

    async def send_sms(self, from_number: str, to_number: str, body: str) -> str | None:
        try:
            client = get_twilio_client()
            message = await client.messages.create_async(to=to_number, from_=from_number, body=body)
            return message.sid
        except Exception:
            logger.exception("Error sending SMS")
            return None
