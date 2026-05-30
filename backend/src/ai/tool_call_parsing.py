import logging
from dataclasses import dataclass
from uuid import uuid4

import orjson

from src.ai.tool_definitions import TRANSFER_TO_ASSISTANT_NAME

logger = logging.getLogger(__name__)

INLINE_TOOL_CALL_MARKER = "[TOOL_CALL_START]"
_INLINE_TOOL_CALL_END = "[TOOL_CALL_END]"


class RecoverableToolError(RuntimeError):
    pass


def is_unoffered_tool_error(error_text: str) -> bool:
    return "unexpected tool" in error_text.lower()


@dataclass(frozen=True)
class InlineToolCall:
    name: str
    call_id: str
    arguments: str  # JSON string


def contains_inline_tool_call(text: str) -> bool:
    return INLINE_TOOL_CALL_MARKER in text


def visible_prefix_len(text: str) -> int:
    # How many leading chars are safe to surface to the user: everything before a complete marker,
    # and not including a trailing fragment that could be a marker still arriving across deltas.
    idx = text.find(INLINE_TOOL_CALL_MARKER)
    if idx != -1:
        return idx
    for cut in range(len(INLINE_TOOL_CALL_MARKER) - 1, 0, -1):
        if text.endswith(INLINE_TOOL_CALL_MARKER[:cut]):
            return len(text) - cut
    return len(text)


def extract_inline_tool_calls(text: str) -> tuple[str, list[InlineToolCall]]:
    """Split inline tool-call markers out of assistant text. Returns (visible_text, calls)."""
    if INLINE_TOOL_CALL_MARKER not in text:
        return text, []

    visible, _, tail = text.partition(INLINE_TOOL_CALL_MARKER)
    calls: list[InlineToolCall] = []
    for segment in tail.split(INLINE_TOOL_CALL_MARKER):
        body = segment.split(_INLINE_TOOL_CALL_END, 1)[0].strip()
        if not body:
            continue
        name, _, raw_args = body.partition("\n")
        name = name.strip()
        if not name:
            continue
        raw_args = raw_args.strip()
        try:
            parsed = orjson.loads(raw_args) if raw_args else {}
        except orjson.JSONDecodeError:
            logger.warning(f"Inline tool call '{name}' has unparseable arguments: {raw_args!r}")
            parsed = {}
        calls.append(
            InlineToolCall(name=name, call_id=f"inline-{uuid4().hex[:12]}", arguments=orjson.dumps(parsed).decode())
        )

    return visible.rstrip(), calls


def _first_json_object(text: str) -> tuple[str, int, int] | None:
    # Locate the first balanced {...} (string-aware), returning (substring, start, end_exclusive).
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1], start, i + 1
    return None


def extract_realtime_tool_leak(text: str, known_tool_names: frozenset[str]) -> tuple[str, InlineToolCall | None]:
    """Recover a client tool call the realtime model leaked as text instead of a structured function_call.

    Yandex's realtime model, when it speaks in the same turn as it calls a tool, emits the call as bare
    text — `{"name":...,"arguments":...}`, `<tool_name>\\n{...args}`, or just `{"target":...}` — rather
    than a structured item. Returns (visible_text_without_leak, call_or_None). Only resolves to a call
    whose name is in known_tool_names, so natural speech containing braces won't false-positive.
    """
    found = _first_json_object(text)
    if found is None:
        return text, None
    blob, start, _ = found
    try:
        obj = orjson.loads(blob)
    except orjson.JSONDecodeError:
        return text, None
    if not isinstance(obj, dict):
        return text, None

    before = text[:start]
    name: str | None = None
    args: dict = {}

    if isinstance(obj.get("name"), str):  # {"name": ..., "arguments": ...} envelope
        name = obj["name"].strip()
        args = obj.get("arguments") if isinstance(obj.get("arguments"), dict) else {}
    else:
        preceding = before.strip().splitlines()
        last_line = preceding[-1].strip() if preceding else ""
        if last_line in known_tool_names:  # `<tool_name>\n{...args}`
            name = last_line
            before = "\n".join(preceding[:-1])
            args = obj
        elif "target" in obj and TRANSFER_TO_ASSISTANT_NAME in known_tool_names:  # bare transfer args
            name = TRANSFER_TO_ASSISTANT_NAME
            args = obj

    if not name or name not in known_tool_names:
        return text, None

    call = InlineToolCall(name=name, call_id=f"inline-{uuid4().hex[:12]}", arguments=orjson.dumps(args).decode())
    return before.rstrip(), call


def contains_realtime_tool_leak(text: str, known_tool_names: frozenset[str]) -> bool:
    if "{" not in text:
        return False
    return extract_realtime_tool_leak(text, known_tool_names)[1] is not None


@dataclass
class RealtimeLeakGuard:
    buffer: str = ""
    suppress_audio: bool = False

    def feed_text_delta(self, delta: str, tool_names: frozenset[str]) -> None:
        self.buffer += delta
        if not self.suppress_audio and contains_realtime_tool_leak(self.buffer, tool_names):
            self.suppress_audio = True

    def reset(self) -> None:
        self.buffer = ""
        self.suppress_audio = False
