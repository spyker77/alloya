import logging
from dataclasses import dataclass
from uuid import uuid4

import orjson

from src.ai.tool_definitions import TRANSFER_TO_ASSISTANT_NAME

logger = logging.getLogger(__name__)

INLINE_TOOL_CALL_MARKER = "[TOOL_CALL_START]"
INLINE_TOOL_CALL_END = "[TOOL_CALL_END]"
CODE_FENCE = "```"


# TODO(yandex-quirk): the text→tool-call recovery in this module exists only because Yandex realtime
# narrates tool calls as TEXT instead of emitting structured function_calls. Track via the
# `realtime_tool_leak` telemetry (syntax=inline_marker | narrated_json | code_fence); delete each path
# + its tests once a newer model stops that narration. RecoverableToolError is general robustness — keep.


def record_leak(syntax: str, count: int = 1, detail: str | None = None) -> None:
    logger.info("realtime_tool_leak syntax=%s detail=%s count=%d", syntax, detail or "-", count)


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


def _hold_index(text: str, token: str) -> int:
    idx = text.find(token)
    if idx != -1:
        return idx
    for cut in range(len(token) - 1, 0, -1):
        if text.endswith(token[:cut]):
            return len(text) - cut
    return len(text)


def visible_prefix_len(text: str) -> int:
    cuts = [_hold_index(text, INLINE_TOOL_CALL_MARKER), _hold_index(text, CODE_FENCE)]
    for ch in ("[", "{"):
        idx = text.find(ch)
        cuts.append(idx if idx != -1 else len(text))
    return min(cuts)


# TODO(yandex-quirk): inline_marker — model wraps calls in [TOOL_CALL_START]…[TOOL_CALL_END].
def extract_inline_tool_calls(text: str) -> tuple[str, list[InlineToolCall]]:
    """Split inline tool-call markers out of assistant text. Returns (visible_text, calls)."""
    if INLINE_TOOL_CALL_MARKER not in text:
        return text, []

    visible, _, tail = text.partition(INLINE_TOOL_CALL_MARKER)
    calls: list[InlineToolCall] = []
    for segment in tail.split(INLINE_TOOL_CALL_MARKER):
        body = segment.split(INLINE_TOOL_CALL_END, 1)[0].strip()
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

    if calls:
        record_leak("inline_marker", count=len(calls))
    return visible.rstrip(), calls


def contains_code_fence(text: str) -> bool:
    return CODE_FENCE in text


# TODO(yandex-quirk): code_fence — model wraps tool calls / tokens in ``` fences.
def strip_code_fences(text: str) -> str:
    if CODE_FENCE not in text:
        return text
    record_leak("code_fence")
    out: list[str] = []
    rest = text
    while True:
        start = rest.find(CODE_FENCE)
        if start == -1:
            out.append(rest)
            break
        out.append(rest[:start])
        after = rest[start + len(CODE_FENCE) :]
        end = after.find(CODE_FENCE)
        if end == -1:
            break
        rest = after[end + len(CODE_FENCE) :]
    return "".join(out).strip()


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


def _classify_realtime_leak(
    text: str,
    known_tool_names: frozenset[str],
) -> tuple[str, InlineToolCall | None, str | None]:
    # TODO(yandex-quirk): narrated_json — recovers a tool call the model emitted as bare text.
    # Pure (no telemetry) so the per-delta leak guard can poll it cheaply. Yandex's realtime model,
    # when it speaks in the same turn as it calls a tool, emits the call as bare text — an
    # `{"name":...,"arguments":...}` envelope, a `<tool_name>\n{...args}` named line, or bare
    # `{"target":...}` transfer args. Returns (visible_text, call_or_None, syntax_detail). Only
    # resolves to a call whose name is known, so natural speech with braces won't false-positive.
    found = _first_json_object(text)
    if found is None:
        return text, None, None
    blob, start, _ = found
    try:
        obj = orjson.loads(blob)
    except orjson.JSONDecodeError:
        return text, None, None
    if not isinstance(obj, dict):
        return text, None, None

    before = text[:start]
    name: str | None = None
    args: dict = {}
    detail: str | None = None

    if isinstance(obj.get("name"), str):
        name = obj["name"].strip()
        args = obj.get("arguments") if isinstance(obj.get("arguments"), dict) else {}
        detail = "envelope"
    else:
        preceding = before.strip().splitlines()
        last_line = preceding[-1].strip().lstrip("[").strip() if preceding else ""
        if last_line in known_tool_names:
            name = last_line
            before = "\n".join(preceding[:-1])
            args = obj
            detail = "named_line"
        elif "target" in obj and TRANSFER_TO_ASSISTANT_NAME in known_tool_names:
            name = TRANSFER_TO_ASSISTANT_NAME
            args = obj
            detail = "bare_target"

    if not name or name not in known_tool_names:
        return text, None, None

    call = InlineToolCall(name=name, call_id=f"inline-{uuid4().hex[:12]}", arguments=orjson.dumps(args).decode())
    return before.rstrip(), call, detail


def extract_realtime_tool_leak(text: str, known_tool_names: frozenset[str]) -> tuple[str, InlineToolCall | None]:
    visible, call, detail = _classify_realtime_leak(text, known_tool_names)
    if call is not None:
        record_leak("narrated_json", detail=detail)
    return visible, call


def contains_realtime_tool_leak(text: str, known_tool_names: frozenset[str]) -> bool:
    if "{" not in text:
        return False
    return _classify_realtime_leak(text, known_tool_names)[1] is not None


@dataclass
class RealtimeLeakGuard:
    buffer: str = ""
    suppress_audio: bool = False

    def feed_text_delta(self, delta: str, tool_names: frozenset[str]) -> None:
        self.buffer += delta
        if not self.suppress_audio and (
            contains_realtime_tool_leak(self.buffer, tool_names) or contains_code_fence(self.buffer)
        ):
            self.suppress_audio = True

    def reset(self) -> None:
        self.buffer = ""
        self.suppress_audio = False
