import json
import logging
import re
from dataclasses import dataclass
from uuid import uuid4

import orjson

from src.ai.tool_definitions import END_CALL, SCHEDULE_CALLBACK, TRANSFER_TO_HUMAN
from src.handlers.call_helpers.compensation import CompensationEnum, record_compensation

logger = logging.getLogger(__name__)


JSON_SCANNER = json.JSONDecoder()

CODE_FENCE = "```"
INLINE_TOOL_CALL_MARKER = "[TOOL_CALL_START]"
INLINE_TOOL_CALL_END = "[TOOL_CALL_END]"
FILE_SEARCH_TOOL_NAME = "file_search"
TRANSFER_TO_ASSISTANT_TOOL_NAME = "transfer_to_assistant"

CONTROL_PLANE_TOOL_NAMES = frozenset(
    {
        END_CALL.name,
        TRANSFER_TO_HUMAN.name,
        SCHEDULE_CALLBACK.name,
        TRANSFER_TO_ASSISTANT_TOOL_NAME,
    }
)

TOOL_RESULT_TAG_RE = re.compile(r"</?tool_result>", re.IGNORECASE)
TOOL_RESULT_BLOCK_RE = re.compile(r"<tool_result>.*?</tool_result>", re.IGNORECASE | re.DOTALL)
LEAK_LABEL = "realtime tool leak"
NARRATED_TOOL_TAG_RE = re.compile(r"<\s*/?\s*([a-zA-Z][a-zA-Z0-9_]*)\s*/?\s*>")
NARRATED_QUERY_TAG_RE = re.compile(r"<[^<>]*?\bquery\s*=[^<>]*>", re.IGNORECASE)
TRUNCATED_CALL_RE = re.compile(r"(?P<name>[A-Za-z_][A-Za-z0-9_.-]*)\s*\{.*$", re.DOTALL)


class RecoverableToolError(RuntimeError):
    pass


def is_unoffered_tool_error(error_text: str) -> bool:
    t = error_text.lower()
    return "unexpected tool" in t or "unmatched tool call" in t


@dataclass(frozen=True)
class InlineToolCall:
    name: str
    call_id: str
    arguments: str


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
    for ch in ("[", "{", "<", "`"):
        idx = text.find(ch)
        cuts.append(idx if idx != -1 else len(text))
    return min(cuts)


def extract_inline_tool_calls(text: str) -> tuple[str, list[InlineToolCall]]:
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
        record_compensation(LEAK_LABEL, CompensationEnum.TOOL_LEAK_INLINE_MARKER, f"count={len(calls)}")
    return visible.rstrip(), calls


def contains_code_fence(text: str) -> bool:
    return CODE_FENCE in text


def contains_tool_result_tag(text: str) -> bool:
    return bool(TOOL_RESULT_TAG_RE.search(text))


def strip_tool_result_tags(text: str) -> str:
    if not contains_tool_result_tag(text):
        return text
    record_compensation(LEAK_LABEL, CompensationEnum.TOOL_LEAK_RESULT_TAG, "detail=-")
    text = TOOL_RESULT_BLOCK_RE.sub(" ", text)
    text = TOOL_RESULT_TAG_RE.sub(" ", text)
    return heal_excision_seam(text).strip()


def strip_code_fences(text: str) -> str:
    if CODE_FENCE not in text:
        return text
    record_compensation(LEAK_LABEL, CompensationEnum.TOOL_LEAK_CODE_FENCE, "detail=-")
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
    return heal_excision_seam(" ".join(out)).strip()


def _iter_json_objects(text: str):
    i = 0
    while (start := text.find("{", i)) != -1:
        try:
            _, end = JSON_SCANNER.raw_decode(text, start)
        except ValueError:
            i = start + 1
            continue
        yield text[start:end], start, end
        i = end


