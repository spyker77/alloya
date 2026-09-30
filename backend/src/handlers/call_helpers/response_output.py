import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from src.ai.control import ControlOutcome
from src.ai.prompt_assembler import KB_DENIAL_PATTERN
from src.ai.tool_call_parsing import (
    FILE_SEARCH_TOOL_NAME,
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
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum, ResponseCompletion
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
    NARRATED_SEARCH = "narrated_search"
    FABRICATED = "fabricated"
    TRUNCATED = "truncated"
    CANCELLED = "cancelled"


def ends_mid_sentence(text: str) -> bool:
    words = text.casefold().split()
    return len(words) > 1 and (words[-1] in RU_UNFINISHED_PREPOSITIONS or words[-1] in RU_UNFINISHED_CONJUNCTIONS)


@dataclass(frozen=True)
class ResponseOutput:
    text: str
    citations: list[dict]
    dispatched_tool: bool
    narrated_search: bool
    refused_write: bool = False
    fabricated_result: bool = False
    status: CompletionStatusEnum = CompletionStatusEnum.COMPLETED

    @property
    def speech_cut(self) -> bool:
        return self.status in (
            CompletionStatusEnum.CANCELLED,
            CompletionStatusEnum.FAILED,
            CompletionStatusEnum.UNKNOWN,
        )

    def verdict(self, heard: bool, interrupted: bool) -> TurnVerdictEnum:
        if self.narrated_search:
            return TurnVerdictEnum.NARRATED_SEARCH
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
        return (
            ((heard and not self.speech_cut) or self.dispatched_tool)
            and not self.narrated_search
            and not self.refused_write
            and not self.fabricated_result
        )

    def answered_the_caller(self, heard: bool) -> bool:
        return (
            heard
            and self.status is CompletionStatusEnum.COMPLETED
            and not self.dispatched_tool
            and not self.narrated_search
            and not self.refused_write
            and not self.fabricated_result
        )

    def denied_the_knowledge_base(self) -> bool:
        return bool(KB_DENIAL_PATTERN.search(self.text))


DEAD_TURN_RECOVERY_INSTRUCTIONS = (
    "Продолжи разговор вслух — коротко и живой речью. Учитывай уже сказанное: короткая реплика может быть "
    "понятным ответом или просьбой повторить. Если непонятен один фрагмент, уточни только его; "
    "незаконченную мысль дай договорить, не повторяя весь вопрос. Если вопрос ясен — сразу ответь тем, "
    "что уже знаешь, без общего предложения помощи в конце. НЕ ищи в базе знаний, НЕ вызывай "
    "инструменты, НЕ пиши теги, JSON или названия инструментов. Не обещай передать вопрос менеджеру или перезвонить."
)


def dead_turn_recovery_command(native_turns: bool) -> dict:
    if native_turns:
        return {"type": "response.create"}
    return {
        "type": "response.create",
        "response": {"tool_choice": "none", "instructions": DEAD_TURN_RECOVERY_INSTRUCTIONS},
    }


ROUTE_RECOVERY_INSTRUCTIONS = (
    f"Переключения не произошло. Скажи только: «{ROUTE_UNAVAILABLE_LINE}» и жди ответа. "
    "Не отвечай на предыдущий вопрос, не называй цены, не обещай передать сообщение или перезвонить."
)


def route_recovery_command() -> dict:
    return {
        "type": "response.create",
        "response": {"tool_choice": "none", "instructions": ROUTE_RECOVERY_INSTRUCTIONS},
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


KB_DEAD_TURN_RECOVERY_INSTRUCTIONS = (
    "Ответь собеседнику на его последний вопрос вслух. Сначала МОЛЧА выполни поиск по базе знаний и отвечай "
    "ТОЛЬКО найденными фактами, одним-тремя предложениями. Не проговаривай вызов инструмента, не пиши теги, "
    "JSON или названия инструментов. Никогда не начинай ответ с «Я узнал», «Я узнала», «Я нашёл», «Я нашла», «Согласно базе» — "
    "сразу называй сам факт, как будто знаешь его всегда. Если в базе знаний ничего подходящего нет — честно "
    "скажи, чего именно не знаешь. "
)
KB_DEAD_TURN_NO_MATCH_WITH_OPERATOR = (
    "Если вопрос без человека не решить и собеседник ещё не отказался от перевода, предложи соединить с оператором."
)
KB_DEAD_TURN_NO_MATCH_WITHOUT_OPERATOR = (
    "Не обещай уточнять у коллег. Предлагай другой вариант только по задаче собеседника, если он от него не отказался."
)


def kb_dead_turn_recovery_command(can_transfer_to_human: bool) -> dict:
    tail = KB_DEAD_TURN_NO_MATCH_WITH_OPERATOR if can_transfer_to_human else KB_DEAD_TURN_NO_MATCH_WITHOUT_OPERATOR
    return {
        "type": "response.create",
        "response": {"tool_choice": "auto", "instructions": KB_DEAD_TURN_RECOVERY_INSTRUCTIONS + tail},
    }


KB_GROUNDED_FACTS_HEADING = "ФАКТЫ ИЗ БАЗЫ ЗНАНИЙ:"
KB_GROUNDED_RECOVERY_INSTRUCTIONS = (
    "Ответь собеседнику вслух на его последний вопрос, опираясь ТОЛЬКО на факты из базы знаний выше — они уже "
    "найдены, искать больше не нужно. Одно-три предложения, живой речью, с конкретными цифрами и "
    "названиями из этих фактов. Если фактов больше, чем помещается в три предложения, — назови главное, "
    "сохрани существенные условия и не добавляй вопрос ради продолжения разговора. "
    "Не говори, что у тебя нет информации. Не проговаривай поиск, не пиши "
    "теги, JSON или названия инструментов. Никогда не начинай ответ с «Я узнал», «Я узнала», «Я нашёл», «Я нашла», «Согласно базе» "
    "— сразу называй сам факт, как будто знаешь его всегда."
)


KB_ALREADY_HEARD_HEADING = "СОБЕСЕДНИК УЖЕ УСЛЫШАЛ ОТ ТЕБЯ:"
KB_CONTINUE_RULE = (
    "Собеседник уже услышал текст ниже — он мог оборваться на полуслове. НЕ повторяй его: продолжи "
    "с того места, где он оборвался, и договори ответ до конца. Если он уже полный — просто коротко "
    "предложи помощь дальше."
)


TOOL_RESULT_HEADING = "РЕЗУЛЬТАТ ИНСТРУМЕНТА (уже выполнен, вызывать заново не нужно):"
TOOL_GROUNDED_RECOVERY_INSTRUCTIONS = (
    "Ответь собеседнику вслух на его последний вопрос, опираясь ТОЛЬКО на результат инструмента выше — "
    "он уже выполнен по-настоящему. Одно-три предложения, живой речью, с конкретными цифрами и названиями "
    "из результата. Не проговаривай вызовы, не пиши теги, JSON или названия инструментов. Не начинай с "
    "«Результат:», «По данным запроса», «Система вернула» — говори как человек, который только что "
    "посмотрел: естественно и сразу по сути."
)


def _grounded_recovery_command(instructions: str, evidence: str, already_heard: str) -> dict:
    parts = [instructions]
    if already_heard.strip():
        parts.append(f"{KB_CONTINUE_RULE}\n\n{KB_ALREADY_HEARD_HEADING}\n{already_heard.strip()}")
    return {
        "type": "response.create",
        "response": {"tool_choice": "none", "evidence": evidence, "instructions": "\n\n".join(parts)},
    }


def tool_grounded_recovery_command(result_text: str, already_heard: str) -> dict:
    return _grounded_recovery_command(
        TOOL_GROUNDED_RECOVERY_INSTRUCTIONS,
        f"{TOOL_RESULT_HEADING}\n{result_text}",
        already_heard,
    )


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


def kb_grounded_recovery_command(facts: str, already_heard: str) -> dict:
    return _grounded_recovery_command(
        KB_GROUNDED_RECOVERY_INSTRUCTIONS,
        f"{KB_GROUNDED_FACTS_HEADING}\n{facts}",
        already_heard,
    )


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

    narrated_server_tool = False
    refused_write = False
    if not had_structured_call:
        visible, leaked = extract_realtime_tool_leak(full_text, tools.names)
        if leaked is not None:
            full_text = visible
            if (leaked.name or "") == FILE_SEARCH_TOOL_NAME:
                narrated_server_tool = True
                logger.info(f"{log_id} - Narrated file_search (not executed) → re-driving the model to search")
            elif (leaked.name or "") in tools.writes:
                refused_write = True
                if (leaked.name or "") in tools.unknown:
                    logger.warning(f"{log_id} - refused NARRATED unclassified tool: {leaked.name}")
                else:
                    logger.error(f"{log_id} - refused NARRATED external write: {leaked.name}")
            else:
                logger.info(f"{log_id} - Recovered leaked tool call: {leaked.name}")
                await dispatch_unless_server_side(
                    {"name": leaked.name, "arguments": leaked.arguments, "call_id": leaked.call_id}
                )

    machinery_spoken = contains_tool_result_tag(full_text) or contains_spoken_json_object(full_text)
    fabricated = machinery_spoken and not had_structured_call and not dispatched_real_tool and not narrated_server_tool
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
        narrated_server_tool,
        refused_write,
        fabricated,
        completion.status,
    )
