import logging
from collections import Counter, defaultdict
from enum import StrEnum

logger = logging.getLogger(__name__)

COMPENSATION_PREFIX = "COMPENSATION"


class CompensationEnum(StrEnum):
    KB_NATIVE_SEARCH_SKIPPED = "kb_native_search_skipped"
    KB_DEAD_TURN = "kb_dead_turn"
    KB_UNSEARCHED_DENIAL = "kb_unsearched_denial"
    TOOL_LEAK_INLINE_MARKER = "tool_leak_inline_marker"
    TOOL_LEAK_RESULT_TAG = "tool_leak_result_tag"
    TOOL_LEAK_CODE_FENCE = "tool_leak_code_fence"
    TOOL_LEAK_NARRATED = "tool_leak_narrated"
    KB_CORRECTION_OUTCOME = "kb_correction_outcome"
    PROVIDER_ERROR_SWALLOWED = "provider_error_swallowed"
    RESPONSE_OWED = "response_owed"
    RESPONSE_OWED_RECONNECT = "response_owed_reconnect"
    DEAD_TURN_REPROMPT = "dead_turn_reprompt"
    EMPTY_TEXT_REPROMPT = "empty_text_reprompt"
    EMPTY_TEXT_RECONNECT = "empty_text_reconnect"
    PROVIDER_TRANSIENT_RECONNECT = "provider_transient_reconnect"
    GREETING_VAD_RESCUE = "greeting_vad_rescue"
    IDLE_REENGAGE = "idle_reengage"
    POST_SWAP_REPLY_FALLBACK = "post_swap_reply_fallback"
    SESSION_ACK_FALLBACK = "session_ack_fallback"


_counts: defaultdict[str, Counter] = defaultdict(Counter)


def record_compensation(label: str, kind: CompensationEnum, why: str) -> None:
    _counts[label][kind.value] += 1
    logger.warning(f"{COMPENSATION_PREFIX} {kind.value} - {label} {why}")


def drain_compensations(label: str) -> dict[str, int]:
    return dict(_counts.pop(label, Counter()))
