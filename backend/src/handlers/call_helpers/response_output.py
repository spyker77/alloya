import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from src.ai.tool_call_parsing import (
    FILE_SEARCH_TOOL_NAME,
    extract_realtime_tool_leak,
    strip_code_fences,
    strip_narrated_control_tags,
    strip_tool_result_tags,
)
from src.handlers.call_helpers.tool_classification import ToolClassification

logger = logging.getLogger(__name__)

CUT_MARKER = "…"


@dataclass(frozen=True)
class ResponseOutput:
    text: str
    citations: list[dict]
    dispatched_tool: bool
    narrated_search: bool
    refused_write: bool = False

    def committable_text(self, heard: bool, interrupted: bool) -> str:
        if not heard:
            return ""
        return f"{self.text}{CUT_MARKER}" if interrupted and self.text else self.text

    def produced_real_turn(self, heard: bool) -> bool:
        return (heard or self.dispatched_tool) and not self.narrated_search and not self.refused_write

    def answered_the_caller(self, heard: bool) -> bool:
        return heard and not self.narrated_search and not self.refused_write


DEAD_TURN_RECOVERY_INSTRUCTIONS = (
    "Продолжи разговор вслух — коротко и живой речью. Если последняя реплика собеседника непонятна, "
    "слишком коротка или не закончена (например «а что», «ну», «и?»), дружелюбно переспроси, что именно "
    "его интересует. Если вопрос ясен — ответь кратко тем, что уже знаешь. НЕ ищи в базе знаний, НЕ вызывай "
    "инструменты, НЕ пиши теги, JSON или названия инструментов. Не обещай передать вопрос менеджеру или перезвонить."
)


def dead_turn_recovery_command() -> dict:
    return {
        "type": "response.create",
        "response": {"tool_choice": "none", "instructions": DEAD_TURN_RECOVERY_INSTRUCTIONS},
    }


KB_DEAD_TURN_RECOVERY_INSTRUCTIONS = (
    "Ответь собеседнику на его последний вопрос вслух. Сначала МОЛЧА выполни поиск по базе знаний и отвечай "
    "ТОЛЬКО найденными фактами, одним-тремя предложениями. Не проговаривай вызов инструмента, не пиши теги, "
    "JSON или названия инструментов. Если в базе знаний ничего подходящего нет — честно скажи об этом и "
    "предложи соединить с оператором."
)


def kb_dead_turn_recovery_command() -> dict:
    return {
        "type": "response.create",
        "response": {"tool_choice": "auto", "instructions": KB_DEAD_TURN_RECOVERY_INSTRUCTIONS},
    }


def extract_file_citations(output_items: list[dict]) -> list[dict]:
    # Yandex bundles annotations in response.completed; dedupe by file_id.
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


async def process_response_output(
    output_items: list[dict],
    tools: ToolClassification,
    dispatch_tool_call: Callable[[dict], Awaitable[None]],
    log_id: str = "",
) -> ResponseOutput:
    transcripts: list[str] = []
    had_structured_call = False
    dispatched_real_tool = False

    async def dispatch_unless_server_side(call: dict) -> None:
        nonlocal dispatched_real_tool
        if (call.get("name") or "") == FILE_SEARCH_TOOL_NAME:
            return
        dispatched_real_tool = True
        await dispatch_tool_call(call)

    for item in output_items:
        if item.get("type") in ("function_call", "tool_call"):
            had_structured_call = True
            await dispatch_unless_server_side(item)

        for content in item.get("content") or []:  # function_call items carry content=None, not absent
            ctype = content.get("type")
            if ctype == "output_audio" and "transcript" in content:
                transcripts.append(content["transcript"])
            elif ctype == "output_text" and "text" in content:
                transcripts.append(content["text"])
            elif ctype in ("tool_call", "function_call"):
                had_structured_call = True
                await dispatch_unless_server_side(content)

    citations = extract_file_citations(output_items)
    full_text = " ".join(t.strip() for t in transcripts if t and t.strip())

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
                dispatched_real_tool = True
                await dispatch_tool_call(
                    {"name": leaked.name, "arguments": leaked.arguments, "call_id": leaked.call_id}
                )

    visible = strip_narrated_control_tags(strip_tool_result_tags(strip_code_fences(full_text)))
    leaked_names = [n for n in tools.names if n in visible]
    if leaked_names:
        logger.warning(f"{log_id} - tool name leaked into transcript (unrecovered): {sorted(leaked_names)}")
    return ResponseOutput(visible, citations, dispatched_real_tool, narrated_server_tool, refused_write)
