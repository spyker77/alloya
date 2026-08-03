import aiohttp
from livekit import api

from src.config import CONFIG

LIVEKIT_API_TIMEOUT_S = 60


def livekit_api() -> api.LiveKitAPI:
    # Fresh per use — the caller closes it (it holds a connection), so this is a factory, not a cached
    # singleton like the other provider clients.
    return api.LiveKitAPI(
        url=CONFIG.LIVEKIT_API_URL,
        api_key=CONFIG.LIVEKIT_API_KEY,
        api_secret=CONFIG.LIVEKIT_API_SECRET,
        timeout=aiohttp.ClientTimeout(total=LIVEKIT_API_TIMEOUT_S),
    )
