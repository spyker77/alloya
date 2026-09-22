from enum import StrEnum


class NotificationChannelKindEnum(StrEnum):
    EMAIL = "email"
    TELEGRAM = "telegram"
    MAX = "max"
    PUSH = "push"


class NotificationEnrollmentEnum(StrEnum):
    NONE = "none"
    BOT_DEEP_LINK = "bot_deep_link"
    BROWSER = "browser"


class NotificationChannelStatusEnum(StrEnum):
    PENDING = "pending"
    EXPIRED = "expired"
    ACTIVE = "active"
    DISABLED = "disabled"
    ERROR = "error"


class NotificationCategoryEnum(StrEnum):
    TRANSACTIONAL = "transactional"
    ACTIVITY = "activity"


class NotificationEventEnum(StrEnum):
    NEW_CALL = "new_call"
    DAILY_DIGEST = "daily_digest"
    BILLING_INVOICE_ISSUED = "billing_invoice_issued"
    BILLING_RENEWED = "billing_renewed"
    BILLING_PAST_DUE = "billing_past_due"
    BILLING_CANCELLED = "billing_cancelled"
    BALANCE_LOW = "balance_low"
    PHONE_SUSPENDED = "phone_suspended"
    PHONE_RELEASED = "phone_released"
    PARTNER_TIER_PROMOTED = "partner_tier_promoted"
