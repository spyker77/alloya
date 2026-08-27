from enum import StrEnum


class TelephonyProviderEnum(StrEnum):
    LIVEKIT = "livekit"


DEFAULT_TELEPHONY_PROVIDER = TelephonyProviderEnum.LIVEKIT


class CallStatusEnum(StrEnum):
    SCHEDULED = "scheduled"
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    ERROR = "error"


CALL_TERMINAL_STATUSES = frozenset(
    {
        CallStatusEnum.COMPLETED,
        CallStatusEnum.CANCELLED,
        CallStatusEnum.REJECTED,
        CallStatusEnum.ERROR,
    }
)


class CallDirectionEnum(StrEnum):
    OUTGOING = "outgoing"
    INCOMING = "incoming"


class InboundCallErrorEnum(StrEnum):
    UNKNOWN_NUMBER = "unknown_number"  # called number not in our system
    INACTIVE_NUMBER = "inactive_number"  # number exists but is disabled
    NO_ASSISTANT = "no_assistant"  # number exists but has no assistant configured
    ASSISTANT_NOT_FOUND = "assistant_not_found"  # assistant was deleted or not found
    BILLING_INACTIVE = "billing_inactive"  # workspace has no active subscription / billing


class CallSessionStatusEnum(StrEnum):
    CONNECTING = "connecting"  # call initiated, waiting for carrier connection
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
    PROVISIONING = "provisioning"  # we're calling the provider's API
    ACTIVE = "active"  # in service, can route calls
    SUSPENDED = "suspended"  # renewal failed; held during 30-day grace before release
    POOLED = "pooled"  # reclaimed into the platform pool (no workspace); claimable with no setup fee
    RELEASED = "released"  # detached / no longer billable
    FAILED = "failed"  # provider rejected; customer must fix and retry


class CallSignatureStatusEnum(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"


class CallSignatureTypeEnum(StrEnum):
    BASIC = "basic"
    EXTENDED = "extended"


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
    MEDIA_LOST = "media_lost"  # the media leg just vanished
    UNKNOWN = "unknown"  # fallback for unexpected cases


class AudioSourceEnum(StrEnum):
    CALLER = "caller"  # the near side of the tape
    ASSISTANT = "assistant"  # far side; replaced by the operator once a handover completes
    OPERATOR = "operator"  # far side, after a handover


class MessageKindEnum(StrEnum):
    SPEECH = "speech"  # a real conversational turn from the caller or the assistant
    WHISPER = "whisper"  # supervisor instruction injected mid-call
    HANDOVER = "handover"  # the caller was passed to a human; content is the number dialled
    HANDOFF = "handoff"  # the caller was passed to another assistant; content is its name
    HANDOVER_FAILED = "handover_failed"  # a transfer was attempted and did not connect
    INTERNAL = "internal"  # tool output, lifecycle and failsafe lines — never shown to a customer


class TurnPlacementEnum(StrEnum):
    INFERRED = "inferred"
    NEW_TURN = "new_turn"
    OPEN_TURN = "open_turn"


class SpeakerEnum(StrEnum):
    CALLER = "caller"
    ASSISTANT = "assistant"
    OPERATOR = "operator"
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
