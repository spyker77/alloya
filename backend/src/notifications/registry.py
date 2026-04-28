from src.enums.notification import NotificationChannelKindEnum
from src.notifications.base import ChannelSpec
from src.notifications.email.channel import SPEC as _EMAIL_SPEC
from src.notifications.max.channel import SPEC as _MAX_SPEC
from src.notifications.telegram.channel import SPEC as _TELEGRAM_SPEC

CHANNELS: dict[NotificationChannelKindEnum, ChannelSpec] = {
    NotificationChannelKindEnum.EMAIL: _EMAIL_SPEC,
    NotificationChannelKindEnum.TELEGRAM: _TELEGRAM_SPEC,
    NotificationChannelKindEnum.MAX: _MAX_SPEC,
}
