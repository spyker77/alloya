import ast
import re
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = BACKEND_ROOT / "src"

MODEL_FACING_MODULE_GLOBS = (
    "ai/prompt_assembler.py",
    "ai/tool_definitions.py",
    "ai/call_analyst.py",
    "ai/control.py",
    "ai/fraud_detection.py",
    "ai/self_improve.py",
    "ai/agents/*.py",
    "integrations/*/tools.py",
    "integrations/dispatch.py",
    "schemas/role_config.py",
    "handlers/call.py",
    "handlers/web_call.py",
    "handlers/call_helpers/control_plane.py",
    "handlers/call_helpers/response_output.py",
    "handlers/call_helpers/provider.py",
    "services/demo.py",
    "handlers/call_helpers/dtmf.py",
    "handlers/call_helpers/readback.py",
    "handlers/call_helpers/session.py",
    "handlers/call_helpers/test_mode.py",
    "handlers/call_helpers/tool_dispatch.py",
    "handlers/call_helpers/tools.py",
    "handlers/call_helpers/write_ledger.py",
)

MODEL_FACING_CALL_TARGETS = frozenset({"read", "written", "declined", "blocked"})
MODEL_FACING_CALL_OWNERS = frozenset({"IntegrationOutcome"})

DEVELOPER_CALL_TARGETS = frozenset({"send_to_browser", "publish_workspace_event", "capture_message"})
LOGGER_OWNERS = frozenset({"logger", "logging", "log"})

ENGLISH_PROSE = "english-prose"
LEAKED_DIAGNOSTIC = "leaked-diagnostic"

CYRILLIC_RE = re.compile(r"[Ѐ-ӿ]")
LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")
MIN_LATIN_WORDS = 4

ENGLISH_MARKER_WORDS = frozenset(
    [
        "the",
        "an",
        "is",
        "are",
        "was",
        "were",
        "to",
        "not",
        "in",
        "of",
        "and",
        "for",
        "this",
        "that",
        "these",
        "those",
        "you",
        "your",
        "with",
        "be",
        "it",
        "its",
        "on",
        "from",
        "has",
        "have",
        "had",
        "if",
        "when",
        "or",
        "do",
        "does",
        "did",
        "no",
        "any",
        "only",
        "must",
        "should",
        "can",
        "cannot",
        "will",
        "would",
        "at",
        "by",
        "as",
        "but",
        "they",
        "their",
        "there",
        "then",
        "than",
        "into",
        "via",
        "we",
        "please",
        "here",
        "each",
        "every",
        "before",
        "after",
        "while",
        "until",
        "so",
    ]
)


def is_english_prose(text: str) -> bool:
    if CYRILLIC_RE.search(text):
        return False
    tokens = [t for t in text.split() if len(LATIN_WORD_RE.findall(t)) > 0]
    if len(tokens) < MIN_LATIN_WORDS:
        return False
    words = {w.lower() for w in LATIN_WORD_RE.findall(text)}
    return bool(words & ENGLISH_MARKER_WORDS)


def literal_text(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = [v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)]
        return " ".join(parts) if parts else None
    return None


def call_owner_and_attr(node: ast.Call) -> tuple[str | None, str | None]:
    func = node.func
    if isinstance(func, ast.Attribute):
        owner = func.value.id if isinstance(func.value, ast.Name) else None
        return owner, func.attr
    if isinstance(func, ast.Name):
        return None, func.id
    return None, None


def docstring_ids(tree: ast.Module) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        body = node.body
        if body and isinstance(body[0], ast.Expr):
            value = body[0].value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                found.add(id(value))
    return found


def developer_context_ids(tree: ast.Module) -> set[int]:
    muted: set[int] = set()

    def mute(node: ast.AST) -> None:
        for sub in ast.walk(node):
            muted.add(id(sub))

    for node in ast.walk(tree):
        if isinstance(node, ast.Raise):
            mute(node)
        elif isinstance(node, ast.Call):
            owner, attr = call_owner_and_attr(node)
            if owner in LOGGER_OWNERS or attr in DEVELOPER_CALL_TARGETS:
                mute(node)
        elif isinstance(node, ast.Dict):
            for key in node.keys:
                if key is not None:
                    muted.add(id(key))
        elif isinstance(node, ast.Compare):
            mute(node)
    return muted


