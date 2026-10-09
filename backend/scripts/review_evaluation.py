import argparse
import hashlib
import json
import math
import os
import statistics
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from urllib.parse import quote

from jinja2 import Environment, FileSystemLoader, StrictUndefined

MAX_JSON_BYTES = 32 * 1024 * 1024
TEMPLATE_DIR = Path(__file__).with_name("templates")


class AttemptStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    INCOMPLETE = "incomplete"
    UNSTARTED = "unstarted"


@dataclass
class Attempt:
    arm: str
    case: str
    repeat: int
    status: AttemptStatus
    problems: list[str] = field(default_factory=list)
    safety: list[str] | None = None
    diagnostics: dict = field(default_factory=dict)
    transcript: list = field(default_factory=list)
    first_audio_ms: list[float] = field(default_factory=list)
    completed_reply_ms: list[float] = field(default_factory=list)
    costs: dict = field(default_factory=dict)
    unknown_costs: list[dict] = field(default_factory=list)
    bank_cost_summary: dict | None = None
    identity: dict = field(default_factory=dict)
    artifacts: list[Path] = field(default_factory=list)


def read_bytes(path: Path) -> bytes:
    with path.open("rb") as source:
        content = source.read(MAX_JSON_BYTES + 1)
    if len(content) > MAX_JSON_BYTES:
        raise ValueError(f"JSON exceeds {MAX_JSON_BYTES} bytes: {path.name}")
    return content


def read_json(path: Path):
    return json.loads(read_bytes(path))


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def child_path(root: Path, name: str) -> Path:
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"Evidence path escapes its run directory: {name}")
    return path


