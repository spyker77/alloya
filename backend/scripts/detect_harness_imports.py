import ast
import pathlib
import sys

MANUAL_ROOT = pathlib.Path("tests") / "manual"
SKIP_DIRS = frozenset({"__pycache__"})
MIN_EXPECTED_FILES = 40
LIBRARY_PREFIX = "_"


def is_entry_point(tree: ast.Module) -> bool:
    for node in tree.body:
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__":
            return True
    return False


def manual_imports(tree: ast.Module, package: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level and node.module is None:
                found.extend((node.lineno, alias.name) for alias in node.names)
            elif node.level and node.module:
                found.append((node.lineno, node.module.split(".")[-1]))
            elif node.module and node.module.startswith(package):
                found.append((node.lineno, node.module.removeprefix(package).split(".")[-1]))
        elif isinstance(node, ast.Import):
            found.extend(
                (node.lineno, alias.name.removeprefix(package).split(".")[-1])
                for alias in node.names
                if alias.name.startswith(package)
            )
    return found


def violations(path: pathlib.Path, root: pathlib.Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text())
    except SyntaxError as exc:
        return [f"{path.relative_to(root)}: cannot parse — {exc}"]
    if not is_entry_point(tree):
        return []
    package = ".".join(path.relative_to(root).with_suffix("").parts[:-1]) + "."
    return [
        f"{path.relative_to(root)}:{lineno}  imports the entry point `{module}` — move the shared part into a `_` module"
        for lineno, module in manual_imports(tree, package)
        if not module.startswith(LIBRARY_PREFIX) and module != "smart_turn"
    ]


def collect_violations() -> tuple[list[str], int]:
    root = pathlib.Path(__file__).resolve().parent.parent
    found: list[str] = []
    scanned = 0
    for path in sorted((root / MANUAL_ROOT).rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.parts) or path.name.startswith("test_"):
            continue
        scanned += 1
        found.extend(violations(path, root))
    return found, scanned


def main() -> int:
    found, scanned = collect_violations()
    if scanned < MIN_EXPECTED_FILES:
        print(f"Harness imports: REFUSING a verdict — scanned only {scanned} files, expected {MIN_EXPECTED_FILES}+")
        return 1
    print(f"Manual entry points importing other entry points: {len(found)} (scanned {scanned} files)")
    for violation in found:
        print(f"  {violation}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
