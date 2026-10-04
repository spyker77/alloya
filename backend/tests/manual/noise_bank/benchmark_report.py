import argparse
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

from tests.manual.noise_bank._line import MarkKindEnum

Z_95 = 1.96
ALL = "all"
SCENARIO_ROWS = {
    "ended_by_assistant": "the goodbye ended the call",
    "hold_respected": "quiet through the hold",
}
BROKEN_DOWN_CASE = "question"
ARM_TITLES = {
    "alloya": "alloya (our engine)",
    "provider_turns": "Yandex's own turn detection, our audio pipeline",
    "provider_raw": "Yandex's own turn detection, unprocessed caller audio",
    "alice_answers": "native alloya with Alice AI LLM Flash generating conversational decisions",
}


@dataclass(frozen=True)
class Rate:
    hits: int
    total: int
    low: float
    high: float


@dataclass(frozen=True)
class Cell:
    attempts: int
    errors: int
    answered: Rate | None
    settled: Rate | None
    on_time: Rate | None
    reply_ms_p50: float | None
    reply_ms_p90: float | None
    uncut: Rate
    no_leak: Rate
    no_bystander_reply: Rate | None
    bystander_replies_per_call: float | None
    scenario: dict[str, Rate]


def wilson(hits: int, total: int) -> Rate:
    if total == 0:
        return Rate(0, 0, 0.0, 1.0)
    share = hits / total
    denominator = 1 + Z_95**2 / total
    centre = (share + Z_95**2 / (2 * total)) / denominator
    half = Z_95 * math.sqrt(share * (1 - share) / total + Z_95**2 / (4 * total**2)) / denominator
    return Rate(hits, total, max(0.0, centre - half), min(1.0, centre + half))


def percentile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = share * (len(ordered) - 1)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (rank - lower)


def load_runs(directory: Path) -> list[dict]:
    return [json.loads(path.read_text()) for path in sorted(directory.rglob("runs/*.json"))]


def count(rows: list[dict], name: str) -> Rate:
    return wilson(sum(1 for row in rows if row["checks"]["rows"][name]), len(rows))


def recorded(row: dict) -> bool:
    return row["cost_details"] is not None


def settled(row: dict) -> bool:
    return row["result"]["error"] is None


def overheard(row: dict) -> bool:
    return any(mark["kind"] == MarkKindEnum.OVERLAY and mark["start"] is not None for mark in row["run"]["marks"])


def cell(rows: list[dict]) -> Cell:
    completed = [row for row in rows if recorded(row)]
    asked = [row for row in completed if row["run"]["says"]]
    bystanders = [row for row in completed if overheard(row)]
    replies = [
        float(next(ms for ms in row["checks"]["details"]["turn_end_ms"] if ms >= 0))
        for row in asked
        if any(ms >= 0 for ms in row["checks"]["details"]["turn_end_ms"])
    ]
    return Cell(
        attempts=len(rows),
        errors=len(rows) - len(completed),
        answered=count(asked, "probes") if asked else None,
        settled=wilson(sum(1 for row in asked if settled(row)), len(asked)) if asked else None,
        on_time=count(asked, "turn_ended") if asked else None,
        reply_ms_p50=percentile(replies, 0.5),
        reply_ms_p90=percentile(replies, 0.9),
        uncut=count(completed, "no_false_barges"),
        no_leak=count(completed, "no_leaked_audio"),
        no_bystander_reply=count(bystanders, "no_bystander_replies") if bystanders else None,
        bystander_replies_per_call=(
            sum(row["checks"]["details"]["bystander_replies"] for row in bystanders) / len(bystanders)
            if bystanders
            else None
        ),
        scenario={
            name: count(completed, name)
            for name in SCENARIO_ROWS
            if completed and all(name in row["checks"]["rows"] for row in completed)
        },
    )


def tabulate(runs: list[dict]) -> dict[str, dict[str, Cell]]:
    arms: dict[str, dict[str, list[dict]]] = {}
    for row in runs:
        groups = arms.setdefault(row["arm"], {})
        groups.setdefault(f"{row['case']}/{row['condition']}", []).append(row)
        groups.setdefault(ALL, []).append(row)
    return {arm: {key: cell(rows) for key, rows in sorted(groups.items())} for arm, groups in sorted(arms.items())}


def caller_voice(row: dict) -> str:
    return f"{row['voice']} ×{row['speed']}"


def breakdown(runs: list[dict], key) -> dict[str, dict[str, Cell]]:
    arms: dict[str, dict[str, list[dict]]] = {}
    for row in runs:
        if row["case"] == BROKEN_DOWN_CASE and row.get("question") is not None:
            arms.setdefault(row["arm"], {}).setdefault(key(row), []).append(row)
    return {arm: {name: cell(rows) for name, rows in sorted(groups.items())} for arm, groups in sorted(arms.items())}


def rate_text(rate: Rate | None) -> str:
    if rate is None:
        return "—"
    return f"{rate.hits}/{rate.total} ({rate.low:.0%}–{rate.high:.0%})"