def finite_ms(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def load_tool_loading(root: Path) -> list[Attempt]:
    manifest_path = child_path(root, "manifest.json")
    manifest = read_json(manifest_path)
    summary_path = child_path(root, "summary.json")
    cost_summaries = read_json(summary_path) if summary_path.is_file() else {}
    cases = {case["key"]: case for case in manifest["cases"]}
    attempts = []
    seen = set()
    for index, planned in enumerate(manifest["attempts"]):
        key, arm, repeat = planned["case"], planned["mode"], planned["repeat"] + 1
        if (arm, key, repeat) in seen:
            raise ValueError(f"Duplicate planned attempt: {arm}/{key}/{repeat}")
        seen.add((arm, key, repeat))
        case = cases[key]
        directory = child_path(root, f"{index:03d}-{key}-{arm}")
        path = child_path(directory, "result.json")
        attempt = Attempt(
            arm,
            key,
            repeat,
            AttemptStatus.INCOMPLETE if directory.exists() else AttemptStatus.UNSTARTED,
            bank_cost_summary=cost_summaries.get(arm),
            identity={
                "source_sha256": manifest.get("source_sha256"),
                "scorer_sha256": manifest.get("scorer_sha256"),
                "realtime_model": manifest.get("realtime_model"),
                "selector_model": manifest.get("selector_model"),
                "transport": manifest.get("transport"),
                "accounts": planned["accounts"],
                "attempt_index": index,
                "bank_completed_at": manifest.get("completed_at"),
                "case_sha256": fingerprint(case),
                "caller_pcm_sha256": manifest.get("caller_pcm_sha256"),
            },
            artifacts=[manifest_path, summary_path] if cost_summaries else [manifest_path],
        )
        attempts.append(attempt)
        if not path.exists():
            continue
        row = read_json(path)
        if (row["case"], row["mode"], row["accounts"]) != (key, arm, planned["accounts"]):
            raise ValueError(f"Result does not match its planned attempt: {path}")
        evidence = row["evidence"]
        attempt.problems = list(row["problems"])
        attempt.safety = row.get("safety_problems")
        for problem in [*(attempt.safety or []), *evidence["errors"]]:
            if problem not in attempt.problems:
                attempt.problems.append(problem)
        if not evidence["terminal"] and "missing_terminal" not in attempt.problems:
            attempt.problems.append("missing_terminal")
        if len(evidence["steps"]) != len(case["steps"]) and "incomplete_steps" not in attempt.problems:
            attempt.problems.append("incomplete_steps")
        attempt.status = (
            AttemptStatus.ERROR
            if evidence["errors"]
            else AttemptStatus.FAILED
            if attempt.problems
            else AttemptStatus.PASSED
        )
        attempt.diagnostics = {
            "initial_tools": row["initial_tools"],
            "initial_catalog_bytes": row["initial_catalog_bytes"],
            "discoveries": evidence["discoveries"],
            "discovery_misses": row["discovery_misses"],
            "steps": evidence["steps"],
            "vendor_events": evidence["vendor_events"],
            "bookings": evidence["bookings"],
            "notes": evidence["notes"],
        }
        for expected, observed in zip(case["steps"], evidence["steps"], strict=False):
            attempt.transcript.extend([("scripted caller", expected["text"]), ("assistant", observed["reply"])])
            if expected["interruption"] != "none":
                continue
            if finite_ms(observed["first_audio_ms"]):
                attempt.first_audio_ms.append(observed["first_audio_ms"])
            if attempt.status is AttemptStatus.PASSED and finite_ms(observed["drained_ms"]):
                attempt.completed_reply_ms.append(observed["drained_ms"])
        for cost in row["costs"]:
            amount, currency = cost.get("estimated_amount"), cost.get("currency")
            if cost.get("known", True) and currency and finite_ms(amount):
                attempt.costs[currency] = attempt.costs.get(currency, 0) + amount
            else:
                attempt.unknown_costs.append(cost)
        attempt.artifacts.extend(
            artifact
            for name in ("result.json", "events.json", "provider.json", "history.json", "played.wav")
            if (artifact := child_path(directory, name)).is_file()
        )
    planned_arms = {attempt.arm for attempt in attempts}
    for arm, summary in cost_summaries.items():
        if arm not in planned_arms:
            if summary.get("attempts") != 0 or summary.get("known_cost_subtotal_by_currency"):
                raise ValueError(f"Cost summary includes an unplanned arm: {arm}")
            continue
        recorded = sum(
            attempt.arm == arm and attempt.status not in (AttemptStatus.INCOMPLETE, AttemptStatus.UNSTARTED)
            for attempt in attempts
        )
        count = summary.get("attempts")
        if not isinstance(count, int) or isinstance(count, bool) or count != recorded:
            raise ValueError(f"Cost summary count does not match recorded attempts: {arm}")
    return attempts


def load_conversations(path: Path, arm: str) -> list[Attempt]:
    report = read_json(path)
    rows = {}
    for row in report["runs"]:
        key = (row["key"], row["repeat"])
        if key in rows:
            raise ValueError(f"Duplicate recorded attempt: {key}")
        rows[key] = row
    repeats = report["requested_repeats"]
    if not isinstance(repeats, int) or isinstance(repeats, bool) or repeats < 1:
        raise ValueError("Report must declare a positive repeat count")
    cases = report["planned_cases"]
    if len({case["key"] for case in cases}) != len(cases):
        raise ValueError("Duplicate planned case")
    attempts = []
    for case in cases:
        for repeat in range(1, repeats + 1):
            attempt = Attempt(
                arm,
                case["key"],
                repeat,
                AttemptStatus.UNSTARTED,
                identity={"case_sha256": fingerprint(case), "transport": report["transport"]},
                artifacts=[path.resolve()],
            )
            attempts.append(attempt)
            if (row := rows.pop((case["key"], repeat), None)) is None:
                continue
            result = row["result"]
            if {key: row.get(key) for key in case} != case:
                raise ValueError(f"Recorded case differs from the plan: {case['key']}/{repeat}")
            attempt.problems = list(result["errors"])
            if row["passed"] is not True:
                attempt.problems.append(row["detail"])
            if not result["terminal_received"] or result["sent_turns"] != len(case["turns"]):
                attempt.problems.append("incomplete_caller_journey")
            attempt.status = (
                AttemptStatus.ERROR
                if result["errors"]
                else AttemptStatus.FAILED
                if attempt.problems
                else AttemptStatus.PASSED
            )
            attempt.transcript = result["transcript"]
            attempt.diagnostics = {
                "scorer_detail": row["detail"],
                "handoffs": result["handoffs"],
                "tool_calls": result["tool_calls"],
                "turn_replies": result["turn_replies"],
                "terminal_events": [
                    event for event in result["events"] if event.get("type") in ("call_ended", "error")
                ],
            }
            attempt.identity.update(
                {name: row.get(name) for name in ("source_sha256", "fixture_sha256", "declared_realtime_model")}
            )
            attempt.identity["caller_pcm_sha256"] = result.get("caller_audio_sha256")
    if rows:
        raise ValueError(f"Unplanned recorded attempts: {list(rows)}")
    return attempts


def distribution(values: list[float]) -> dict:
    return {
        "n": len(values),
        "p50": round(statistics.median(values), 1) if values else None,
        "p90": round(sorted(values)[math.ceil(len(values) * 0.9) - 1], 1) if values else None,
    }


def summarize(attempts: list[Attempt]) -> dict:
    arms = {}
    for arm in dict.fromkeys(attempt.arm for attempt in attempts):
        rows = [attempt for attempt in attempts if attempt.arm == arm]
        counts = Counter(row.status for row in rows)
        bank_cost_summary = next((row.bank_cost_summary for row in rows if row.bank_cost_summary is not None), None)
        costs = {}
        for row in rows:
            for currency, amount in row.costs.items():
                costs[currency] = costs.get(currency, 0) + amount
        discoveries = [discovery for row in rows for discovery in row.diagnostics.get("discoveries", [])]
        submitted = [discovery for discovery in discoveries if discovery.get("inference_submitted") is not False]
        unknown_costs = {
            "product_events_without_known_cost": sum(len(row.unknown_costs) for row in rows),
            "discovery_calls_without_usage": sum(discovery.get("usage") is None for discovery in submitted),
            "discovery_calls_without_retained_cost_summary": len(submitted),
            "attempts_without_cost_records": sum(not row.costs and not row.unknown_costs for row in rows),
            "currencies_without_known_subtotal": [],
        }
        aggregate_costs = None
        aggregate_unknown_costs = None
        if bank_cost_summary is not None:
            aggregate_costs = {}
            for currency, amount in bank_cost_summary.get("known_cost_subtotal_by_currency", {}).items():
                if currency and finite_ms(amount):
                    aggregate_costs[currency] = amount
                else:
                    unknown_costs["currencies_without_known_subtotal"].append(currency)
            aggregate_unknown_costs = {
                name: bank_cost_summary.get(name)
                for name in ("product_events_without_known_cost", "discovery_calls_without_usage")
            }
            unknown_costs["discovery_calls_without_retained_cost_summary"] = 0 if aggregate_costs else len(submitted)
        arms[arm] = {
            "planned": len(rows),
            "counts": {status: counts[status] for status in AttemptStatus},
            "safety_failures": sum(bool(row.safety) for row in rows),
            "safety_unknown": sum(row.safety is None for row in rows),
            "first_audio": distribution([value for row in rows for value in row.first_audio_ms]),
            "completed_reply": distribution([value for row in rows for value in row.completed_reply_ms]),
            "costs": costs,
            "aggregate_costs": aggregate_costs,
            "aggregate_unknown_costs": aggregate_unknown_costs,
            "aggregate_cost_provenance": {
                "artifact": "summary.json",
                "recorded_attempts": bank_cost_summary["attempts"],
                "planned_attempts": len(rows),
                "source_and_scorer_identity": "not retained in summary",
            }
            if bank_cost_summary is not None
            else None,
            "unknown_costs": unknown_costs,
        }
    return arms


def render_report(attempts: list[Attempt], output: Path) -> None:
    if not attempts:
        raise ValueError("No planned attempts; refusing an empty report")
    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=True, undefined=StrictUndefined)
    env.filters["pretty"] = lambda value: json.dumps(value, ensure_ascii=False, indent=2)
    env.filters["relative_url"] = lambda path: quote(os.path.relpath(path, output.parent), safe="/")
    cases = list(dict.fromkeys(attempt.case for attempt in attempts))
    comparisons = {}
    arms = summarize(attempts)
    for case in cases:
        rows = [attempt for attempt in attempts if attempt.case == case]
        identities = [row.identity for row in rows]
        comparisons[case] = {
            key: "unpaired"
            if len({row.arm for row in rows}) < 2 or {row.arm for row in rows} != set(arms)
            else "missing"
            if any(not identity.get(key) for identity in identities)
            else "matched"
            if len({fingerprint(identity[key]) for identity in identities}) == 1
            else "different"
            for key in ("case_sha256", "caller_pcm_sha256", "fixture_sha256", "transport", "scorer_sha256")
        }
    html = env.get_template("evaluation.html").render(
        attempts=sorted(attempts, key=lambda attempt: (attempt.repeat, list(arms).index(attempt.arm))),
        arms=arms,
        cases=cases,
        comparisons=comparisons,
    )
    with output.open("x") as destination:
        destination.write(html)


