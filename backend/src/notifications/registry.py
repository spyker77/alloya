from src.enums.notification import (
    NotificationCategoryEnum,
    NotificationChannelKindEnum,
    NotificationEventEnum,
)
from src.notifications.base import ChannelSpec, EventSpec
from src.notifications.email.channel import SPEC as _EMAIL_SPEC
from src.notifications.max.channel import SPEC as _MAX_SPEC
from src.notifications.push.channel import SPEC as _PUSH_SPEC
from src.notifications.telegram.channel import SPEC as _TELEGRAM_SPEC

CHANNELS: dict[NotificationChannelKindEnum, ChannelSpec] = {
    NotificationChannelKindEnum.EMAIL: _EMAIL_SPEC,
    NotificationChannelKindEnum.TELEGRAM: _TELEGRAM_SPEC,
    NotificationChannelKindEnum.MAX: _MAX_SPEC,
    NotificationChannelKindEnum.PUSH: _PUSH_SPEC,
}


_TRANSACTIONAL = NotificationCategoryEnum.TRANSACTIONAL
_ACTIVITY = NotificationCategoryEnum.ACTIVITY

EVENTS: dict[NotificationEventEnum, EventSpec] = {
    spec.event: spec
    for spec in (
        EventSpec(NotificationEventEnum.NEW_CALL, _ACTIVITY),
        EventSpec(NotificationEventEnum.DAILY_DIGEST, _ACTIVITY),
        EventSpec(NotificationEventEnum.BILLING_INVOICE_ISSUED, _TRANSACTIONAL),
        EventSpec(NotificationEventEnum.BILLING_RENEWED, _TRANSACTIONAL),
        EventSpec(NotificationEventEnum.BILLING_PAST_DUE, _TRANSACTIONAL),
        EventSpec(NotificationEventEnum.BILLING_CANCELLED, _TRANSACTIONAL),
        EventSpec(NotificationEventEnum.BALANCE_LOW, _TRANSACTIONAL),
        EventSpec(NotificationEventEnum.PHONE_SUSPENDED, _TRANSACTIONAL),
        EventSpec(NotificationEventEnum.PHONE_RELEASED, _TRANSACTIONAL),
        EventSpec(NotificationEventEnum.PARTNER_TIER_PROMOTED, _TRANSACTIONAL),
    )
}


def event_spec(event: NotificationEventEnum) -> EventSpec:
    return EVENTS[event]
