import ast
import pathlib
import sys

SCAN_ROOTS = ("src", "tests", "scripts")
SKIP_DIRS = frozenset({"__pycache__", "fixtures", "tapes", "cassettes"})
MIN_EXPECTED_FILES = 300
PUBLIC_DECORATOR_PREFIXES = ("router.", "app.", "mcp.", "server.", "workspace_tool(", "telephony_mcp.")


def is_public_surface(node: ast.AST) -> bool:
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return False
    decorators = [ast.unparse(d) for d in node.decorator_list]
    return any(d.startswith(PUBLIC_DECORATOR_PREFIXES) or ".tool" in d for d in decorators)


def private_docstrings(path: pathlib.Path, root: pathlib.Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text())
    except SyntaxError as exc:
        return [f"{path.relative_to(root)}: cannot parse — {exc}"]
    violations = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        if ast.get_docstring(node, clean=False) is None or is_public_surface(node):
            continue
        name = "<module>" if isinstance(node, ast.Module) else node.name
        violations.append(f"{path.relative_to(root)}:{node.body[0].lineno}  {name}")
    return violations


def collect_violations() -> tuple[list[str], int]:
    root = pathlib.Path(__file__).resolve().parent.parent
    violations: list[str] = []
    scanned = 0
    for scan_root in SCAN_ROOTS:
        for path in sorted((root / scan_root).rglob("*.py")):
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            scanned += 1
            violations.extend(private_docstrings(path, root))
    return violations, scanned


def main() -> int:
    violations, scanned = collect_violations()
    if scanned < MIN_EXPECTED_FILES:
        print(f"Private docstrings: REFUSING a verdict — scanned only {scanned} files, expected {MIN_EXPECTED_FILES}+")
        return 1
    print(f"Docstrings outside public surfaces: {len(violations)} (scanned {scanned} files)")
    for violation in violations:
        print(f"  {violation}")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
