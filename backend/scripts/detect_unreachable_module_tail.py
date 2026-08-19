import ast
import pathlib
import sys

SCAN_ROOTS = ("src", "tests", "scripts")
SKIP_DIRS = frozenset({"__pycache__", "fixtures", "tapes", "cassettes"})
MIN_EXPECTED_FILES = 300
STRANDED_KINDS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Assign, ast.AnnAssign)


def main_guard_line(tree: ast.Module) -> int | None:
    for node in tree.body:
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if not isinstance(test, ast.Compare) or not isinstance(test.left, ast.Name):
            continue
        if test.left.id != "__name__":
            continue
        for comparator in test.comparators:
            if isinstance(comparator, ast.Constant) and comparator.value == "__main__":
                return node.lineno
    return None


def stranded_after_main(path: pathlib.Path, root: pathlib.Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text())
    except SyntaxError as exc:
        return [f"{path.relative_to(root)}: cannot parse — {exc}"]
    guard_line = main_guard_line(tree)
    if guard_line is None:
        return []
    return [
        f"{path.relative_to(root)}:{node.lineno}  {describe(node)} is defined AFTER `if __name__` "
        f"on line {guard_line} — it never exists when the module runs as a script"
        for node in tree.body
        if isinstance(node, STRANDED_KINDS) and node.lineno > guard_line
    ]


def describe(node: ast.stmt) -> str:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return node.name
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    names = [t.id for t in targets if isinstance(t, ast.Name)]
    return ", ".join(names) or "assignment"


def collect_violations() -> tuple[list[str], int]:
    root = pathlib.Path(__file__).resolve().parent.parent
    violations: list[str] = []
    scanned = 0
    for scan_root in SCAN_ROOTS:
        for path in sorted((root / scan_root).rglob("*.py")):
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            scanned += 1
            violations.extend(stranded_after_main(path, root))
    return violations, scanned


def main() -> int:
    violations, scanned = collect_violations()
    if scanned < MIN_EXPECTED_FILES:
        print(
            f"Unreachable module tails: REFUSING a verdict — scanned only {scanned} files, expected {MIN_EXPECTED_FILES}+"
        )
        return 1
    print(f"Definitions stranded below `if __name__`: {len(violations)} (scanned {scanned} files)")
    for violation in violations:
        print(f"  {violation}")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
