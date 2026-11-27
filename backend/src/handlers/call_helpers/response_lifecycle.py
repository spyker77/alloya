from dataclasses import dataclass
from enum import StrEnum

from src.ai.control import ControlOutcome


class CompletionStatusEnum(StrEnum):
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    CANCELLED = "cancelled"
    FAILED = "failed"
    UNKNOWN = "unknown"


class CancellationReasonEnum(StrEnum):
    TURN_DETECTED = "turn_detected"
    CLIENT = "client_cancelled"
    OTHER = "other"


class CompletionFailureReasonEnum(StrEnum):
    NATIVE_REPLY_DEADLINE_EXHAUSTED = "native_reply_deadline_exhausted"
    SPEECH_SYNTHESIS_FAILED = "speech_synthesis_failed"
    GENERATION_FAILED_AFTER_AUDIO = "generation_failed_after_audio"
    GENERATION_PROVIDERS_EXHAUSTED = "generation_providers_exhausted"


KNOWN_STATUSES = frozenset(status.value for status in CompletionStatusEnum)
CANCELLATION_REASONS = {
    "turn_detected": CancellationReasonEnum.TURN_DETECTED,
    "client_cancelled": CancellationReasonEnum.CLIENT,
}


@dataclass(slots=True)
class ReplyRequestOrigin:
    generation: int
    caller_turn: int


@dataclass(frozen=True, slots=True)
class ResponseStart:
    response_id: str | None
    origin: ReplyRequestOrigin | None


@dataclass(frozen=True, slots=True)
class ResponseCompletion:
    response_id: str | None
    status: CompletionStatusEnum
    cancellation: CancellationReasonEnum | None
    output: tuple[dict, ...]
    usage: dict
    error: str | None
    control: ControlOutcome | None = None
    failure: CompletionFailureReasonEnum | None = None

    @property
    def has_output(self) -> bool:
        return bool(self.output)

    @property
    def item_shapes(self) -> tuple[tuple[str | None, str | None, str | None], ...]:
        return tuple((item.get("type"), item.get("name"), item.get("status")) for item in self.output)


def parse_completion(event: dict) -> ResponseCompletion:
    body = event.get("response") or {}
    raw_status = body.get("status")
    status = CompletionStatusEnum(raw_status) if raw_status in KNOWN_STATUSES else CompletionStatusEnum.UNKNOWN
    details = body.get("status_details") or {}
    cancellation = None
    if status is CompletionStatusEnum.CANCELLED:
        cancellation = CANCELLATION_REASONS.get(details.get("reason"), CancellationReasonEnum.OTHER)
    error = details.get("error")
    if not error:
        error = None
    elif isinstance(error, dict):
        error = str(error.get("message") or error.get("code") or error)
    else:
        error = str(error)
    output = tuple(item for item in body.get("output") or () if isinstance(item, dict))
    usage = body.get("usage") or {}
    failure = next(
        (
            reason
            for reason in CompletionFailureReasonEnum
            if status is CompletionStatusEnum.FAILED and details.get("reason") == reason
        ),
        None,
    )
    return ResponseCompletion(body.get("id"), status, cancellation, output, dict(usage), error, failure=failure)