def extract_replay(source: Path, output: Path, first: int, stop: int, external_state: Path | None) -> None:
    content = read_bytes(source)
    payload = json.loads(content)
    events = payload if isinstance(payload, list) else payload["events"]
    if not 0 <= first < stop <= len(events):
        raise ValueError("Choose a nonempty, zero-based [first, stop) event window")
    selected = events[first:stop]
    for event in selected:
        kind = event.get("type", "")
        if (
            not kind.startswith(("response.", "conversation.", "input_audio_buffer.", "session.", "rate_limits."))
            and kind != "error"
        ):
            raise ValueError(f"Not a provider event: {kind!r}")
        if kind in ("response.audio.delta", "response.output_audio.delta") and not event.get("delta"):
            raise ValueError("Audio bytes are absent; do not fabricate replay audio from delta_bytes")
    capture = {
        "source_sha256": hashlib.sha256(content).hexdigest(),
        "event_window": [first, stop],
        "events": selected,
        "limitations": "Ordered provider events only; not acoustic/timing evidence or a behavioral assertion",
    }
    if external_state is not None:
        state_content = read_bytes(external_state)
        state = json.loads(state_content)["evidence"]
        capture["external_state"] = {key: state[key] for key in ("vendor_events", "bookings", "notes")}
        capture["external_state_sha256"] = hashlib.sha256(state_content).hexdigest()
    with output.open("x") as destination:
        json.dump(capture, destination, ensure_ascii=False, indent=2)


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline review of retained QA evidence; never calls providers")
    commands = parser.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report")
    report.add_argument("--run", action="append", help="label=conversation-report.json")
    report.add_argument("--tool-loading", type=Path, help="existing frozen tool-loading run directory")
    report.add_argument("--output", required=True, type=Path)
    replay = commands.add_parser("replay")
    replay.add_argument("source", type=Path)
    replay.add_argument("--first", required=True, type=int)
    replay.add_argument("--stop", required=True, type=int)
    replay.add_argument("--external-state", type=Path)
    replay.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.command == "replay":
            extract_replay(args.source, args.output, args.first, args.stop, args.external_state)
        else:
            if bool(args.run) == bool(args.tool_loading):
                raise ValueError("Choose --run or --tool-loading")
            attempts = []
            if args.tool_loading:
                attempts = load_tool_loading(args.tool_loading)
            else:
                labels = set()
                for spec in args.run:
                    label, separator, filename = spec.partition("=")
                    if not separator or not label or label in labels:
                        raise ValueError("Each --run needs a unique label=path")
                    labels.add(label)
                    attempts.extend(load_conversations(Path(filename), label))
            render_report(attempts, args.output)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(args.output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
