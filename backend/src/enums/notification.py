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
    # Keep short — each event needs a stable rendering contract across every channel adapter.
    NEW_CALL = "new_call"
    DAILY_DIGEST = "daily_digest"
    # Renewal invoice issued and awaiting a wire — the SUCCESS path, not dunning.
    BILLING_INVOICE_ISSUED = "billing_invoice_issued"
    # Dunning: renewal charge failed → PAST_DUE. Includes retry count + next retry date.
    BILLING_PAST_DUE = "billing_past_due"
    # Terminal dunning: retries exhausted, subscription auto-cancelled.
    BILLING_CANCELLED = "billing_cancelled"
    # Prepaid continuity: balance dropped low while spending overage — top up before calls stop.
    BALANCE_LOW = "balance_low"
