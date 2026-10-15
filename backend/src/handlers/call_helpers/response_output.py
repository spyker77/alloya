import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from src.ai.control import ControlOutcome
from src.ai.tool_call_parsing import (
    contains_spoken_json_object,
    contains_tool_result_tag,
    extract_realtime_tool_leak,
    heal_excision_seam,
    strip_code_fences,
    strip_narrated_tags,
    strip_spoken_json_blobs,
    strip_tool_result_tags,
    visible_prefix_len,
)
from src.handlers.call_helpers.lines import ROUTE_UNAVAILABLE_LINE
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.response_lifecycle import (
    CompletionFailureReasonEnum,
    CompletionStatusEnum,
    ResponseCompletion,
)
from src.handlers.call_helpers.speech_playback import SpeechPlayback
from src.handlers.call_helpers.tool_classification import ToolClassification


class ResponsePurposeEnum(StrEnum):
    ANSWER = "answer"
    CONTROL = "control"


@dataclass(slots=True)
class ResponseOrigin:
    generation: int
    caller_turn: int
    tools: ToolClassification
    purpose: ResponsePurposeEnum
    retired: bool = False
    history: MessageInput | None = None
    history_sequence: int | None = None
    history_task: asyncio.Task[None] | None = None
    completion_status: CompletionStatusEnum | None = None
    failure: CompletionFailureReasonEnum | None = None
    playback: SpeechPlayback | None = None
    audio_admitted: bool = False
    recovery_started: bool = False
    item_id: str | None = None
    provisional: bool = False
    dispatched_tool: bool = False
    control: ControlOutcome | None = None
    caller_source: tuple[int, str] | None = None


class TurnVerdictEnum(StrEnum):
    COMPLETE = "complete"
    EMPTY = "empty"
    CANCELLED = "cancelled"
    DEADLINE_EXHAUSTED = "deadline_exhausted"


@dataclass(frozen=True)
class ResponseOutput:
    text: str
    citations: list[dict]
    dispatched_tool: bool
    status: CompletionStatusEnum = CompletionStatusEnum.COMPLETED
    failure: CompletionFailureReasonEnum | None = None

    @property
    def speech_cut(self) -> bool:
        return self.status in (
            CompletionStatusEnum.CANCELLED,
            CompletionStatusEnum.FAILED,
            CompletionStatusEnum.UNKNOWN,
            CompletionStatusEnum.INCOMPLETE,
        )

    def verdict(self, heard: bool) -> TurnVerdictEnum:
        if (
            self.status is CompletionStatusEnum.FAILED
            and self.failure is CompletionFailureReasonEnum.NATIVE_REPLY_DEADLINE_EXHAUSTED
        ):
            return TurnVerdictEnum.DEADLINE_EXHAUSTED
        if self.status is CompletionStatusEnum.INCOMPLETE:
            return TurnVerdictEnum.EMPTY
        if self.speech_cut:
            return TurnVerdictEnum.CANCELLED
        if self.produced_real_turn(heard):
            return TurnVerdictEnum.COMPLETE
        return TurnVerdictEnum.EMPTY

    def produced_real_turn(self, heard: bool) -> bool:
        return (heard and not self.speech_cut) or self.dispatched_tool

    def answered_the_caller(self, heard: bool) -> bool:
        return heard and self.status is CompletionStatusEnum.COMPLETED and not self.dispatched_tool


def dead_turn_recovery_command() -> dict:
    return {"type": "response.create"}


def route_recovery_command() -> dict:
    return {
        "type": "response.create",
        "response": {"tool_choice": "none", "control_line": ROUTE_UNAVAILABLE_LINE},
    }


def control_reply_command() -> dict:
    return {"type": "response.create", "response": {"tool_choice": "none"}}


ENDPOINT_UNCERTAIN_INSTRUCTIONS = (
    "Пауза достигла предела ожидания, но это не доказывает, что мысль собеседника оборвалась. "
    "Учитывай всю реплику и предыдущий разговор. На понятный законченный вопрос ответь по существу. "
    "Если мысль действительно не закончена, коротко предложи продолжить и дай договорить; "
    "не додумывай за собеседника и не отвечай на ещё не заданный вопрос."
)


def endpoint_uncertain_command() -> dict:
    return {
        "type": "response.create",
        "response": {"tool_choice": "auto", "instructions": ENDPOINT_UNCERTAIN_INSTRUCTIONS},
    }


def extract_file_citations(output_items: Sequence[dict]) -> list[dict]:
    citations: list[dict] = []
    seen: set[str] = set()
    for item in output_items:
        for content in item.get("content", []) or []:
            for ann in content.get("annotations") or []:
                if ann.get("type") != "file_citation":
                    continue
                file_id = ann.get("file_id")
                if not file_id or file_id in seen:
                    continue
                seen.add(file_id)
                citations.append({"file_id": file_id, "filename": ann.get("filename", "")})
    return citations


def extract_response_text(output_items: Sequence[dict]) -> str:
    transcripts: list[str] = []
    for item in output_items:
        for content in item.get("content") or []:
            if content.get("type") == "output_audio" and "transcript" in content:
                transcripts.append(content["transcript"])
            elif content.get("type") == "output_text" and "text" in content:
                transcripts.append(content["text"])
    return heal_excision_seam(" ".join(t.strip() for t in transcripts if t and t.strip()))


def visible_response_text(text: str, tool_names: frozenset[str]) -> str:
    if contains_tool_result_tag(text) or contains_spoken_json_object(text):
        text = text[: visible_prefix_len(text)].rstrip()
    visible, _ = extract_realtime_tool_leak(text, tool_names)
    return strip_spoken_json_blobs(strip_narrated_tags(strip_tool_result_tags(strip_code_fences(visible))))


async def process_response_output(
    completion: ResponseCompletion,
    dispatch_tool_call: Callable[[dict], Awaitable[None]],
) -> ResponseOutput:
    dispatched_real_tool = False
    if completion.status is CompletionStatusEnum.COMPLETED:
        for item in completion.output:
            if item.get("type") == "function_call":
                await dispatch_tool_call(item)
                dispatched_real_tool = True
    return ResponseOutput(
        extract_response_text(completion.output),
        extract_file_citations(completion.output),
        dispatched_real_tool,
        completion.status,
        completion.failure,
    )
