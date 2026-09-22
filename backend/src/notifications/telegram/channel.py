import logging
from html import escape

from src.config import CONFIG
from src.enums.notification import NotificationChannelKindEnum, NotificationEnrollmentEnum
from src.notifications.base import (
    ChannelSpec,
    NotificationConfigError,
    NotificationDeliveryError,
    NotificationPayload,
)
from src.notifications.telegram.client import TelegramBotClient

logger = logging.getLogger(__name__)


def _render_html(payload: NotificationPayload) -> str:
    parts: list[str] = []
    if payload.subject:
        parts.append(f"<b>{escape(payload.subject)}</b>")
    if payload.body_text:
        parts.append(escape(payload.body_text))
    if payload.link:
        href = escape(payload.link, quote=True)
        parts.append(f'<a href="{href}">Открыть в аллоя</a>')
    return "\n\n".join(parts)


async def send(destination: str, payload: NotificationPayload) -> bool:
    if not destination:
        raise NotificationDeliveryError("telegram destination (chat_id) is empty")
    if not CONFIG.TELEGRAM_BOT_TOKEN:
        raise NotificationConfigError("TELEGRAM_BOT_TOKEN is not configured")

    client = TelegramBotClient(bot_token=CONFIG.TELEGRAM_BOT_TOKEN, proxy_url=CONFIG.TELEGRAM_PROXY_URL)
    text = _render_html(payload)
    await client.send_message(chat_id=destination, text=text, parse_mode="HTML")
    return True


SPEC = ChannelSpec(
    kind=NotificationChannelKindEnum.TELEGRAM,
    name_i18n_key="notifications_channel_telegram_name",
    description_i18n_key="notifications_channel_telegram_description",
    enrollment=NotificationEnrollmentEnum.BOT_DEEP_LINK,
    sender=send,
)
