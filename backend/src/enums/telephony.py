from enum import StrEnum

from src.enums.common import CountryCodeEnum


class TelephonyProviderEnum(StrEnum):
    LIVEKIT = "livekit"


class TelephonyCarrierEnum(StrEnum):
    EXOLVE = "exolve"


class CallbackDestinationEnum(StrEnum):
    CURRENT_LINE = "current_line"
    ALTERNATE = "alternate"
    UNCHANGED = "unchanged"


class CallbackRequestEnum(StrEnum):
    ABSENT = "absent"
    ACTIVE = "active"
    CONFIRMED = "confirmed"
    WITHDRAWN = "withdrawn"


class ControlAction(StrEnum):
    STAY = "stay"
    ROUTE = "route"
    END = "end"
    ESCALATE = "escalate"


class SideActionEnum(StrEnum):
    SCHEDULE_CALLBACK = "schedule_callback"
    CANCEL_CALLBACK = "cancel_callback"
    OPT_OUT = "opt_out"


class CallerIntentEnum(StrEnum):
    UNKNOWN = "unknown"
    QUESTION = "question"
    HOLD = "hold"
    ASIDE = "aside"
    OTHER = "other"


class ConversationSpeechEnum(StrEnum):
    REQUIRED = "required"
    ANSWER_ONLY = "answer_only"
    OPTIONAL = "optional"


REGION_CARRIERS: dict[CountryCodeEnum, TelephonyCarrierEnum] = {CountryCodeEnum.RU: TelephonyCarrierEnum.EXOLVE}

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
    UNKNOWN_NUMBER = "unknown_number"
    INACTIVE_NUMBER = "inactive_number"
    NO_ASSISTANT = "no_assistant"
    ASSISTANT_NOT_FOUND = "assistant_not_found"
    BILLING_INACTIVE = "billing_inactive"


class CallSessionStatusEnum(StrEnum):
    CONNECTING = "connecting"
    ACTIVE = "active"
    ENDED = "ended"
    FAILED = "failed"
    STALE = "stale"


class PhoneUnavailableReasonEnum(StrEnum):
    NO_PHONES_CONFIGURED = "no_phones_configured"


class PhoneNumberSourceEnum(StrEnum):
    PROVIDER_RENTED = "provider_rented"
    BYOC_SIP = "byoc_sip"
    BYOC_FORWARDING = "byoc_forwarding"


BILLABLE_RENTED_SOURCES = (
    PhoneNumberSourceEnum.PROVIDER_RENTED,
    PhoneNumberSourceEnum.BYOC_FORWARDING,
)


class PhoneNumberStatusEnum(StrEnum):
    PROVISIONING = "provisioning"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    POOLED = "pooled"
    RELEASED = "released"
    FAILED = "failed"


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
    NO_ANSWER = "no_answer"
    BUSY = "busy"
    DIAL_REJECTED = "dial_rejected"
    DIAL_UNAVAILABLE = "dial_unavailable"
    SIP_TRUNK_FAILURE = "sip_trunk_failure"
    ASSISTANT_REQUEST = "assistant_request"
    HEARTBEAT_TIMEOUT = "heartbeat_timeout"
    MEDIA_LOST = "media_lost"
    UNKNOWN = "unknown"


class AudioSourceEnum(StrEnum):
    CALLER = "caller"
    ASSISTANT = "assistant"
    OPERATOR = "operator"


class MessageKindEnum(StrEnum):
    SPEECH = "speech"
    WHISPER = "whisper"
    HANDOVER = "handover"
    HANDOFF = "handoff"
    HANDOVER_FAILED = "handover_failed"
    INTERNAL = "internal"
    ACTION = "action"


class TurnPlacementEnum(StrEnum):
    INFERRED = "inferred"
    NEW_TURN = "new_turn"
    OPEN_TURN = "open_turn"


class TranscriptScopeEnum(StrEnum):
    ITEM = "item"
    CUMULATIVE = "cumulative"


class SpeakerEnum(StrEnum):
    CALLER = "caller"
    ASSISTANT = "assistant"
    OPERATOR = "operator"
    TOOL_CALL = "tool_call"
    SYSTEM = "system"


class ExcerptSpeakerEnum(StrEnum):
    CALLER = "caller"
    ASSISTANT = "assistant"
    OPERATOR = "operator"


class MessageRoleEnum(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class MessageContentTypeEnum(StrEnum):
    INPUT_TEXT = "input_text"
    OUTPUT_TEXT = "output_text"


class SentimentEnum(StrEnum):
    POSITIVE = "positive"
    NEUTRAL = "neutral"
    NEGATIVE = "negative"


class CallOutcomeEnum(StrEnum):
    RESOLVED = "resolved"
    PARTIAL = "partial"
    UNRESOLVED = "unresolved"
    NO_CONNECTION = "no_connection"
    ERROR = "error"
    ANALYSIS_FAILED = "analysis_failed"


class CallSearchFieldEnum(StrEnum):
    PHONE = "phone"
    ASSISTANT = "assistant"
    SUMMARY = "summary"
    TRANSCRIPT = "transcript"
