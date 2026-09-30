import argparse
import asyncio
import re
import sys
from dataclasses import dataclass, field

from src.ai.call_analyst import analyze_post_call
from src.enums.assistant import AgentRoleEnum
from src.schemas.role_config import ROLE_CONFIGS
from tests.manual._summary_cases import SUMMARY_CASES, SummaryCase, summary_messages

ASSISTANT_AGENCY = ("ассистент", "напомин", "предлож", "связал", "звонил", "позвонил", "оставил сообщение", "пытал")


@dataclass
class SummaryStats:
    named: int = 0
    nameable: int = 0
    flagged: int = 0
    outcome_ok: int = 0
    graded: int = 0
    errors: int = 0
    over_280: int = 0
    misses: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)


def normalize(summary: str) -> str:
    return re.sub(r"(?<=\d)[\s ,](?=\d)", "", summary.lower())


def score(case: SummaryCase, summary: str, outcome: str, stats: SummaryStats) -> None:
    said = normalize(summary)
    stats.graded += 1
    if len(summary) > 280:
        stats.over_280 += 1
    if outcome == case.expected_outcome:
        stats.outcome_ok += 1
    if case.request_stems:
        stats.nameable += 1
        if any(s in said for s in case.request_stems):
            stats.named += 1
        else:
            stats.misses.append(f"{case.name}: {summary[:130]}\n        why hard: {case.why_hard[:120]}")
    hit = [s for s in case.forbid_stems if s in said]
    if hit and not case.request_stems and any(m in said for m in ASSISTANT_AGENCY):
        hit = []
    if hit:
        stats.flagged += 1
        stats.flags.append(f"{case.name} [{','.join(hit)}]: {summary[:130]}\n        why hard: {case.why_hard[:120]}")


async def analyze_case(case: SummaryCase, system_prompt: str):
    out = await analyze_post_call(summary_messages(case.transcript), None, system_prompt, {})
    return out.outcome_summary, out.outcome.value


async def main_async(repeats: int, only: list[str], concurrency: int) -> int:
    cases = [c for c in SUMMARY_CASES if not only or c.name in only]
    if not cases:
        raise ValueError("No summary cases selected")
    system_prompt = ROLE_CONFIGS[AgentRoleEnum.CUSTOM].default_prompt
    limit = asyncio.Semaphore(concurrency)
    stats = SummaryStats()

    print(f"\n{'=' * 78}\nSUMMARY — {len(cases)} cases x {repeats} runs\n{'=' * 78}")

    async def one(case: SummaryCase, repeat: int) -> None:
        name = f"{case.name} [repeat {repeat + 1}]"
        async with limit:
            try:
                summary, outcome = await analyze_case(case, system_prompt)
            except Exception as exc:
                stats.errors += 1
                print(f"    {name}: ERROR {exc}", flush=True)
                return
            score(case, summary, outcome, stats)
            print(f"    [GENERATED] {name}: {outcome} — {summary!r}", flush=True)

    jobs = []
    for case in cases:
        jobs.extend(one(case, repeat) for repeat in range(repeats))
    await asyncio.gather(*jobs)

    named = f"{stats.named}/{stats.nameable}" if stats.nameable else "n/a"
    pct = f" ({stats.named / stats.nameable:.0%})" if stats.nameable else ""
    print("\nEVIDENCE-BOUND REPORT")
    print(f"  request markers : {named}{pct} (advisory)")
    print(f"  flagged markers : {stats.flagged}/{stats.graded} (advisory)")
    print(f"  outcome correct : {stats.outcome_ok}/{stats.graded}")
    print(f"  over 280 chars  : {stats.over_280}    errors: {stats.errors}")

    print(f"\n{'=' * 78}\nLEXICAL FLAGS (not factual verdicts)\n{'=' * 78}")
    for i in stats.flags[:12]:
        print(f"  {i}")
    print(f"\n{'=' * 78}\nMISSING REQUEST MARKERS\n{'=' * 78}")
    for m in stats.misses[:12]:
        print(f"  {m}")
    return int(stats.errors > 0 or stats.outcome_ok != len(cases) * repeats or stats.over_280 > 0)


def main() -> None:
    p = argparse.ArgumentParser(description="Diagnose request naming and outcome categories in post-call reports")
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--case", action="append", default=[])
    p.add_argument("--concurrency", type=int, default=8)
    a = p.parse_args()
    if a.repeats <= 0 or a.concurrency <= 0:
        p.error("--repeats and --concurrency must be positive")
    unknown = set(a.case) - {case.name for case in SUMMARY_CASES}
    if unknown:
        p.error(f"Unknown summary cases: {', '.join(sorted(unknown))}")
    sys.exit(asyncio.run(main_async(a.repeats, a.case, a.concurrency)))


if __name__ == "__main__":
    main()
