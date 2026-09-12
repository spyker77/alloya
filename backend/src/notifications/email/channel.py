import logging

from src.enums.notification import NotificationChannelKindEnum, NotificationEnrollmentEnum
from src.infrastructure.email import send_email
from src.notifications.base import ChannelSpec, NotificationDeliveryError, NotificationPayload
from src.services.email import render_notification_email

logger = logging.getLogger(__name__)


async def send(destination: str, payload: NotificationPayload) -> bool:
    if not destination:
        raise NotificationDeliveryError("email destination is empty")
    html = payload.body_html or render_notification_email(payload.subject, payload.body_text, payload.link)
    success = await send_email(to=destination, subject=payload.subject, html=html)
    if not success:
        logger.warning(
            f"notification_email_delivery_failed: event={payload.event.value} recipient={destination}",
        )
    return success


SPEC = ChannelSpec(
    kind=NotificationChannelKindEnum.EMAIL,
    name_i18n_key="notifications_channel_email_name",
    description_i18n_key="notifications_channel_email_description",
    enrollment=NotificationEnrollmentEnum.NONE,
    sender=send,
)
