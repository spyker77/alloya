import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MATRIX = ROOT / "backend/tests/BEHAVIOUR_MATRIX.md"
CITED_FILE = r"(?:backend|frontend)/[\w/.\-]+\.(?:py|ts|svelte|md)"
FILE_MENTION = re.compile(rf"\b({CITED_FILE})\b")
SYMBOL_CITATION = re.compile(rf"\b({CITED_FILE}):([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)")
LINE_CITATION = re.compile(rf"\b{CITED_FILE}:\d+")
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
    return symbol in symbols_by_file[path]


def main() -> int:
    text = MATRIX.read_text()
    files = {match.group(1) for match in FILE_MENTION.finditer(text)}
    symbols = {(match.group(1), match.group(2)) for match in SYMBOL_CITATION.finditer(text)}
    by_line = sorted({match.group(0) for match in LINE_CITATION.finditer(text)})
    scenarios = sum(1 for line in text.splitlines() if SCENARIO_ID.match(line))
    print(f"{len(symbols)} symbol citations over {len(files)} files across {scenarios} scenarios")

    problems = [f"{path} — the file no longer exists" for path in sorted(files) if not (ROOT / path).is_file()]
    symbols_by_file: dict[Path, set[str]] = {}
    for path, symbol in sorted(symbols):
        if (ROOT / path).is_file() and not symbol_exists(ROOT / path, symbol, symbols_by_file):
            problems.append(f"{path}:{symbol} — no such symbol in that file")
    problems.extend(f"{citation} — a line number; AGENTS.md asks for file:symbol" for citation in by_line)

    if problems:
        print(f"\n{len(problems)} citation(s) cannot be trusted for planning:")
        for row in problems:
            print(f"  {row}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
