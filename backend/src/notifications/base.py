from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from src.enums.notification import (
    NotificationCategoryEnum,
    NotificationChannelKindEnum,
    NotificationEnrollmentEnum,
    NotificationEventEnum,
)


@dataclass(frozen=True)
class NotificationFacts:
    call_id: UUID | None = None
    sentiment: str | None = None
    outcome: str | None = None
    direction: str | None = None
    duration_seconds: int | None = None


@dataclass(frozen=True)
class NotificationPayload:
    event: NotificationEventEnum
    subject: str
    body_text: str
    body_html: str | None = None
    link: str | None = None
    facts: NotificationFacts = NotificationFacts()


@dataclass(frozen=True)
class VerificationStartResult:
    deep_link: str
    bot_username: str
    expires_in_seconds: int


ChannelSender = Callable[[str, NotificationPayload], Awaitable[bool]]


@dataclass(frozen=True)
class ChannelSpec:
    kind: NotificationChannelKindEnum
    name_i18n_key: str
    description_i18n_key: str
    enrollment: NotificationEnrollmentEnum
    sender: ChannelSender


class NotificationError(Exception):
    pass


class NotificationConfigError(NotificationError):
    pass


class NotificationDeliveryError(NotificationError):
    pass


class NotificationAuthError(NotificationError):
    pass


@dataclass(frozen=True)
class EventSpec:
    event: NotificationEventEnum
    category: NotificationCategoryEnum

    @property
    def digestible(self) -> bool:
        return self.category is NotificationCategoryEnum.ACTIVITY
