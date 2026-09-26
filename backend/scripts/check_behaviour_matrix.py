import ast
import re
import subprocess
import sys
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCS = (
    ROOT / "backend/tests/BEHAVIOUR_MATRIX.md",
    ROOT / "backend/tests/MONEY_MATRIX.md",
    ROOT / "backend/BILLING.md",
    ROOT / "AGENTS.md",
    *sorted((ROOT / "docs").glob("*.md")),
)
GUIDE_BYTE_LIMIT = 16_384
CITED_FILE = r"(?:backend|frontend)/[\w/.\-]+\.(?:py|ts|svelte|md)"
BARE_FILE = r"[\w.\-]+(?:/[\w.\-]+)*\.(?:py|ts|svelte|mjs)"
FILE_MENTION = re.compile(rf"\b({CITED_FILE})\b")
SYMBOL_CITATION = re.compile(rf"\b({CITED_FILE}):([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)")
BARE_SYMBOL_CITATION = re.compile(rf"`({BARE_FILE}):([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)`")
LINE_CITATION = re.compile(rf"\b{CITED_FILE}:\d+")
SEARCH_ROOTS = (
    "backend/src",
    "backend/tests",
    "backend/scripts",
    "backend/alembic",
    "frontend/src",
    "frontend/scripts",
)
SCENARIO_ID = re.compile(r"^\| (CA|AS|TE)-\d+ \|")


def python_symbols(source: str) -> set[str]:
    names: set[str] = set()

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(f"{prefix}{child.name}")
                walk(child, f"{prefix}{child.name}.")
            elif isinstance(child, ast.Assign):
                names.update(f"{prefix}{target.id}" for target in child.targets if isinstance(target, ast.Name))
            elif isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                names.add(f"{prefix}{child.target.id}")
            elif isinstance(child, (ast.Import, ast.ImportFrom)) and not prefix:
                names.update(alias.asname or alias.name.split(".")[0] for alias in child.names)

    walk(ast.parse(source), "")
    return names


def symbol_exists(path: Path, symbol: str, symbols_by_file: dict[Path, set[str]]) -> bool:
    if path.suffix != ".py":
        return re.search(rf"\b{re.escape(symbol)}\b", path.read_text(errors="ignore")) is not None
    if path not in symbols_by_file:
        symbols_by_file[path] = python_symbols(path.read_text())
    known = symbols_by_file[path]
    return symbol in known or any(name.endswith(f".{symbol}") for name in known)


@cache
def by_basename() -> dict[str, tuple[Path, ...]]:
    index: dict[str, list[Path]] = {}
    for root in SEARCH_ROOTS:
        for path in (ROOT / root).rglob("*"):
            if path.suffix in (".py", ".ts", ".svelte", ".mjs") and "__pycache__" not in path.parts:
                index.setdefault(path.name, []).append(path)
    return {name: tuple(sorted(paths)) for name, paths in index.items()}


def resolve_bare(reference: str) -> Path | None:
    candidates = by_basename().get(Path(reference).name, ())
    tail = tuple(Path(reference).parts)
    matching = [path for path in candidates if path.parts[-len(tail) :] == tail]
    return matching[0] if len(matching) == 1 else None


def ignored_by_git(root: Path, paths: set[str]) -> set[str]:
    listed = subprocess.run(
        ["git", "check-ignore", "--stdin"],
        cwd=root,
        input="\n".join(sorted(paths)),
        capture_output=True,
        text=True,
    )
    if listed.returncode not in (0, 1):
        raise subprocess.CalledProcessError(listed.returncode, listed.args, listed.stdout, listed.stderr)
    return set(listed.stdout.splitlines())


def main() -> int:
    problems: list[str] = []
    ignored = ignored_by_git(ROOT, {match.group(1) for doc in DOCS for match in FILE_MENTION.finditer(doc.read_text())})
    if (ROOT / "AGENTS.md").stat().st_size > GUIDE_BYTE_LIMIT:
        problems.append("AGENTS.md: keep the working guide within 16 KiB; move detail to the linked references")
    symbols_by_file: dict[Path, set[str]] = {}
    for doc in DOCS:
        text = doc.read_text()
        where = doc.relative_to(ROOT)
        files = {match.group(1) for match in FILE_MENTION.finditer(text)}
        symbols = {(match.group(1), match.group(2)) for match in SYMBOL_CITATION.finditer(text)}
        by_line = sorted({match.group(0) for match in LINE_CITATION.finditer(text)})
        scenarios = sum(1 for line in text.splitlines() if SCENARIO_ID.match(line))
        bare = {
            (match.group(1), match.group(2))
            for match in BARE_SYMBOL_CITATION.finditer(text)
            if not match.group(1).startswith(("backend/", "frontend/"))
        }
        resolved = {reference for reference, _ in bare if resolve_bare(reference) is not None}
        print(
            f"{where}: {len(symbols) + len(bare)} symbol citations over "
            f"{len(files | resolved)} files across {scenarios} scenarios"
        )

        problems.extend(
            f"{where}: {path} — the file no longer exists" for path in sorted(files) if not (ROOT / path).is_file()
        )
        problems.extend(
            f"{where}: {path} — git ignores this file, so CI and every other checkout lack it"
            for path in sorted(files & ignored)
            if (ROOT / path).is_file()
        )
        for path, symbol in sorted(symbols):
            if path in ignored:
                continue
            if (ROOT / path).is_file() and not symbol_exists(ROOT / path, symbol, symbols_by_file):
                problems.append(f"{where}: {path}:{symbol} — no such symbol in that file")
        problems.extend(f"{where}: {citation} — a line number; AGENTS.md asks for file:symbol" for citation in by_line)
        for match in BARE_SYMBOL_CITATION.finditer(text):
            reference, symbol = match.group(1), match.group(2)
            if reference.startswith(("backend/", "frontend/")):
                continue
            path = resolve_bare(reference)
            if path is None:
                continue
            if not symbol_exists(path, symbol, symbols_by_file):
                problems.append(f"{where}: {reference}:{symbol} — no such symbol in {path.relative_to(ROOT)}")

    if problems:
        print(f"\n{len(problems)} documentation issue(s) must be resolved before planning:")
        for row in problems:
            print(f"  {row}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
