from enum import StrEnum


class TelephonyProviderEnum(StrEnum):
    TWILIO = "twilio"
    VOXIMPLANT = "voximplant"


class TwilioCallStatusEnum(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"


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
    VOICEMAIL_DETECTED = "voicemail_detected"
    ASSISTANT_REQUEST = "assistant_request"  # assistant used end_call tool
    HEARTBEAT_TIMEOUT = "heartbeat_timeout"  # session became stale (no heartbeat)
    UNKNOWN = "unknown"  # fallback for unexpected cases


class AnsweredByEnum(StrEnum):
    HUMAN = "human"
    MACHINE_START = "machine_start"
    MACHINE_END_BEEP = "machine_end_beep"
    MACHINE_END_SILENCE = "machine_end_silence"
    FAX = "fax"
    UNKNOWN = "unknown"


class AMDActionEnum(StrEnum):
    NONE = "none"
    CONTINUE = "continue"
    HANGUP = "hangup"
    HANGUP_FAILED = "hangup_failed"
    LEFT_MESSAGE = "left_message"
    LEAVE_MESSAGE_FAILED = "leave_message_failed"


class VoicemailActionEnum(StrEnum):
    HANGUP = "hangup"
    LEAVE_MESSAGE = "leave_message"
    CONTINUE = "continue"  # let AI handle it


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
    # Role-agnostic bucket for analytics. Free-text detail in Call.outcome_summary,
    # structured fields in Call.outcome_extracted_data.
    RESOLVED = "resolved"  # goal achieved (booked, confirmed, resolved, etc.)
    PARTIAL = "partial"  # progress, follow-up pending (callback requested, needs consult, etc.)
    UNRESOLVED = "unresolved"  # couldn't complete (not interested, unable to help, etc.)
    NO_CONNECTION = "no_connection"  # no answer, busy, voicemail, invalid number
    ERROR = "error"  # technical failure / timeout
