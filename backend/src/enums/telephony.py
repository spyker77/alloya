from enum import StrEnum


class TelephonyProviderEnum(StrEnum):
    TWILIO = "twilio"
    VOXIMPLANT = "voximplant"
    LIVEKIT = "livekit"


class TwilioCallStatusEnum(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    BUSY = "busy"
    NO_ANSWER = "no-answer"  # Twilio wire value is hyphenated
    CANCELED = "canceled"


class CallStatusEnum(StrEnum):
    SCHEDULED = "scheduled"
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    ERROR = "error"


class CallDirectionEnum(StrEnum):
    OUTGOING = "outgoing"
    INCOMING = "incoming"


class InboundCallErrorEnum(StrEnum):
    UNKNOWN_NUMBER = "unknown_number"  # called number not in our system
    INACTIVE_NUMBER = "inactive_number"  # number exists but is disabled
    NO_ASSISTANT = "no_assistant"  # number exists but has no assistant configured
    ASSISTANT_NOT_FOUND = "assistant_not_found"  # assistant was deleted or not found
    PHONE_AT_CAPACITY = "phone_at_capacity"  # all concurrent call slots are in use
    BILLING_INACTIVE = "billing_inactive"  # workspace has no active subscription / billing


class CallSessionStatusEnum(StrEnum):
    CONNECTING = "connecting"  # call initiated, waiting for Twilio connection
    ACTIVE = "active"  # call in progress, receiving heartbeats
    ENDED = "ended"  # call ended normally
    FAILED = "failed"  # call failed (error during processing)
    STALE = "stale"  # no heartbeat received, marked by cleanup task


class PhoneUnavailableReasonEnum(StrEnum):
    NO_PHONES_CONFIGURED = "no_phones_configured"


class PhoneNumberSourceEnum(StrEnum):
    PROVIDER_RENTED = "provider_rented"  # we bought it from the voice platform
    BYOC_SIP = "byoc_sip"  # customer's existing SIP trunk attached to our platform
    BYOC_FORWARDING = "byoc_forwarding"  # customer keeps their carrier; calls forward to a number we own


BILLABLE_RENTED_SOURCES = (
    PhoneNumberSourceEnum.PROVIDER_RENTED,
    PhoneNumberSourceEnum.BYOC_FORWARDING,
)


class PhoneNumberStatusEnum(StrEnum):
    PENDING = "pending"  # awaiting customer info or test
    PROVISIONING = "provisioning"  # we're calling the provider's API
    ACTIVE = "active"  # in service, can route calls
    SUSPENDED = "suspended"  # renewal failed; held during 30-day grace before release
    RELEASING = "releasing"  # detach in flight
    RELEASED = "released"  # detached / no longer billable
    FAILED = "failed"  # provider rejected; customer must fix and retry


class SipTransportEnum(StrEnum):
    UDP = "udp"
    TCP = "tcp"
    TLS = "tls"


class EndCallReasonEnum(StrEnum):
    USER_HANGUP = "user_hangup"
    ASSISTANT_HANGUP = "assistant_hangup"
    MAX_DURATION_REACHED = "max_duration_reached"
    SILENCE_TIMEOUT = "silence_timeout"
    ERROR = "error"
    NO_ANSWER = "no_answer"  # outbound call rang out unanswered
    BUSY = "busy"  # outbound call hit a busy signal
    ASSISTANT_REQUEST = "assistant_request"  # assistant used end_call tool
    HEARTBEAT_TIMEOUT = "heartbeat_timeout"  # session became stale (no heartbeat)
    UNKNOWN = "unknown"  # fallback for unexpected cases


class SpeakerEnum(StrEnum):
    CALLER = "caller"
    ASSISTANT = "assistant"
    TOOL_CALL = "tool_call"
    SYSTEM = "system"


class MessageRoleEnum(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class SentimentEnum(StrEnum):
    POSITIVE = "positive"
    NEUTRAL = "neutral"
    NEGATIVE = "negative"


class CallOutcomeEnum(StrEnum):
    RESOLVED = "resolved"  # goal achieved (booked, confirmed, resolved, etc.)
    PARTIAL = "partial"  # progress, follow-up pending (callback requested, needs consult, etc.)
    UNRESOLVED = "unresolved"  # couldn't complete (not interested, unable to help, etc.)
    NO_CONNECTION = "no_connection"  # no answer, busy, voicemail, invalid number
    ERROR = "error"  # technical failure / timeout


class CallSearchFieldEnum(StrEnum):
    PHONE = "phone"
    ASSISTANT = "assistant"
    SUMMARY = "summary"
    TRANSCRIPT = "transcript"
