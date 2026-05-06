import logging
from html import escape

from src.enums.notification import NotificationChannelKindEnum
from src.infrastructure.email import send_email
from src.notifications.base import (
    ChannelSpec,
    NotificationDeliveryError,
    NotificationPayload,
)

logger = logging.getLogger(__name__)


def _render_fallback_html(payload: NotificationPayload) -> str:
    # UniSender requires HTML — wrap plain text, preserve line breaks, add CTA if link.
    body = escape(payload.body_text).replace("\n", "<br>")
    cta = ""
    if payload.link:
        href = escape(payload.link, quote=True)
        cta = (
            f'<p style="margin-top:24px;"><a href="{href}" '
            f'style="display:inline-block;padding:10px 18px;background:#111827;color:#fff;'
            f'text-decoration:none;border-radius:6px;">Открыть в аллоя</a></p>'
        )
    return (
        '<div style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;'
        'font-size:15px;line-height:1.5;color:#111827;">'
        f"{body}{cta}"
        "</div>"
    )


async def send(destination: str, payload: NotificationPayload) -> bool:
    if not destination:
        raise NotificationDeliveryError("email destination is empty")
    html = payload.body_html or _render_fallback_html(payload)
    success = await send_email(to=destination, subject=payload.subject, html=html)
    if not success:
        logger.warning(
            "notification_email_delivery_failed: event=%s recipient=%s",
            payload.event.value,
            destination,
        )
    return success


SPEC = ChannelSpec(
    kind=NotificationChannelKindEnum.EMAIL,
    name_i18n_key="notifications_channel_email_name",
    description_i18n_key="notifications_channel_email_description",
    requires_enrollment=False,
    sender=send,
)
