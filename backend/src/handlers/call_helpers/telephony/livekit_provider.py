from src.handlers.call_helpers.telephony.voximplant_provider import VoximplantProvider


# The rtc bridge speaks the same wire protocol as the VoxEngine WS scenario, so call.py needs no
# LiveKit-specific media code. Its own type so the protocol can diverge later without touching Voximplant.
class LiveKitProvider(VoximplantProvider):
    pass
