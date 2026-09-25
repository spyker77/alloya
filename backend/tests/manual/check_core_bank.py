import argparse
import json
import re
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from tests.manual import check_call_kpis as kpis
from tests.manual._dev_backend import (
    COMPOSE_FILE,
    Arm,
    interleave,
    parse_arm,
    parse_source,
    restart_backend,
)

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent
CORE_SCENARIOS = ("context_pickup", "clarify_then_route", "post_handoff_no_regreet", "grounded_round_trip")
DEFAULT_BLOCKS = 3
DEFAULT_RUNS = 2
LOG_TIMESTAMP = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})")
LOG_CALL = re.compile(r"Web call ([0-9a-f-]{36})")
LOG_COMMIT = re.compile(r"caller turn \d+ committed")
LOG_MARKS = {
    "cancelled": "provider cancelled the response",
    "reconnects": "reconnecting realtime session",
    "apologies": "apologise and end",
    "superseded": "reply_request_superseded",
    "ambiguous": "transcript_ambiguous",
}


class LogFollower:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        with self.path.open("a") as sink:
            while not self._stop.is_set():
                process = subprocess.Popen(
                    ["docker", "compose", "-f", str(COMPOSE_FILE), "logs", "-f", "--since", "5s", "backend"],
                    cwd=REPO_ROOT,
                    stdout=sink,
                    stderr=subprocess.DEVNULL,
                )
                while process.poll() is None and not self._stop.is_set():
                    time.sleep(0.5)
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
                if not self._stop.is_set():
                    time.sleep(1)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=30)


def log_window(text: str, start: datetime, end: datetime) -> str:
    lo = start.strftime("%Y-%m-%dT%H:%M:%S")
    hi = end.strftime("%Y-%m-%dT%H:%M:%S")
    kept = []
    for line in text.splitlines():
        match = LOG_TIMESTAMP.search(line)
        if match and lo <= match.group(1) <= hi:
            kept.append(line)
    return "\n".join(kept)


def log_counts(text: str) -> dict[str, Counter[str]]:
    per_call: dict[str, Counter[str]] = defaultdict(Counter)
    for line in text.splitlines():
        match = LOG_CALL.search(line)
        if not match:
            continue
        counts = per_call[match.group(1)]
        if LOG_COMMIT.search(line) and "provisionally" not in line:
            counts["committed"] += 1
        for key, needle in LOG_MARKS.items():
            if needle in line:
                counts[key] += 1
    return per_call


def arm_report(calls: list[dict], per_call: dict[str, Counter[str]]) -> dict:
    summary = kpis.summarize(calls)
    totals: Counter[str] = Counter()
    for counts in per_call.values():
        totals.update(counts)
    committed = totals["committed"]
    summary["log"] = {
        "calls": len(per_call),
        "committed_turns": committed,
        "cancellations_per_committed_turn": round(totals["cancelled"] / committed, 3) if committed else None,
        **{key: totals[key] for key in LOG_MARKS},
    }
    return summary


def run_block(arm: Arm, block: int, scenario_set: str, scenarios: str, runs: int, output_dir: Path) -> tuple[Path, int]:
    evidence = output_dir / f"{arm.name}-{block}.json"
    with (output_dir / f"{arm.name}-{block}.log").open("w") as sink:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.manual.check_team_collaboration",
                "--set",
                scenario_set,
                "--only",
                scenarios,
                "--runs",
                str(runs),
                "--output",
                str(evidence),
            ],
            cwd=BACKEND_DIR,
            stdout=sink,
            stderr=subprocess.STDOUT,
            check=False,
        )
    return evidence, result.returncode