def _resolve_leaked_call(
    obj: dict,
    preceding: str,
    known_tool_names: frozenset[str],
) -> tuple[str | None, dict, str | None]:
    if isinstance(obj.get("name"), str):
        return obj["name"].strip(), (obj.get("arguments") if isinstance(obj.get("arguments"), dict) else {}), "envelope"
    lines = preceding.strip().splitlines()
    last_line = lines[-1].strip().lstrip("[").strip() if lines else ""
    if last_line in known_tool_names:
        return last_line, obj, "named_line"
    if (
        list(obj.keys()) == ["query"]
        and isinstance(obj.get("query"), str)
        and FILE_SEARCH_TOOL_NAME in known_tool_names
    ):
        return FILE_SEARCH_TOOL_NAME, obj, "bare_query"
    return None, {}, None


SEAM_WHITESPACE_RE = re.compile(r"[^\S\n]+")
SEAM_BEFORE_PUNCT_RE = re.compile(r" +([,.!?;:…»)])")
SEAM_AFTER_SENTENCE_RE = re.compile(r"([.!?…])([А-ЯЁA-Z])")


def heal_excision_seam(text: str) -> str:
    healed = SEAM_BEFORE_PUNCT_RE.sub(r"\1", SEAM_WHITESPACE_RE.sub(" ", text))
    return SEAM_AFTER_SENTENCE_RE.sub(r"\1 \2", healed)


def _clean_visible(before: str, name: str) -> str:
    before = TOOL_RESULT_TAG_RE.sub(" ", before)
    before = NARRATED_TOOL_TAG_RE.sub(" ", before)
    before = heal_excision_seam(before)
    before = before.split(INLINE_TOOL_CALL_MARKER)[0]
    lines = before.rstrip().splitlines()
    if lines and lines[-1].strip().lstrip("[").strip() == name:
        lines = lines[:-1]
    return "\n".join(lines).rstrip()


def strip_narrated_control_tags(text: str) -> str:
    if "<" not in text:
        return text
    excised = NARRATED_TOOL_TAG_RE.sub(lambda m: " " if m.group(1) in CONTROL_PLANE_TOOL_NAMES else m.group(0), text)
    return heal_excision_seam(excised).strip()


