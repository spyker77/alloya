import re
from datetime import UTC, datetime
from pathlib import Path

FACTS_FILE = Path(__file__).parent / "PROVIDER_FACTS.md"
TABLE_START = "<!-- probe-verdicts:start -->"
TABLE_END = "<!-- probe-verdicts:end -->"

HEADER = (
    "# Provider evidence: live probes and primary contracts\n\n"
    "Rows prefixed `contract-` are dated checks of linked primary documentation, not live observations.\n"
    "Rows prefixed `observation-` describe retained production events, not controlled experiments.\n"
    "Rows prefixed `experiment-` name their own reproducer and scope. "
    "Other rows were produced by historical STS probes, preserved at Git `5db8e3bd`.\n"
    "Reconstruct that isolated baseline to re-derive them; they are not native-runtime guarantees.\n\n"
    "**A row is evidence, not doctrine.** It records what the provider did on the date shown. Yandex ships\n"
    "changes we are not told about, so an answer older than a couple of months is a hypothesis again — re-run\n"
    "the probe before building on it. Never state provider behaviour in a comment or doc without a row here to\n"
    'point at: the belief that empty-text was "a benign server-side hiccup" survived a month as an uncited\n'
    "comment and cost a full day of misdirected debugging.\n\n"
)

COLUMNS = "| probe | question | answer | measured |\n|---|---|---|---|\n"

recorded: list[tuple[str, str, str]] = []


def table_cell(text: str) -> str:
    return " ".join(text.replace("|", "/").split())


def record_fact(probe: str, question: str, answer: str) -> None:
    recorded.append((probe, table_cell(question), table_cell(answer)))


def _existing_rows() -> dict[str, str]:
    if not FACTS_FILE.exists():
        return {}
    body = FACTS_FILE.read_text()
    if TABLE_START not in body:
        return {}
    table = body.split(TABLE_START, 1)[1].split(TABLE_END, 1)[0]
    rows: dict[str, str] = {}
    for line in table.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 4 and cells[0] and not re.fullmatch(r"-+|probe", cells[0]):
            rows[cells[0]] = line.rstrip()
    return rows


def flush_facts() -> Path | None:
    if not recorded:
        return None
    today = datetime.now(UTC).date().isoformat()
    rows = _existing_rows()
    for probe, question, answer in recorded:
        rows[f"`{probe}`"] = f"| `{probe}` | {question} | {answer} | {today} |"
    table = COLUMNS + "\n".join(rows[key] for key in sorted(rows)) + "\n"
    FACTS_FILE.write_text(f"{HEADER}{TABLE_START}\n{table}{TABLE_END}\n")
    recorded.clear()
    return FACTS_FILE
