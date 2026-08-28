from enum import StrEnum


class NotificationChannelKindEnum(StrEnum):
    # Each kind self-registers under src/notifications/<kind>/. EMAIL auto-binds to account email;
    # TELEGRAM/MAX need an enrollment handshake (deep link → /start) to capture chat id.
    EMAIL = "email"
    TELEGRAM = "telegram"
    MAX = "max"


class NotificationChannelStatusEnum(StrEnum):
    PENDING = "pending"  # enrollment link issued, waiting for /start
    ACTIVE = "active"  # verified, deliveries enabled
    DISABLED = "disabled"  # user opted out
    ERROR = "error"  # upstream rejected destination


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
    PARTNER_TIER_PROMOTED = "partner_tier_promoted"
