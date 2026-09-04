from src.handlers.call_helpers.telephony.livekit_control import LiveKitControlClient
from src.models.call import Call


async def terminate_call_leg(call: Call) -> bool:
    if not call.call_sid:
        return False
    return await LiveKitControlClient().terminate_call(call.call_sid)
