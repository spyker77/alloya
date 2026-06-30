from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.telephony import DEFAULT_TELEPHONY_PROVIDER
from src.handlers.call_helpers.telephony.factory import create_telephony_control
from src.models.call import Call
from src.models.phone_number import PhoneNumber


async def terminate_call_leg(db: AsyncSession, call: Call) -> bool:
    # Hang up the live media leg via the call's real provider (LiveKit room delete / Voximplant hangup).
    if call.phone_number_id is None:
        provider = DEFAULT_TELEPHONY_PROVIDER  # web/demo calls ride the platform LiveKit media path
    else:
        provider = (
            await db.execute(select(PhoneNumber.provider).where(PhoneNumber.id == call.phone_number_id))
        ).scalar_one_or_none() or DEFAULT_TELEPHONY_PROVIDER
    if not call.call_sid:
        return False
    return await create_telephony_control(provider).terminate_call(call.call_sid)
