import ast
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
SRC = BACKEND / "src"
TESTS = BACKEND / "tests"
SCRIPTS = BACKEND / "scripts"
WHOLE_SUITE = "tests"
MANUAL = TESTS / "manual"
SUITE_WIDE_ROOTS = (BACKEND / "alembic",)


def names_defined_in(init: Path) -> set[str]:
    if not init.exists():
        return set()
    names = set()
    for node in ast.parse(init.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def owner(test_module: Path) -> str | None:
    parts = test_module.relative_to(TESTS).parts
    folder = SRC.joinpath(*parts[:-1])
    exported = names_defined_in(folder / "__init__.py")
    pieces = test_module.stem.removeprefix("test_").split("_")
    for size in range(len(pieces), 0, -1):
        name = "_".join(pieces[:size])
        if (folder / f"{name}.py").is_file() or (folder / name).is_dir() or name in exported:
            return name
    return None


def tests_named_after(folder: Path, name: str) -> list[Path]:
    candidates = [folder / f"test_{name}.py", *folder.glob(f"test_{name}_*.py")]
    return [path for path in candidates if path.is_file() and owner(path) == name]


def mirror_tests(module: Path) -> list[Path]:
    parts = module.relative_to(SRC).parts
    folder = TESTS.joinpath(*parts[:-1])
    found = []
    if module.name == "__init__.py":
        exported = names_defined_in(module)
        found += [path for path in folder.glob("test_*.py") if owner(path) in exported]
    else:
        found += tests_named_after(folder, module.stem)
    for depth in range(1, len(parts)):
        found += tests_named_after(TESTS.joinpath(*parts[: depth - 1]), parts[depth - 1])
    return found


def changed_files() -> list[Path]:
    def listed(*command: str) -> list[str]:
        return subprocess.run(command, cwd=BACKEND, capture_output=True, text=True, check=True).stdout.split()

    names = listed("git", "diff", "--name-only", "--relative", "HEAD") + listed(
        "git",
        "ls-files",
        "--others",
        "--exclude-standard",
    )
    return sorted({BACKEND / name for name in names if (BACKEND / name).is_file()})


def targets(changed: list[Path]) -> list[str]:
    selected: set[Path] = set()
    for path in changed:
        if path.suffix != ".py":
            continue
        if path.is_relative_to(MANUAL):
            selected.update(p for p in MANUAL.glob(f"test_{path.stem.removeprefix('test_').lstrip('_')}*.py"))
        elif path.is_relative_to(TESTS):
            if not path.name.startswith("test_"):
                return [WHOLE_SUITE]
            selected.add(path)
        elif any(path.is_relative_to(root) for root in SUITE_WIDE_ROOTS):
            return [WHOLE_SUITE]
        elif path.is_relative_to(SRC):
            selected.update(mirror_tests(path))
        elif path.is_relative_to(SCRIPTS):
            selected.update(tests_named_after(TESTS, path.stem))
    return sorted(str(path.relative_to(BACKEND)) for path in selected)


def main() -> None:
    print(" ".join(targets(changed_files())))


if __name__ == "__main__":
    sys.exit(main())