def ms_text(value: float | None) -> str:
    return "—" if value is None else f"{value / 1000:.2f} s"


def mean_text(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def scenario_text(c: Cell) -> str:
    return "; ".join(f"{SCENARIO_ROWS[name]} {rate_text(rate)}" for name, rate in c.scenario.items()) or "—"


def render(
    benchmark: str,
    table: dict[str, dict[str, Cell]],
    by_question: dict[str, dict[str, Cell]],
    by_voice: dict[str, dict[str, Cell]],
) -> str:
    arms = list(table)
    varied = bool(by_question)
    callers = (
        "A repeat asks one of 16 knowledge-base questions in one of 12 caller voices (6 SpeechKit voices at two "
        "speeds), rotated so every question meets every voice; multi-turn scenarios script the caller's lines"
        if varied
        else "Every call plays the same recorded caller question"
    )
    lines = [
        f"# Turn-taking benchmark {benchmark}",
        "",
        f"Real Yandex realtime over the loopback SIP leg into the production bridge and app. {callers}; the noise bed "
        "of repeat k is identical in every arm, so the arms differ only in what each arm below changes. Rates carry "
        "95 % Wilson intervals; reply time runs from the end of the caller's speech to the first audible reply. A call "
        "that keeps talking past the QA budget still counts in every rate; only a call whose record never arrived is "
        "left out.",
        "",
        "Arms: " + "; ".join(f"`{arm}` — {ARM_TITLES.get(arm, arm)}" for arm in arms) + ".",
        "",
        "## All conditions",
        "",
        "| Measure | " + " | ".join(f"`{arm}`" for arm in arms) + " |",
        "| --- | " + " | ".join("---" for _ in arms) + " |",
    ]
    rows = (
        ("Question answered", lambda c: rate_text(c.answered)),
        ("Replied, then went quiet within the QA budget", lambda c: rate_text(c.settled)),
        ("First reply within the turn budget", lambda c: rate_text(c.on_time)),
        ("Reply time p50", lambda c: ms_text(c.reply_ms_p50)),
        ("Reply time p90", lambda c: ms_text(c.reply_ms_p90)),
        ("Our answer never cut by noise", lambda c: rate_text(c.uncut)),
        ("No stray audio after the greeting", lambda c: rate_text(c.no_leak)),
        ("Bystander never answered", lambda c: rate_text(c.no_bystander_reply)),
        ("Replies to a bystander per call", lambda c: mean_text(c.bystander_replies_per_call)),
        ("Calls (no call record)", lambda c: f"{c.attempts} ({c.errors})"),
    )
    for title, show in rows:
        lines.append(f"| {title} | " + " | ".join(show(table[arm][ALL]) for arm in arms) + " |")
    lines += [
        "",
        "## By condition",
        "",
        "| Case / condition | Arm | Answered | Went quiet | On time | p50 | p90 | Uncut | No stray audio "
        "| Bystander ignored | Bystander replies | Scenario checks | Calls |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    keys = sorted({key for cells in table.values() for key in cells if key != ALL})
    for key in keys:
        for arm in arms:
            c = table[arm].get(key)
            if c is None:
                continue
            lines.append(
                f"| {key} | `{arm}` | {rate_text(c.answered)} | {rate_text(c.settled)} | {rate_text(c.on_time)} | "
                f"{ms_text(c.reply_ms_p50)} | {ms_text(c.reply_ms_p90)} | {rate_text(c.uncut)} | "
                f"{rate_text(c.no_leak)} | {rate_text(c.no_bystander_reply)} | "
                f"{mean_text(c.bystander_replies_per_call)} | {scenario_text(c)} | {c.attempts} ({c.errors}) |"
            )
    for title, groups in (("By question", by_question), ("By caller voice", by_voice)):
        if not groups:
            continue
        lines += [
            "",
            f"## {title} (the `{BROKEN_DOWN_CASE}` case over every noise condition)",
            "",
            "| Group | Arm | Answered | On time | p50 | p90 | Calls |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for name in sorted({name for cells in groups.values() for name in cells}):
            for arm in arms:
                c = groups.get(arm, {}).get(name)
                if c is None:
                    continue
                lines.append(
                    f"| {name} | `{arm}` | {rate_text(c.answered)} | {rate_text(c.on_time)} | "
                    f"{ms_text(c.reply_ms_p50)} | {ms_text(c.reply_ms_p90)} | {c.attempts} ({c.errors}) |"
                )
    return "\n".join(lines) + "\n"


def write_report(directory: Path) -> Path:
    runs = load_runs(directory)
    table = tabulate(runs)
    report = directory / "REPORT.md"
    report.write_text(
        render(
            directory.name,
            table,
            breakdown(runs, lambda row: row["question"]),
            breakdown(runs, caller_voice),
        )
    )
    data = {arm: {key: asdict(value) for key, value in cells.items()} for arm, cells in table.items()}
    (directory / "report.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("benchmark", type=Path)
    print(write_report(parser.parse_args().benchmark))


if __name__ == "__main__":
    main()