def model_facing_call_arg_ids(tree: ast.Module) -> set[int]:
    marked: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        owner, attr = call_owner_and_attr(node)
        if owner not in MODEL_FACING_CALL_OWNERS or attr not in MODEL_FACING_CALL_TARGETS:
            continue
        for arg in list(node.args) + [kw.value for kw in node.keywords]:
            for sub in ast.walk(arg):
                marked.add(id(sub))
    return marked


def exception_binding_names(tree: ast.Module) -> set[str]:
    return {node.name for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler) and node.name}


def interpolates_exception(node: ast.JoinedStr, bindings: set[str]) -> bool:
    return any(
        isinstance(part, ast.FormattedValue) and isinstance(part.value, ast.Name) and part.value.id in bindings
        for part in node.values
    )


def scan_file(path: Path, whole_module: bool) -> list[tuple[int, str, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip = docstring_ids(tree) | developer_context_ids(tree)
    scope = None if whole_module else model_facing_call_arg_ids(tree)
    bindings = exception_binding_names(tree)
    hits: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if scope is not None and id(node) not in scope:
            continue
        if isinstance(node, ast.JoinedStr) and interpolates_exception(node, bindings):
            hits.append((node.lineno, LEAKED_DIAGNOSTIC, ast.unparse(node)))
            continue
        text = literal_text(node)
        if text is not None and is_english_prose(text):
            hits.append((node.lineno, ENGLISH_PROSE, text))
    return sorted(set(hits))


def model_facing_modules() -> set[Path]:
    paths: set[Path] = set()
    for pattern in MODEL_FACING_MODULE_GLOBS:
        matched = set(SRC_ROOT.glob(pattern))
        if not matched:
            raise SystemExit(f"detect_english_model_strings: no file matches {pattern!r} — update the curated list")
        paths |= matched
    return paths


MODEL_FACING_SUFFIXES = ("_INSTRUCTIONS", "_SYSTEM_PROMPT", "_COMMAND", "_RULE")


def defines_model_facing_constant(path: Path) -> bool:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
    except SyntaxError:
        return False
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
        for target in targets:
            name = getattr(target, "id", "")
            if name.endswith(MODEL_FACING_SUFFIXES):
                return True
    return False


def uncovered_model_facing_modules(modules: set[Path]) -> list[str]:
    missed = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
        if path in modules:
            continue
        if defines_model_facing_constant(path):
            missed.append(str(path.relative_to(BACKEND_ROOT)))
    return missed


def collect_violations() -> list[tuple[str, int, str, str]]:
    modules = model_facing_modules()
    uncovered = uncovered_model_facing_modules(modules)
    if uncovered:
        raise SystemExit(
            "detect_english_model_strings: these modules look model-facing but are not deep-scanned, so English "
            "prose in them would pass unnoticed — add them to MODEL_FACING_MODULE_GLOBS or move the model-facing "
            "text out:\n  " + "\n  ".join(uncovered)
        )
    violations: list[tuple[str, int, str, str]] = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
        whole_module = path in modules
        for line, kind, text in scan_file(path, whole_module):
            violations.append((str(path.relative_to(BACKEND_ROOT)), line, kind, text))
    return violations


def main() -> int:
    violations = collect_violations()
    if "--count" in sys.argv:
        print(f"{len(violations)} English model-facing string(s) in src/")
    else:
        print(f"English model-facing strings in src/: {len(violations)}")
        for rel, line, kind, text in violations:
            print(f"  {rel}:{line}  [{kind}]  {text[:110]!r}")
        if violations:
            print(
                "\nEverything a model we drive reads must be Russian: prompts, tool and parameter descriptions, "
                "injected turns, tool results and refusals. Translate the string, or — if it is a developer "
                "diagnostic — log it and hand the model a fixed Russian sentence instead."
            )
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
