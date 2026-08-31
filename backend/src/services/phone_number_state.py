import logging

from src.enums.telephony import PhoneNumberStatusEnum
from src.models.phone_number import PhoneNumber
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

CUSTOMER_VISIBLE_STATUSES = frozenset(
    {
        PhoneNumberStatusEnum.ACTIVE,
        PhoneNumberStatusEnum.SUSPENDED,
        PhoneNumberStatusEnum.FAILED,
        PhoneNumberStatusEnum.RELEASED,
    }
)


def set_phone_status(phone: PhoneNumber, to_status: PhoneNumberStatusEnum, reason: str) -> bool:
    if phone.status == to_status:
        return False

    previous = phone.status
    phone.status = to_status
    phone.status_changed_at = utcnow()
    phone.status_reason = reason[:255]
    logger.info(f"Phone {phone.id} {previous.value} → {to_status.value} ({reason})")
    return True
