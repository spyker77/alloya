import logging
from html import escape

from src.config import CONFIG
from src.enums.notification import NotificationChannelKindEnum
from src.notifications.base import (
    ChannelSpec,
    NotificationConfigError,
    NotificationDeliveryError,
    NotificationPayload,
)
from src.notifications.max.client import MaxBotClient

logger = logging.getLogger(__name__)


def _render_html(payload: NotificationPayload) -> str:
    # MAX supports only b/i/a/code. Same shape as Telegram for cross-adapter consistency.
    parts: list[str] = []
    if payload.subject:
        parts.append(f"<b>{escape(payload.subject)}</b>")
    if payload.body_text:
        parts.append(escape(payload.body_text))
    return "\n\n".join(parts)


async def send(destination: str, payload: NotificationPayload) -> bool:
    if not destination:
        raise NotificationDeliveryError("MAX destination (user_id) is empty")
    if not CONFIG.MAX_BOT_TOKEN:
        raise NotificationConfigError("MAX_BOT_TOKEN is not configured")

    client = MaxBotClient(bot_token=CONFIG.MAX_BOT_TOKEN)
    text = _render_html(payload)
    await client.send_message_to_user(
        user_id=destination,
        text=text,
        link_url=payload.link,
        link_label="Открыть в Аллоя",
        format_type="html",
    )
    return True


SPEC = ChannelSpec(
    kind=NotificationChannelKindEnum.MAX,
    name_i18n_key="notifications_channel_max_name",
    description_i18n_key="notifications_channel_max_description",
    requires_enrollment=True,
    sender=send,
)
