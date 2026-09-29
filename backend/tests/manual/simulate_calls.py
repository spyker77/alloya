import argparse
import os
import statistics
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path

import orjson

from tests.handlers._simulation import LEGS, OPEN_FINDINGS, simulate

OUTPUT = Path(__file__).resolve().parents[2] / "output" / "simulation"
CHUNK_SIZE = 8


def run(job: tuple[int, str, bool]) -> dict:
    seed, leg, cancel_on_uncommitted_audio = job
    outcome = simulate(seed, leg, cancel_on_uncommitted_audio)
    return {
        "seed": seed,
        "leg": leg,
        "virtual_seconds": outcome.virtual_seconds,
        "violations": [asdict(violation) for violation in outcome.violations],
        "reply_gaps": outcome.reply_gaps,
        "compensations": dict(outcome.compensations),
        "knowledge": dict(outcome.knowledge),
        "scenario": asdict(outcome.scenario),
        "turn_tape": outcome.tape if outcome.violations else [],
    }


def percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))] if ordered else 0.0


def report(results: list[dict], wall: float, output: Path) -> int:
    kinds: dict[str, list[tuple[str, int]]] = defaultdict(list)
    compensations: Counter[str] = Counter()
    knowledge: Counter[str] = Counter()
    gaps: list[float] = []
    virtual = 0.0
    for result in results:
        virtual += result["virtual_seconds"]
        gaps.extend(result["reply_gaps"])
        compensations.update(result["compensations"])
        knowledge.update(result["knowledge"])
        for kind in sorted({violation["kind"] for violation in result["violations"]}):
            kinds[kind].append((result["leg"], result["seed"]))
        if result["violations"]:
            output.mkdir(parents=True, exist_ok=True)
            path = output / f"{result['leg']}-{result['seed']}.json"
            path.write_bytes(orjson.dumps(result, default=str, option=orjson.OPT_INDENT_2))
    print(
        f"{len(results)} simulated calls, {virtual / 60:.0f} simulated minutes in {wall:.1f} s "
        f"({len(results) / wall * 60:.0f} calls a minute)"
    )
    print(
        f"reply gap after a caller turn: p50 {percentile(gaps, 0.5):.2f} s, "
        f"p90 {percentile(gaps, 0.9):.2f} s, p99 {percentile(gaps, 0.99):.2f} s, "
        f"mean {statistics.fmean(gaps) if gaps else 0.0:.2f} s"
    )
    print("compensations:", ", ".join(f"{kind}={count}" for kind, count in compensations.most_common()) or "none")
    print("knowledge:", ", ".join(f"{kind}={count}" for kind, count in sorted(knowledge.items())) or "none")
    if not kinds:
        print("every invariant held")
        return 0
    for kind, found in sorted(kinds.items()):
        seeds = ", ".join(f"{leg}:{seed}" for leg, seed in found[:12])
        label = "OPEN FINDING" if kind in OPEN_FINDINGS else "VIOLATION"
        print(f"{label} {kind}: {len(found)} calls — {seeds}{' …' if len(found) > 12 else ''}")
    print(f"failing calls written to {output}")
    return int(bool(kinds.keys() - OPEN_FINDINGS.keys()))


def main() -> int:
    parser = argparse.ArgumentParser(description="Seeded deterministic simulation of the voice engine")
    parser.add_argument("--seeds", type=int, default=1000)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--legs", default=",".join(LEGS))
    parser.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    parser.add_argument("--cancel-on-uncommitted-audio", action="store_true")
    args = parser.parse_args()
    legs = [leg for leg in args.legs.split(",") if leg]
    if args.seeds <= 0 or args.workers <= 0 or not legs:
        parser.error("seeds and workers must be positive; select at least one leg")
    unknown = sorted(set(legs) - set(LEGS))
    if unknown:
        parser.error(f"unknown legs {unknown}; known: {list(LEGS)}")
    jobs = [
        (seed, leg, args.cancel_on_uncommitted_audio)
        for seed in range(args.start, args.start + args.seeds)
        for leg in legs
    ]
    started = time.perf_counter()
    with ProcessPoolExecutor(args.workers) as pool:
        results = list(pool.map(run, jobs, chunksize=CHUNK_SIZE))
    return report(results, time.perf_counter() - started, OUTPUT)


if __name__ == "__main__":
    raise SystemExit(main())