def print_report(report: dict) -> None:
    for name, arm in report["arms"].items():
        felt = arm["felt_ms"]
        first = arm["first_audio_ms"]
        log = arm["log"]
        print(
            f"{name:>16}: calls={arm['calls']} answered={arm['answered_turns']} unanswered={arm['unanswered_turns']} "
            f"felt p50/p90={felt['p50']}/{felt['p90']} first p50={first['p50']} "
            f"cancel/turn={log['cancellations_per_committed_turn']} reconnects={log['reconnects']} "
            f"ambiguous={arm['ambiguous_transcripts']} ladder calls={arm['calls_with_ladder_events']}"
        )
        budget = arm["budget"]
        print(
            "                  budget p50 ms: "
            + " ".join(f"{name.removesuffix('_ms')}={budget[name]['p50']}" for name in kpis.BUDGET_SLICES)
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Interleaved core bank on the dev stack, scored per arm.")
    parser.add_argument("--label", default="core-bank")
    parser.add_argument("--blocks", type=int, default=DEFAULT_BLOCKS)
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--set", default="team", help="scenario set of check_team_collaboration")
    parser.add_argument("--only", default=",".join(CORE_SCENARIOS))
    parser.add_argument("--arm", action="append", default=[], help="name or name:KEY=VALUE,KEY=VALUE; repeatable")
    parser.add_argument(
        "--source",
        action="append",
        default=[],
        help="NAME=PATH: the arm NAME runs the backend tree at PATH (mounted at /app); repeatable",
    )
    parser.add_argument("--output-dir", type=Path, default=None)
    args = parser.parse_args()
    if args.blocks < 1 or args.runs < 1:
        parser.error("Blocks and runs must be positive")
    sources = dict(parse_source(spec) for spec in args.source)
    arms = [parse_arm(spec) for spec in args.arm] or [Arm("baseline", {}, None)]
    unknown = set(sources) - {arm.name for arm in arms}
    if unknown:
        parser.error(f"--source names no arm: {sorted(unknown)}")
    arms = [replace(arm, source=sources.get(arm.name)) for arm in arms]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    output_dir = args.output_dir or Path("output") / f"{args.label}-{stamp}"
    output_dir.mkdir(parents=True, exist_ok=False)
    follower = LogFollower(output_dir / "backend.log")
    follower.start()
    manifest: list[dict] = []
    try:
        for block, arm in interleave(arms, args.blocks):
            if not restart_backend(arm, output_dir):
                manifest.append({"block": block, "arm": arm.name, "error": "backend was not recreated with the arm"})
                continue
            started = datetime.now(UTC)
            evidence, code = run_block(arm, block, args.set, args.only, args.runs, output_dir)
            manifest.append(
                {
                    "block": block,
                    "arm": arm.name,
                    "evidence": str(evidence),
                    "returncode": code,
                    "started": started.isoformat(),
                    "ended": datetime.now(UTC).isoformat(),
                }
            )
            print(f"block {block} arm {arm.name}: rc={code} evidence={evidence}", flush=True)
    finally:
        restart_backend(Arm("restore", {}, None), output_dir)
        follower.stop()
    log_text = (output_dir / "backend.log").read_text(errors="ignore")
    report = {
        "label": args.label,
        "set": args.set,
        "scenarios": args.only,
        "runs": args.runs,
        "manifest": manifest,
        "arms": {},
    }
    for arm in arms:
        entries = [entry for entry in manifest if entry["arm"] == arm.name and "evidence" in entry]
        calls = kpis.load_harness_calls([Path(entry["evidence"]) for entry in entries])
        per_call: dict[str, Counter[str]] = {}
        for entry in entries:
            window = log_window(
                log_text,
                datetime.fromisoformat(entry["started"]),
                datetime.fromisoformat(entry["ended"]),
            )
            per_call.update(log_counts(window))
        report["arms"][arm.name] = arm_report(calls, per_call)
    (output_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print_report(report)
    print(f"Evidence: {output_dir}")
    return 0 if manifest and all(entry.get("returncode") == 0 for entry in manifest) else 1


if __name__ == "__main__":
    sys.exit(main())
