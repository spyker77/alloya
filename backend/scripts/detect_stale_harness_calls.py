import ast
import importlib
import inspect
import pathlib
import sys

SCAN_ROOTS = ("tests", "scripts")
SKIP_DIRS = frozenset({"__pycache__", "fixtures", "tapes", "cassettes"})
MIN_EXPECTED_FILES = 100


def imported_from_src(tree: ast.Module) -> dict[str, str]:
    symbols: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and node.module.startswith("src."):
            for alias in node.names:
                symbols[alias.asname or alias.name] = node.module
    return symbols


def resolve(module_name: str, name: str) -> inspect.Signature | None:
    try:
        target = getattr(importlib.import_module(module_name), name)
    except Exception:
        return None
    if inspect.isclass(target) or not callable(target):
        return None
    try:
        return inspect.signature(target)
    except TypeError, ValueError:
        return None


def mismatches(path: pathlib.Path, root: pathlib.Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text())
    except SyntaxError as exc:
        return [f"{path.relative_to(root)}: cannot parse — {exc}"]
    symbols = imported_from_src(tree)
    if not symbols:
        return []
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        module_name = symbols.get(node.func.id)
        if module_name is None:
            continue
        if any(isinstance(arg, ast.Starred) for arg in node.args) or any(kw.arg is None for kw in node.keywords):
            continue
        signature = resolve(module_name, node.func.id)
        if signature is None:
            continue
        try:
            signature.bind(*[None] * len(node.args), **{kw.arg: None for kw in node.keywords if kw.arg})
        except TypeError as exc:
            found.append(f"{path.relative_to(root)}:{node.lineno}  {node.func.id}(...) — {exc}")
    return found


def collect_violations() -> tuple[list[str], int]:
    root = pathlib.Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(root))
    violations: list[str] = []
    scanned = 0
    for scan_root in SCAN_ROOTS:
        for path in sorted((root / scan_root).rglob("*.py")):
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            scanned += 1
            violations.extend(mismatches(path, root))
    return violations, scanned


def main() -> int:
    violations, scanned = collect_violations()
    if scanned < MIN_EXPECTED_FILES:
        print(f"Stale harness calls: REFUSING a verdict — scanned only {scanned} files, expected {MIN_EXPECTED_FILES}+")
        return 1
    print(f"Stale calls into src/ from tests and scripts: {len(violations)} (scanned {scanned} files)")
    for violation in violations:
        print(f"  {violation}")
    if violations:
        print(
            "\nA harness or script calls a src/ function with arguments it no longer accepts. It will raise at "
            "run time, and nothing in CI runs it — so the instrument is silently dead. Update the call site."
        )
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
