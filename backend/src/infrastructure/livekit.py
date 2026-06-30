from livekit import api

from src.config import CONFIG


def livekit_api() -> api.LiveKitAPI:
    # Fresh per use — the caller closes it (it holds a connection), so this is a factory, not a cached
    # singleton like the other provider clients.
    return api.LiveKitAPI(
        url=CONFIG.LIVEKIT_API_URL,
        api_key=CONFIG.LIVEKIT_API_KEY,
        api_secret=CONFIG.LIVEKIT_API_SECRET,
    )
