import logging
from enum import StrEnum

logger = logging.getLogger(__name__)

COMPENSATION_PREFIX = "COMPENSATION"


class CompensationEnum(StrEnum):
    CLIP_RESUMED = "clip_resumed"
    CLIP_RESUME_SKIPPED = "clip_resume_skipped"
    ASIDE_HELD = "aside_held"
    ASIDE_CHECK_IN = "aside_check_in"
    ENDPOINT_UNCERTAIN = "endpoint_uncertain"
    WORDLESS_TURN_RETRACTED = "wordless_turn_retracted"
    PROVISIONAL_TURN_RETRACTED = "provisional_turn_retracted"
    TRANSCRIPT_AMBIGUOUS = "transcript_ambiguous"
    TRANSCRIPT_RECOVERY_LIMIT = "transcript_recovery_limit"
    TRANSCRIPT_RECOVERY_BRIEF = "transcript_recovery_brief"
    HOLD_GRANTED = "hold_granted"
    END_CANCELLED_BY_CALLER = "end_cancelled_by_caller"
    END_UNCONFIRMED = "end_unconfirmed"
    ESCALATE_CANCELLED_BY_CALLER = "escalate_cancelled_by_caller"
    CALLBACK_CANCELLED = "callback_cancelled"
    CALLBACK_READBACK_REQUIRED = "callback_readback_required"
    CALLBACK_CONFIRMATION_REQUESTED = "callback_confirmation_requested"
    CALLBACK_READBACK_ADOPTED = "callback_readback_adopted"
    CALLBACK_BOOKED_ON_HANGUP = "callback_booked_on_hangup"
    CALLBACK_BOOKED_AT_END = "callback_booked_at_end"
    CONTROL_PLANE_OUTAGE = "control_plane_outage"
    OPT_OUT = "opt_out"
    TOOL_LEAK_INLINE_MARKER = "tool_leak_inline_marker"
    TOOL_LEAK_RESULT_TAG = "tool_leak_result_tag"
    TOOL_LEAK_CODE_FENCE = "tool_leak_code_fence"
    TOOL_LEAK_NARRATED = "tool_leak_narrated"
    TOOL_LEAK_JSON_SPEECH = "tool_leak_json_speech"
    TOOL_RESULT_FABRICATED = "tool_result_fabricated"
    PROVIDER_MIDSTREAM_STALL = "provider_midstream_stall"
    PROVIDER_TRUNCATED_DONE = "provider_truncated_done"
    RESPONSE_OWED = "response_owed"
    OWED_REPLY_REDRIVEN = "owed_reply_redriven"
    RESPONSE_OWED_RECONNECT = "response_owed_reconnect"
    DEAD_TURN_REPROMPT = "dead_turn_reprompt"
    DEAD_TURN_ESCALATED = "dead_turn_escalated"
    PROVIDER_CANCELLED_RESPONSE = "provider_cancelled_response"
    SESSION_ABANDONED = "session_abandoned"
    CALLER_AUDIO_REPLAYED = "caller_audio_replayed"
    IDLE_REENGAGE = "idle_reengage"
    IDLE_OWED_TURN = "idle_owed_turn"
    POST_SWAP_REPLY_FALLBACK = "post_swap_reply_fallback"
    SESSION_ACK_FALLBACK = "session_ack_fallback"
    INVARIANT_MACHINERY_COMMITTED = "invariant_machinery_committed"
    INVARIANT_OVERLAPPING_INJECTION = "invariant_overlapping_injection"
    INVARIANT_REMEDY_ON_ANSWERED = "invariant_remedy_on_answered"


INVARIANT_KINDS = frozenset(
    {
        CompensationEnum.INVARIANT_MACHINERY_COMMITTED,
        CompensationEnum.INVARIANT_OVERLAPPING_INJECTION,
        CompensationEnum.INVARIANT_REMEDY_ON_ANSWERED,
    }
)


def record_compensation(label: str, kind: CompensationEnum, why: str) -> None:
    level = logging.ERROR if kind in INVARIANT_KINDS else logging.WARNING
    logger.log(level, f"{COMPENSATION_PREFIX} {kind.value} - {label} {why}")
