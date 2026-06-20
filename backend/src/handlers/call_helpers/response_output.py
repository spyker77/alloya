import logging
from collections.abc import Awaitable, Callable

from src.ai.tool_call_parsing import extract_realtime_tool_leak, strip_tool_result_tags

logger = logging.getLogger(__name__)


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
    tool_names: frozenset[str],
    dispatch_tool_call: Callable[[dict], Awaitable[None]],
    log_id: str = "",
) -> tuple[str, list[dict]]:
    transcripts: list[str] = []
    had_structured_call = False

    for item in output_items:
        if item.get("type") in ("function_call", "tool_call"):
            had_structured_call = True
            await dispatch_tool_call(item)

        for content in item.get("content") or []:  # function_call items carry content=None, not absent
            ctype = content.get("type")
            if ctype == "output_audio" and "transcript" in content:
                transcripts.append(content["transcript"])
            elif ctype == "output_text" and "text" in content:
                transcripts.append(content["text"])
            elif ctype in ("tool_call", "function_call"):
                had_structured_call = True
                await dispatch_tool_call(content)

    citations = extract_file_citations(output_items)
    full_text = " ".join(t.strip() for t in transcripts if t and t.strip())

    if not had_structured_call:
        visible, leaked = extract_realtime_tool_leak(full_text, tool_names)
        if leaked is not None:
            full_text = visible
            logger.info(f"{log_id} - Recovered leaked tool call: {leaked.name}")
            await dispatch_tool_call({"name": leaked.name, "arguments": leaked.arguments, "call_id": leaked.call_id})

    visible = strip_tool_result_tags(full_text)
    leaked_names = [n for n in tool_names if n in visible]
    if leaked_names:
        logger.warning(f"{log_id} - tool name leaked into transcript (unrecovered): {sorted(leaked_names)}")
    return visible, citations
