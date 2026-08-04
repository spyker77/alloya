import logging
from enum import StrEnum

logger = logging.getLogger(__name__)

COMPENSATION_PREFIX = "COMPENSATION"


class CompensationEnum(StrEnum):
    KB_DEAD_TURN = "kb_dead_turn"
    RESPONSE_OWED = "response_owed"
    RESPONSE_OWED_RECONNECT = "response_owed_reconnect"
    DEAD_TURN_REPROMPT = "dead_turn_reprompt"
    EMPTY_TEXT_REPROMPT = "empty_text_reprompt"
    EMPTY_TEXT_RECONNECT = "empty_text_reconnect"
    GREETING_VAD_RESCUE = "greeting_vad_rescue"
    IDLE_REENGAGE = "idle_reengage"
    POST_SWAP_REPLY_FALLBACK = "post_swap_reply_fallback"
    SESSION_ACK_FALLBACK = "session_ack_fallback"


def record_compensation(label: str, kind: CompensationEnum, detail: str = "") -> None:
    """Every workaround for a provider shortcoming reports here, so its share is countable and its
    retirement is observable. A compensation nobody can measure is a compensation nobody removes."""
    suffix = f" {detail}" if detail else ""
    logger.warning(f"{COMPENSATION_PREFIX} {kind.value} - {label}{suffix}")
