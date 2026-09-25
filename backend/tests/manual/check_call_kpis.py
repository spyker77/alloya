import argparse
import asyncio
import json
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.manual._helper import DEFAULT_DB_URL

ANSWER_SOURCES = ("provider", "off_band_answer")
LADDER_KEYS = (
    "provider_cancelled_response",
    "dead_turn_reprompt",
    "dead_turn_escalated",
    "response_owed_reconnect",
    "response_owed",
)
PERCENTILES = (0.5, 0.9)
AMBIGUITY_CONTEXT = 4
BUDGET_SLICES = (
    "silence_wait_ms",
    "spacing_ms",
    "provider_lead_ms",
    "provider_audio_ms",
    "answer_tail_ms",
    "felt_ms",
    "search_ms",
    "generation_ms",
    "verdict_ms",
    "synthesis_ms",
    "rescue_wait_ms",
    "rescue_lead_ms",
    "announce_ms",
    "swap_ms",
    "destination_ms",
)
PREPARED_STAGES = ("verdict_done", "synthesis_done")
LAST_ATTEMPT_STAGES = ("announcement_started", "announcement_done")


def percentile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(share * len(ordered) + 0.5) - 1))
    return ordered[index]


def call_records(payload: object) -> list[dict]:
    found: list[dict] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("compensations"), dict) and isinstance(payload.get("turn_latency"), dict):
            found.append(payload)
        else:
            for value in payload.values():
                found.extend(call_records(value))
    elif isinstance(payload, list):
        for value in payload:
            found.extend(call_records(value))
    return found


def ambiguity_captures(tape: list[dict], context: int) -> list[list[dict]]:
    captures: list[list[dict]] = []
    for index, entry in enumerate(tape):
        if entry.get("kind") == "transcript" and entry.get("ambiguous"):
            captures.append(tape[max(0, index - context) : index + 1])
    return captures


def _between(stages: dict[str, int], start: str, end: str) -> int | None:
    return stages[end] - stages[start] if start in stages and end in stages else None


def heard_tape(record: dict, turns: list[dict]) -> list[dict]:
    tape = list(record.get("turn_tape") or [])
    if tape or not record.get("stages"):
        return tape
    commits = [
        {
            "kind": "commit",
            "at_ms": turn["speech_stopped_at_ms"],
            "caller_turn": index,
            "reason": "heard",
            "provisional": False,
            "vad_closed_at_ms": turn["speech_stopped_at_ms"],
        }
        for index, turn in enumerate(turns, 1)
    ]
    return commits + list(record["stages"])


def turn_budget(tape: list[dict], turns: list[dict]) -> list[dict]:
    heard_by_stop = {turn["speech_stopped_at_ms"]: turn for turn in turns}
    pending_eou: list[dict] = []
    opened: list[dict] = []
    for entry in sorted(tape, key=lambda item: item["at_ms"]):
        kind = entry["kind"]
        if kind == "eou":
            pending_eou.append(entry)
        elif kind == "commit" and "vad_closed_at_ms" in entry:
            if opened and opened[-1]["commit"]["vad_closed_at_ms"] == entry["vad_closed_at_ms"]:
                continue
            opened.append(
                {
                    "commit": entry,
                    "committed_at": entry["at_ms"],
                    "eou": pending_eou,
                    "request": None,
                    "response": None,
                    "stages": {},
                }
            )
            pending_eou = []
        elif kind == "confirm" and opened:
            opened[-1]["committed_at"] = entry["at_ms"]
        elif kind == "request" and opened and opened[-1]["request"] is None:
            opened[-1]["request"] = entry
        elif kind == "response" and opened and opened[-1]["request"] is not None and opened[-1]["response"] is None:
            opened[-1]["response"] = entry
        elif kind == "stage" and opened:
            if entry["stage"] in LAST_ATTEMPT_STAGES:
                opened[-1]["stages"][entry["stage"]] = entry["at_ms"]
            else:
                opened[-1]["stages"].setdefault(entry["stage"], entry["at_ms"])
    rows: list[dict] = []
    for index, turn in enumerate(opened, 1):
        commit, request, response = turn["commit"], turn["request"], turn["response"]
        heard = heard_by_stop.get(commit["vad_closed_at_ms"])
        first_audio = heard["first_audio_at_ms"] if heard else None
        answer = heard["answer_at_ms"] if heard else None
        stages = turn["stages"]
        prepared = max((stages[name] for name in PREPARED_STAGES if name in stages), default=None)
        rows.append(
            {
                "turn": index,
                "reason": commit["reason"],
                "silence_wait_ms": turn["committed_at"] - commit["vad_closed_at_ms"],
                "spacing_ms": request["at_ms"] - turn["committed_at"] if request else None,
                "provider_lead_ms": response["at_ms"] - request["at_ms"] if request and response else None,
                "provider_audio_ms": first_audio - response["at_ms"]
                if response and first_audio is not None and heard["first_audio_source"] == "provider"
                else None,
                "answer_tail_ms": answer - first_audio if answer is not None and first_audio is not None else None,
                "felt_ms": answer - commit["vad_closed_at_ms"] if answer is not None else None,
                "search_ms": _between(stages, "search_started", "search_done"),
                "generation_ms": _between(stages, "search_done", "generation_done"),
                "verdict_ms": _between(stages, "generation_done", "verdict_done"),
                "synthesis_ms": _between(stages, "generation_done", "synthesis_done"),
                "rescue_wait_ms": stages["rescue_playback"] - prepared
                if prepared is not None and "rescue_playback" in stages
                else None,
                "rescue_lead_ms": stages["rescue_playback"] - commit["vad_closed_at_ms"]
                if "rescue_playback" in stages
                else None,
                "announce_ms": _between(stages, "announcement_started", "announcement_done"),
                "swap_ms": _between(stages, "announcement_done", "swap_done"),
                "destination_ms": answer - stages["swap_done"]
                if answer is not None and "swap_done" in stages
                else None,
                "eou_scoring_ms": [entry["scoring_ms"] for entry in turn["eou"]],
                "eou_probabilities": [entry["probability"] for entry in turn["eou"]],
            }
        )
    return rows


