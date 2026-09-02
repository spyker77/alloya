import ast
import pathlib
import re
import sys

SCAN_ROOT = "src"
MIN_EXPECTED_DETAILS = 200
TERMINAL_PUNCTUATION = (".", "!", "?", "…")
CYRILLIC = re.compile(r"[А-Яа-яЁё]")
LATIN_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
MACHINE_DETAIL = re.compile(r"[a-z0-9_{}:.-]+")
INTERNAL_ROUTE = re.compile(r"\b(?:GET|POST|PUT|PATCH|DELETE)\s+/", re.IGNORECASE)
ALLOWED_LATIN_TOKENS = {
    "API",
    "BYOC",
    "HTTPS",
    "MCP",
    "QR",
    "SIP",
    "client_reference",
    "search",
    "updated_after",
}
UNTRANSLATED_ENUM_ATTRIBUTES = {"status", "value"}


def rendered_strings(value: ast.expr) -> list[str]:
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return [value.value]
    if isinstance(value, ast.JoinedStr):
        return ["".join(part.value if isinstance(part, ast.Constant) else "{}" for part in value.values)]
    if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
        return [left + right for left in rendered_strings(value.left) for right in rendered_strings(value.right)]
    if isinstance(value, ast.IfExp):
        return rendered_strings(value.body) + rendered_strings(value.orelse)
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "replace":
        return rendered_strings(value.func.value)
    if isinstance(value, ast.Dict):
        return [
            text
            for key, item in zip(value.keys, value.values, strict=True)
            if isinstance(key, ast.Constant) and key.value == "message"
            for text in rendered_strings(item)
        ]
    return []


def call_name(call: ast.Call) -> str:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return ""


def relays_dynamic_text(value: ast.expr) -> bool:
    return any(
        (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "str")
        or (isinstance(node, ast.FormattedValue) and isinstance(node.value, ast.Name) and node.value.id in {"e", "exc"})
        for node in ast.walk(value)
    )


def detail_expressions(tree: ast.Module) -> list[ast.expr]:
    expressions: list[ast.expr] = []
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = call_name(node)
            for keyword in node.keywords:
                if (name == "HTTPException" and keyword.arg == "detail") or (
                    keyword.arg is not None and keyword.arg.endswith("_detail")
                ):
                    expressions.append(keyword.value)
                    if isinstance(keyword.value, ast.Name):
                        aliases.add(keyword.value.id)
    expressions.extend(
        node.value
        for node in ast.walk(tree)
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id in aliases for target in node.targets)
        )
        or (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id in aliases
            and node.value is not None
        )
    )
    return expressions


def declared_public_details(tree: ast.Module, path: pathlib.Path) -> list[ast.expr]:
    expressions = [
        node.args[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and call_name(node) == "AssistantConfigurationError" and node.args
    ]
    if path.name != "payment_errors.py":
        return expressions
    expressions.extend(
        node.value
        for node in ast.walk(tree)
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        and node.value is not None
        and (
            (
                isinstance(node, ast.Assign)
                and any(
                    (isinstance(target, ast.Name) and target.id == "detail")
                    or (isinstance(target, ast.Attribute) and target.attr == "detail")
                    for target in node.targets
                )
            )
            or (
                isinstance(node, ast.AnnAssign)
                and (
                    (isinstance(node.target, ast.Name) and node.target.id == "detail")
                    or (isinstance(node.target, ast.Attribute) and node.target.attr == "detail")
                )
            )
        )
    )
    return expressions


def collect_violations() -> tuple[list[str], int]:
    root = pathlib.Path(__file__).resolve().parent.parent
    violations: list[str] = []
    scanned = 0
    seen: set[tuple[pathlib.Path, int, str]] = set()
    for path in sorted((root / SCAN_ROOT).rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for expression in detail_expressions(tree) + declared_public_details(tree, path):
            relative = path.relative_to(root)
            if relays_dynamic_text(expression):
                violations.append(f"{relative}:{expression.lineno} relays dynamic text into an API error")
            for text in rendered_strings(expression):
                item = (path, expression.lineno, text)
                if item in seen:
                    continue
                seen.add(item)
                scanned += 1
                if text != text.strip():
                    violations.append(f"{relative}:{expression.lineno} has surrounding whitespace: {text!r}")
                if not CYRILLIC.search(text):
                    if not MACHINE_DETAIL.fullmatch(text):
                        violations.append(
                            f"{relative}:{expression.lineno} is English prose, not a machine code: {text!r}"
                        )
                    continue
                if INTERNAL_ROUTE.search(text):
                    violations.append(f"{relative}:{expression.lineno} exposes an internal route: {text!r}")
                unexpected_tokens = sorted(set(LATIN_TOKEN.findall(text)) - ALLOWED_LATIN_TOKENS)
                if unexpected_tokens:
                    violations.append(
                        f"{relative}:{expression.lineno} has unexpected Latin tokens {unexpected_tokens}: {text!r}"
                    )
                enum_attributes = sorted(
                    {
                        node.attr
                        for node in ast.walk(expression)
                        if isinstance(node, ast.Attribute) and node.attr in UNTRANSLATED_ENUM_ATTRIBUTES
                    }
                )
                if enum_attributes:
                    violations.append(
                        f"{relative}:{expression.lineno} interpolates untranslated enum attributes "
                        f"{enum_attributes}: {text!r}"
                    )
                if text.endswith(TERMINAL_PUNCTUATION):
                    violations.append(f"{relative}:{expression.lineno} has terminal punctuation: {text!r}")
    return violations, scanned


def main() -> int:
    violations, scanned = collect_violations()
    if scanned < MIN_EXPECTED_DETAILS:
        print(f"HTTP error copy: REFUSING a verdict — found {scanned} details, expected {MIN_EXPECTED_DETAILS}+")
        return 1
    print(f"HTTP error copy violations: {len(violations)} (scanned {scanned} static details)")
    for violation in violations:
        print(f"  {violation}")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
