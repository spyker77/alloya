from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from src.enums.notification import (
    NotificationCategoryEnum,
    NotificationChannelKindEnum,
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
    # Channels ignore fields they can't render: Telegram uses body_text + link,
    # email prefers body_html and falls back to body_text.
    event: NotificationEventEnum
    subject: str
    body_text: str
    body_html: str | None = None
    link: str | None = None
    facts: NotificationFacts = NotificationFacts()


@dataclass(frozen=True)
class VerificationStartResult:
    # Deep link the user taps to launch the bot with an opaque token;
    # /start trades the token for a chat id, completing the binding.
    deep_link: str
    bot_username: str
    expires_in_seconds: int


# Sender returns True when upstream accepted the delivery. Failures MUST be raised, not returned silently.
ChannelSender = Callable[[str, NotificationPayload], Awaitable[bool]]


@dataclass(frozen=True)
class ChannelSpec:
    # Each adapter under src/notifications/<kind>/ exposes a SPEC constant listed in CHANNELS.
    kind: NotificationChannelKindEnum
    name_i18n_key: str
    description_i18n_key: str
    requires_enrollment: bool  # False for EMAIL (auto-bound), True for chat-bot kinds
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
