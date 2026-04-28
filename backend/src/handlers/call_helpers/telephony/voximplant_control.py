import logging

import httpx

from src.config import CONFIG

logger = logging.getLogger(__name__)
_HTTP_TIMEOUT = 10.0


class VoximplantControlClient:
    """Voximplant call control via HTTP API.

    For most operations the preferred path is sending a JSON control message
    through the live WebSocket to the VoxEngine scenario (see VoximplantProvider).
    This class covers scenarios where an HTTP side-channel is necessary
    (e.g. the WebSocket is already closed).
    """

    async def terminate_call(self, call_sid: str) -> bool:
        # call_sid must be the media_session_access_url (or a Voximplant call
        # session ID from which the URL is derived).
        try:
            if not CONFIG.VOXIMPLANT_API_KEY_ID:
                logger.warning("Missing Voximplant credentials, cannot terminate call")
                return False

            if call_sid.startswith("http"):
                async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
                    resp = await client.post(
                        call_sid,
                        json={"command": "hangup"},
                    )
                    resp.raise_for_status()
                return True

            logger.warning(
                "Voximplant terminate_call received a non-URL call_sid (%s). "
                "Ensure the VoxEngine scenario exposes media_session_access_url.",
                call_sid,
            )
            return False

        except Exception:
            logger.exception(f"Error terminating Voximplant call {call_sid}")
            return False

    async def transfer_call(self, call_sid: str, to_number: str) -> bool:
        try:
            if not call_sid.startswith("http"):
                logger.warning("transfer_call requires media_session_access_url, got: %s", call_sid)
                return False

            async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
                resp = await client.post(
                    call_sid,
                    json={"command": "transfer", "to_number": to_number},
                )
                resp.raise_for_status()
            return True
        except Exception:
            logger.exception(f"Error transferring Voximplant call {call_sid}")
            return False

    async def send_dtmf(self, call_sid: str, digits: str) -> bool:
        try:
            if not call_sid.startswith("http"):
                logger.warning("send_dtmf requires media_session_access_url, got: %s", call_sid)
                return False

            async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
                resp = await client.post(
                    call_sid,
                    json={"command": "dtmf", "digits": digits},
                )
                resp.raise_for_status()
            return True
        except Exception:
            logger.exception(f"Error sending DTMF for Voximplant call {call_sid}")
            return False

    async def send_sms(self, from_number: str, to_number: str, body: str) -> str | None:
        # Hits Management API /SendSmsMessage directly to avoid pulling in voximplant-apiclient.
        try:
            if not (CONFIG.VOXIMPLANT_API_KEY_ID and CONFIG.VOXIMPLANT_ACCOUNT_ID):
                logger.warning("Missing Voximplant credentials, cannot send SMS")
                return None

            async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
                resp = await client.post(
                    "https://api.voximplant.com/platform_api/SendSmsMessage",
                    data={
                        "account_id": CONFIG.VOXIMPLANT_ACCOUNT_ID,
                        "api_key": CONFIG.VOXIMPLANT_API_KEY_ID,
                        "source": from_number,
                        "destination": to_number,
                        "sms_body": body,
                    },
                )
                resp.raise_for_status()
                result = resp.json()
                return str(result.get("result", ""))

        except Exception:
            logger.exception("Error sending SMS")
            return None