def score_call(record: dict, origin: str) -> dict:
    latency = record["turn_latency"]
    felt = list((latency.get("felt") or {}).get("values_ms") or [])
    first_audio = list((latency.get("first_audio") or {}).get("values_ms") or [])
    sources = latency.get("sources") or {}
    turn_count = int(latency.get("turn_count") or 0)
    unanswered = latency.get("unanswered")
    if unanswered is None:
        unanswered = max(0, turn_count - len(felt))
    compensations = {key: int(value) for key, value in record["compensations"].items()}
    return {
        "origin": origin,
        "turn_count": turn_count,
        "answered": len(felt),
        "unanswered": int(unanswered),
        "felt_ms": felt,
        "first_audio_ms": first_audio,
        "answer_sources": dict(sources.get("answer") or {}),
        "first_audio_sources": dict(sources.get("first_audio") or {}),
        "compensations": compensations,
        "ladder_events": sum(compensations.get(key, 0) for key in LADDER_KEYS),
        "caller_turns": dict(record.get("caller_turns") or {}),
        "ambiguity": ambiguity_captures(list(record.get("turn_tape") or []), AMBIGUITY_CONTEXT),
        "budget": turn_budget(heard_tape(record, list(latency.get("turns") or [])), list(latency.get("turns") or [])),
    }


def slice_stats(values: list[float]) -> dict:
    return {f"p{int(share * 100)}": percentile(values, share) for share in PERCENTILES} | {"turns": len(values)}


def summarize(calls: list[dict]) -> dict:
    budget = {
        name: slice_stats([row[name] for call in calls for row in call["budget"] if row[name] is not None])
        for name in BUDGET_SLICES
    }
    scores = [ms for call in calls for row in call["budget"] for ms in row["eou_scoring_ms"]]
    eou_scoring = {f"p{int(share * 100)}": percentile(scores, share) for share in PERCENTILES} if scores else {}
    felt = [value for call in calls for value in call["felt_ms"]]
    first_audio = [value for call in calls for value in call["first_audio_ms"]]
    answer_sources: Counter[str] = Counter()
    first_audio_sources: Counter[str] = Counter()
    compensation_calls: Counter[str] = Counter()
    compensation_totals: Counter[str] = Counter()
    for call in calls:
        answer_sources.update(call["answer_sources"])
        first_audio_sources.update(call["first_audio_sources"])
        compensation_totals.update(call["compensations"])
        compensation_calls.update({key: 1 for key, value in call["compensations"].items() if value})
    attributed = [call for call in calls if call["first_audio_sources"]]
    return {
        "calls": len(calls),
        "calls_with_source_attribution": len(attributed),
        "answered_turns": len(felt),
        "unanswered_turns": sum(call["unanswered"] for call in calls),
        "felt_ms": {f"p{int(share * 100)}": percentile(felt, share) for share in PERCENTILES}
        | {"max": max(felt) if felt else None},
        "first_audio_ms": {f"p{int(share * 100)}": percentile(first_audio, share) for share in PERCENTILES},
        "answer_sources": dict(answer_sources),
        "first_audio_sources": dict(first_audio_sources),
        "calls_with_ladder_events": sum(1 for call in calls if call["ladder_events"]),
        "budget": budget,
        "eou_scoring_ms": eou_scoring,
        "ambiguous_transcripts": sum(len(call["ambiguity"]) for call in calls),
        "calls_with_ambiguity": sum(1 for call in calls if call["ambiguity"]),
        "compensation_call_shares": {
            key: round(compensation_calls[key] / len(calls), 3) for key in sorted(compensation_calls)
        }
        if calls
        else {},
        "compensation_totals": dict(sorted(compensation_totals.items())),
        "answer_verdicts": {
            "rejected": compensation_totals["kb_unconfirmed_action"],
            "cut": compensation_totals["kb_answer_cut"],
        },
    }