INLINE_MARKER_CALL_RE = re.compile(re.escape(INLINE_TOOL_CALL_MARKER) + r"\s*([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)


def _marker_call(text: str, known_tool_names: frozenset[str]) -> tuple[str, InlineToolCall] | None:
    m = INLINE_MARKER_CALL_RE.search(text)
    if m is None or m.group(1) not in known_tool_names:
        return None
    args: dict = {}
    rest = text[m.end() :].lstrip()
    if rest.startswith("{"):
        try:
            args, _ = JSON_SCANNER.raw_decode(rest)
        except ValueError:
            args = {}
    call = InlineToolCall(name=m.group(1), call_id=f"inline-{uuid4().hex[:12]}", arguments=orjson.dumps(args).decode())
    return _clean_visible(text[: m.start()], m.group(1)), call


def _classify_realtime_leak(
    text: str,
    known_tool_names: frozenset[str],
) -> tuple[str, InlineToolCall | None, str | None]:
    if (marker := _marker_call(text, known_tool_names)) is not None:
        visible, call = marker
        return visible, call, "inline_marker"

    for m in NARRATED_TOOL_TAG_RE.finditer(text):
        if m.group(1) in known_tool_names:
            call = InlineToolCall(name=m.group(1), call_id=f"inline-{uuid4().hex[:12]}", arguments="{}")
            return _clean_visible(text[: m.start()], m.group(1)), call, "narrated_tag"

    objects = list(_iter_json_objects(text))
    if objects:
        first_start = objects[0][1]
        prev_end = 0
        for blob, start, end in objects:
            try:
                obj = orjson.loads(blob)
            except orjson.JSONDecodeError:
                prev_end = end
                continue
            if isinstance(obj, dict):
                name, args, detail = _resolve_leaked_call(obj, text[prev_end:start], known_tool_names)
                if name and name in known_tool_names:
                    call = InlineToolCall(
                        name=name, call_id=f"inline-{uuid4().hex[:12]}", arguments=orjson.dumps(args).decode()
                    )
                    return _clean_visible(text[:first_start], name), call, detail
            prev_end = end

    if FILE_SEARCH_TOOL_NAME in known_tool_names and NARRATED_QUERY_TAG_RE.search(text):
        call = InlineToolCall(name=FILE_SEARCH_TOOL_NAME, call_id=f"inline-{uuid4().hex[:12]}", arguments="{}")
        return _clean_visible(NARRATED_QUERY_TAG_RE.sub(" ", text), FILE_SEARCH_TOOL_NAME), call, "narrated_arg_tag"

    if text.count("{") > text.count("}"):
        truncated = TRUNCATED_CALL_RE.search(text)
        if truncated is not None and truncated.group("name") in known_tool_names:
            name = truncated.group("name")
            call = InlineToolCall(name=name, call_id=f"inline-{uuid4().hex[:12]}", arguments="{}")
            return _clean_visible(text[: truncated.start()], name), call, "truncated_call"

    return text, None, None


def extract_realtime_tool_leak(text: str, known_tool_names: frozenset[str]) -> tuple[str, InlineToolCall | None]:
    visible, call, detail = _classify_realtime_leak(text, known_tool_names)
    if call is not None:
        record_compensation(LEAK_LABEL, CompensationEnum.TOOL_LEAK_NARRATED, f"detail={detail}")
    return visible, call


def contains_realtime_tool_leak(text: str, known_tool_names: frozenset[str]) -> bool:
    if "{" not in text and "<" not in text and "[" not in text:
        return False
    return _classify_realtime_leak(text, known_tool_names)[1] is not None


def has_speakable_content(text: str) -> bool:
    return any(char.isalnum() for char in text)


JSON_MACHINERY_OPENER = '{"'


def contains_spoken_json_object(text: str) -> bool:
    if "{" not in text:
        return False
    if JSON_MACHINERY_OPENER in text:
        return True
    for blob, _start, _end in _iter_json_objects(text):
        try:
            parsed = orjson.loads(blob)
        except orjson.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and parsed:
            return True
    return False


def strip_spoken_json_blobs(text: str) -> str:
    if not contains_spoken_json_object(text):
        return text
    record_compensation(LEAK_LABEL, CompensationEnum.TOOL_LEAK_JSON_SPEECH, "detail=-")
    out: list[str] = []
    cursor = 0
    for blob, start, end in _iter_json_objects(text):
        try:
            parsed = orjson.loads(blob)
        except orjson.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and parsed:
            out.append(text[cursor:start])
            cursor = end
    out.append(text[cursor:])
    joined = " ".join(out)
    if (opener := joined.find(JSON_MACHINERY_OPENER)) != -1:
        joined = joined[:opener]
    return heal_excision_seam(joined).strip()


@dataclass
class RealtimeLeakGuard:
    buffer: str = ""
    suppress_audio: bool = False
    file_search_narrated: bool = False

    def feed_text_delta(self, delta: str, tool_names: frozenset[str]) -> None:
        self.buffer += delta
        if self.suppress_audio and self.file_search_narrated:
            return
        _, leaked, _ = _classify_realtime_leak(self.buffer, tool_names)
        if not self.suppress_audio and (
            leaked is not None
            or contains_code_fence(self.buffer)
            or contains_tool_result_tag(self.buffer)
            or contains_spoken_json_object(self.buffer)
        ):
            self.suppress_audio = True
        if leaked is not None and (leaked.name or "") == FILE_SEARCH_TOOL_NAME:
            self.file_search_narrated = True

    def reset(self) -> None:
        self.buffer = ""
        self.suppress_audio = False
        self.file_search_narrated = False
