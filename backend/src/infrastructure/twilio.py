from twilio.http.async_http_client import AsyncTwilioHttpClient
from twilio.rest import Client

from src.config import CONFIG

_twilio_http_client: AsyncTwilioHttpClient | None = None
_twilio_client: Client | None = None


def get_twilio_client() -> Client:
    global _twilio_client, _twilio_http_client
    if _twilio_client is None:
        _twilio_http_client = AsyncTwilioHttpClient()
        _twilio_client = Client(
            CONFIG.TWILIO_AUTH_SID,
            CONFIG.TWILIO_AUTH_TOKEN,
            account_sid=CONFIG.TWILIO_ACCOUNT_SID,
            http_client=_twilio_http_client,
        )
    return _twilio_client


async def close_twilio_client() -> None:
    global _twilio_client, _twilio_http_client
    if _twilio_http_client is not None:
        # ``session`` is created lazily on first request — if the app shuts
        # down before any Twilio call goes out, session is still None.
        if _twilio_http_client.session is not None:
            await _twilio_http_client.session.close()
        _twilio_http_client = None
        _twilio_client = None