def load_harness_calls(paths: list[Path]) -> list[dict]:
    calls: list[dict] = []
    for path in paths:
        try:
            payload = json.loads(path.read_text())
        except OSError, ValueError:
            continue
        calls.extend(score_call(record, path.name) for record in call_records(payload))
    return calls


async def load_db_calls(db_url: str, since: datetime) -> list[dict]:
    engine = create_async_engine(db_url, echo=False)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT id, cost_details FROM calls "
                    "WHERE created_at >= :since AND cost_details ? 'turn_latency' AND cost_details ? 'compensations'"
                ),
                {"since": since},
            )
            return [score_call(details, f"call:{call_id}") for call_id, details in rows.fetchall() if details]
    finally:
        await engine.dispose()


def _tape_line(entry: dict) -> str:
    kind = entry.get("kind")
    if kind == "transcript":
        return f"{entry['at_ms']}ms transcript raw={entry.get('raw')!r} delta={entry.get('delta')!r} ambiguous={entry.get('ambiguous')}"
    if kind == "commit":
        return f"{entry['at_ms']}ms commit {entry.get('reason')}{' provisional' if entry.get('provisional') else ''}"
    return f"{entry['at_ms']}ms {kind}"


def print_summary(summary: dict, calls: list[dict]) -> None:
    print(
        f"calls={summary['calls']} attributed={summary['calls_with_source_attribution']} "
        f"answered_turns={summary['answered_turns']} unanswered_turns={summary['unanswered_turns']}"
    )
    print(f"answer felt ms: {summary['felt_ms']}   first audio ms: {summary['first_audio_ms']}")
    print(f"answer sources: {summary['answer_sources']}   first-audio sources: {summary['first_audio_sources']}")
    print(f"calls with ladder events: {summary['calls_with_ladder_events']}/{summary['calls']}")
    budget = summary["budget"]
    if any(slice_stats["turns"] for slice_stats in budget.values()):
        print("turn budget (ms):")
        for name in BUDGET_SLICES:
            stats = budget[name]
            print(f"  {name:20s} p50 {stats['p50']!s:>8} p90 {stats['p90']!s:>8}  turns {stats['turns']}")
        if summary["eou_scoring_ms"]:
            print(
                f"  eou scoring          p50 {summary['eou_scoring_ms']['p50']} p90 {summary['eou_scoring_ms']['p90']}"
            )
    print(
        f"ambiguous transcripts: {summary['ambiguous_transcripts']} "
        f"in {summary['calls_with_ambiguity']}/{summary['calls']} calls"
    )
    for call in calls:
        for capture in call["ambiguity"]:
            trail = " | ".join(_tape_line(entry) for entry in capture)
            print(f"  ambiguity: {call['origin']} turn {capture[-1]['caller_turn']}: {trail}")
    for key, share in sorted(summary["compensation_call_shares"].items(), key=lambda item: -item[1]):
        print(f"  {key:36s} calls {share:>5.0%}  total {summary['compensation_totals'][key]}")
    verdicts = summary["answer_verdicts"]
    print(f"answer verdicts: rejected {verdicts['rejected']} cut {verdicts['cut']}")
    worst = sorted(calls, key=lambda call: max(call["felt_ms"], default=0), reverse=True)[:5]
    for call in worst:
        print(
            f"  slowest: {call['origin']} felt_max={max(call['felt_ms'], default=None)} "
            f"ladder={call['ladder_events']} unanswered={call['unanswered']}"
        )


async def main() -> int:
    parser = argparse.ArgumentParser(
        description="Score stored calls on answer latency by source and compensation rates."
    )
    parser.add_argument("--harness-glob", default="output/*.json")
    parser.add_argument("--since-hours", type=float, default=72.0)
    parser.add_argument("--db", action="store_true")
    parser.add_argument("--db-url", default=DEFAULT_DB_URL)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    since = datetime.now(UTC) - timedelta(hours=args.since_hours)
    paths = [
        path
        for path in Path().glob(args.harness_glob)
        if path.is_file() and datetime.fromtimestamp(path.stat().st_mtime, UTC) >= since
    ]
    calls = load_harness_calls(sorted(paths))
    if args.db:
        calls.extend(await load_db_calls(args.db_url, since))
    summary = summarize(calls)
    print_summary(summary, calls)
    output = args.output or Path("output") / f"call-kpis-{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps({"since": since.isoformat(), "summary": summary, "calls": calls}, ensure_ascii=False, indent=2)
    )
    print(f"Evidence: {output}")
    return 0 if calls else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
