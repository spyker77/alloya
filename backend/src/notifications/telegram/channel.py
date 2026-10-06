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
from src.notifications.telegram.client import TELEGRAM_TEXT_LENGTH, TelegramBotClient

logger = logging.getLogger(__name__)

SUBJECT_TEXT_LENGTH = 256
DETAILS_LINK_TEXT = "Открыть в аллоя"


def _text_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _bounded_text(text: str, limit: int, suffix: str) -> str:
    if _text_length(text) <= limit:
        return text
    remaining = max(0, limit - _text_length(suffix))
    return text.encode("utf-16-le")[: remaining * 2].decode("utf-16-le", errors="ignore").rstrip() + suffix


def _render_html(payload: NotificationPayload) -> str:
    parts: list[str] = []
    subject = _bounded_text(payload.subject, SUBJECT_TEXT_LENGTH, "…")
    remaining = TELEGRAM_TEXT_LENGTH
    if payload.subject:
        parts.append(f"<b>{escape(subject)}</b>")
        remaining -= _text_length(subject) + 2
    if payload.link:
        remaining -= _text_length(DETAILS_LINK_TEXT) + 2
    if payload.body_text:
        suffix = "…\n\nПолный итог — по ссылке" if payload.link else "…\n\nПоказана часть сообщения"
        parts.append(escape(_bounded_text(payload.body_text, remaining, suffix)))
    if payload.link:
        href = escape(payload.link, quote=True)
        parts.append(f'<a href="{href}">{DETAILS_LINK_TEXT}</a>')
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
