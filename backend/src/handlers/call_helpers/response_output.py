import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from src.ai.control import ControlOutcome
from src.ai.tool_call_parsing import (
    FILE_SEARCH_TOOL_NAME,
    contains_code_fence,
    contains_inline_tool_call,
    contains_realtime_tool_leak,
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
from src.handlers.call_helpers.turn_patience import RU_UNFINISHED_CONJUNCTIONS, RU_UNFINISHED_PREPOSITIONS

logger = logging.getLogger(__name__)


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
    contaminated: bool = False
    playback: SpeechPlayback | None = None
    audio_admitted: bool = False
    recovery_started: bool = False
    item_id: str | None = None
    provisional: bool = False
    dispatched_tool: bool = False
    control: ControlOutcome | None = None


class TurnVerdictEnum(StrEnum):
    COMPLETE = "complete"
    EMPTY = "empty"
    FABRICATED = "fabricated"
    TRUNCATED = "truncated"
    CANCELLED = "cancelled"
    DEADLINE_EXHAUSTED = "deadline_exhausted"


def ends_mid_sentence(text: str) -> bool:
    words = text.casefold().split()
    return len(words) > 1 and (words[-1] in RU_UNFINISHED_PREPOSITIONS or words[-1] in RU_UNFINISHED_CONJUNCTIONS)


@dataclass(frozen=True)
class ResponseOutput:
    text: str
    citations: list[dict]
    dispatched_tool: bool
    fabricated_result: bool = False
    status: CompletionStatusEnum = CompletionStatusEnum.COMPLETED
    failure: CompletionFailureReasonEnum | None = None

    @property
    def speech_cut(self) -> bool:
        return self.status in (
            CompletionStatusEnum.CANCELLED,
            CompletionStatusEnum.FAILED,
            CompletionStatusEnum.UNKNOWN,
        )

    def verdict(self, heard: bool, interrupted: bool) -> TurnVerdictEnum:
        if (
            self.status is CompletionStatusEnum.FAILED
            and self.failure is CompletionFailureReasonEnum.NATIVE_REPLY_DEADLINE_EXHAUSTED
        ):
            return TurnVerdictEnum.DEADLINE_EXHAUSTED
        if self.fabricated_result:
            return TurnVerdictEnum.FABRICATED
        if self.speech_cut:
            return TurnVerdictEnum.CANCELLED
        if (
            (self.status is CompletionStatusEnum.INCOMPLETE or (self.text and ends_mid_sentence(self.text)))
            and heard
            and not interrupted
        ):
            return TurnVerdictEnum.TRUNCATED
        if self.produced_real_turn(heard):
            return TurnVerdictEnum.COMPLETE
        return TurnVerdictEnum.EMPTY

    def produced_real_turn(self, heard: bool) -> bool:
        return ((heard and not self.speech_cut) or self.dispatched_tool) and not self.fabricated_result

    def answered_the_caller(self, heard: bool) -> bool:
        return (
            heard
            and self.status is CompletionStatusEnum.COMPLETED
            and not self.dispatched_tool
            and not self.fabricated_result
        )


def dead_turn_recovery_command() -> dict:
    return {"type": "response.create"}


ROUTE_RECOVERY_INSTRUCTIONS = (
    f"Переключения не произошло. Скажи только: «{ROUTE_UNAVAILABLE_LINE}» и жди ответа. "
    "Не отвечай на предыдущий вопрос, не называй цены, не обещай передать сообщение или перезвонить."
)


def route_recovery_command() -> dict:
    return {
        "type": "response.create",
        "response": {"tool_choice": "none", "instructions": ROUTE_RECOVERY_INSTRUCTIONS},
    }


def control_reply_command(continue_answer: bool) -> dict:
    return {"type": "response.create", "response": {"tool_choice": "none", "continue_answer": continue_answer}}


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


KB_ALREADY_HEARD_HEADING = "СОБЕСЕДНИК УЖЕ УСЛЫШАЛ ОТ ТЕБЯ:"
MIDSTREAM_CONTINUE_INSTRUCTIONS = (
    "Твой ответ оборвался на полуслове — собеседник услышал только начало. Договори ответ до конца "
    "СВОИМИ словами: продолжи ровно с того места, где оборвалось, НЕ повторяя уже сказанное и не "
    "здороваясь заново."
)


def midstream_continue_command(already_heard: str) -> dict:
    parts = [MIDSTREAM_CONTINUE_INSTRUCTIONS]
    if already_heard.strip():
        parts.append(f"{KB_ALREADY_HEARD_HEADING}\n{already_heard.strip()}")
    return {
        "type": "response.create",
        "response": {"tool_choice": "none", "instructions": "\n\n".join(parts)},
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
    tools: ToolClassification,
    dispatch_tool_call: Callable[[dict], Awaitable[None]],
    log_id: str = "",
) -> ResponseOutput:
    output_items = completion.output
    had_structured_call = False
    dispatched_real_tool = False

    async def dispatch_unless_server_side(call: dict) -> None:
        nonlocal dispatched_real_tool
        if completion.status is not CompletionStatusEnum.COMPLETED or (call.get("name") or "") == FILE_SEARCH_TOOL_NAME:
            return
        dispatched_real_tool = True
        await dispatch_tool_call(call)

    for item in output_items:
        if item.get("type") in ("function_call", "tool_call"):
            had_structured_call = True
            await dispatch_unless_server_side(item)

        for content in item.get("content") or []:
            ctype = content.get("type")
            if ctype in ("tool_call", "function_call"):
                had_structured_call = True
                await dispatch_unless_server_side(content)

    citations = extract_file_citations(output_items)
    full_text = extract_response_text(output_items)

    invalid_speech = (
        contains_inline_tool_call(full_text)
        or contains_code_fence(full_text)
        or contains_realtime_tool_leak(full_text, tools.names)
    )
    fabricated = (
        (contains_tool_result_tag(full_text) or contains_spoken_json_object(full_text))
        and not had_structured_call
        and not invalid_speech
    )
    if fabricated:
        logger.warning(f"{log_id} - fabricated tool result in speech (no tool was called)")
    visible = visible_response_text(full_text, tools.names)
    leaked_names = [n for n in tools.names if n in visible]
    if leaked_names:
        logger.warning(f"{log_id} - tool name leaked into transcript (unrecovered): {sorted(leaked_names)}")
    return ResponseOutput(
        visible,
        citations,
        dispatched_real_tool,
        fabricated,
        CompletionStatusEnum.FAILED if invalid_speech and not had_structured_call else completion.status,
        completion.failure,
    )
