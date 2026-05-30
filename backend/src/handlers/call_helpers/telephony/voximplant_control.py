import logging

import httpx

from src.config import CONFIG

logger = logging.getLogger(__name__)

HTTP_TIMEOUT = 10.0


class VoximplantControlClient:
    async def terminate_call(self, call_sid: str) -> bool:
        # call_sid must be the media_session_access_url (or a Voximplant call
        # session ID from which the URL is derived).
        try:
            if not CONFIG.VOXIMPLANT_API_KEY_ID:
                logger.warning("Missing Voximplant credentials, cannot terminate call")
                return False

            if call_sid.startswith("http"):
                async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
                    resp = await client.post(call_sid, json={"command": "hangup"})
                    resp.raise_for_status()
                return True

            logger.warning(
                f"Voximplant terminate_call received a non-URL call_sid ({call_sid}). Ensure the VoxEngine scenario exposes media_session_access_url.",
            )
            return False

        except Exception:
            logger.exception(f"Error terminating Voximplant call {call_sid}")
            return False

    async def transfer_call(self, call_sid: str, to_number: str) -> bool:
        try:
            if not call_sid.startswith("http"):
                logger.warning(f"transfer_call requires media_session_access_url, got: {call_sid}")
                return False

            async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
                resp = await client.post(call_sid, json={"command": "transfer", "to_number": to_number})
                resp.raise_for_status()
            return True
        except Exception:
            logger.exception(f"Error transferring Voximplant call {call_sid}")
            return False
