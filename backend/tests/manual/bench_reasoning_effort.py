"""Benchmark reasoning_effort impact on sentiment + outcome agents.

Tests all reasoning_effort levels (none, low, medium, high) against
real call transcripts to measure:
  - Quality: Do results change? Does sentiment/outcome drift?
  - Latency: How much slower is each level?
  - Cost: Output token increase from reasoning tokens?

Uses the OpenAI Responses API (``openai-responses:`` provider) which
supports ``reasoning_effort`` with structured output / function tools
for all GPT-5 family models (including gpt-5.4).

Usage:
    docker compose exec backend python -m tests.manual.bench_reasoning_effort
    docker compose exec backend python -m tests.manual.bench_reasoning_effort --model gpt-5.4
    docker compose exec backend python -m tests.manual.bench_reasoning_effort --call-id <uuid>
    docker compose exec backend python -m tests.manual.bench_reasoning_effort --rounds 3
"""

import argparse
import asyncio
import os
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path

# Ensure backend root is on the path.
_BACKEND_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

try:
    from dotenv import load_dotenv

    load_dotenv(Path(_BACKEND_ROOT) / ".env")
except ImportError:
    pass

if not os.environ.get("OPENAI_API_KEY"):
    print("OPENAI_API_KEY not set. Export it or add to backend/.env")
    sys.exit(1)

from _helper import DEFAULT_DB_URL

# GPT-5 family supports: "none", "low", "medium", "high"
EFFORT_LEVELS = ["none", "low", "medium", "high"]

DEFAULT_MODEL = "gpt-5.4"

# Pricing per million tokens (from MODEL_REGISTRY).
_MODEL_PRICING: dict[str, dict[str, float]] = {
    "gpt-5.2": {"input": 1.75, "output": 14.0},
    "gpt-5.4": {"input": 2.50, "output": 15.0},
}


@dataclass
class RunResult:
    effort: str
    agent: str
    latency_s: float
    input_tokens: int
    output_tokens: int
    cost_usd: float
    # Sentiment fields
    sentiment: str | None = None
    sentiment_score: float | None = None
    summary: str | None = None
    mood_points: int = 0
    # Outcome fields
    outcome: str | None = None
    confidence: float | None = None
    reasoning: str | None = None
    error: str | None = None


@dataclass
class TranscriptData:
    call_id: str
    transcript: str
    caller_turns: int


def fetch_transcripts(call_id: str | None, db_url: str, limit: int = 5) -> list[TranscriptData]:
    """Fetch call transcripts from the DB.

    `calls.id` is a Postgres UUID column (see src/models/_base.py). asyncpg
    accepts a `uuid.UUID` bound parameter directly, so we never manipulate hex
    or use MySQL-specific `UNHEX(...)`.
    """

    from uuid import UUID as UUIDType

    async def _query() -> list[TranscriptData]:
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine

        engine = create_async_engine(db_url, echo=False)
        try:
            if call_id:
                call_uuids: list[UUIDType] = [UUIDType(call_id)]
            else:
                # GROUP BY + aggregate in ORDER BY — DISTINCT would clash with
                # the non-projected ordering column under Postgres.
                find_stmt = text(
                    "SELECT c.id FROM calls c "
                    "JOIN messages m ON m.call_id = c.id "
                    "WHERE c.status = 'completed' AND m.speaker = 'caller' "
                    "GROUP BY c.id HAVING COUNT(*) >= 2 "
                    "ORDER BY MAX(c.created_at) DESC LIMIT :lim"
                )
                async with engine.connect() as conn:
                    find_result = await conn.execute(find_stmt, {"lim": limit})
                    call_uuids = [row[0] for row in find_result.fetchall()]

            if not call_uuids:
                print("No completed calls with caller transcript found")
                sys.exit(1)

            results = []
            for cid in call_uuids:
                stmt = text(
                    "SELECT m.speaker, m.content "
                    "FROM messages m "
                    "WHERE m.call_id = :cid AND m.speaker IN ('caller','assistant') "
                    "ORDER BY m.created_at"
                )
                async with engine.connect() as conn:
                    result = await conn.execute(stmt, {"cid": cid})
                    rows = result.fetchall()

                if not rows:
                    continue

                # Labels MUST match src/ai/call_analyst.py:_format_transcript so
                # the benchmark measures the same prompt shape the agents see in
                # production. Any drift here silently biases the benchmark.
                lines = []
                caller_turns = 0
                for row in rows:
                    speaker = "Собеседник" if row[0] == "caller" else "Ассистент"
                    lines.append(f"{speaker}: {row[1]}")
                    if row[0] == "caller":
                        caller_turns += 1

                results.append(
                    TranscriptData(
                        call_id=str(cid),
                        transcript="\n".join(lines),
                        caller_turns=caller_turns,
                    )
                )

            return results
        finally:
            await engine.dispose()

    return asyncio.run(_query())


def run_benchmark(transcripts: list[TranscriptData], rounds: int, model: str, model_pricing: dict) -> list[RunResult]:
    """Run both agents at all effort levels across transcripts."""

    async def _run() -> list[RunResult]:
        from pydantic_ai import Agent

        from src.ai.agents.outcome_agent import INSTRUCTIONS as OUTCOME_INSTRUCTIONS
        from src.ai.agents.outcome_agent import OutcomeDeps, OutcomeResult
        from src.ai.agents.sentiment_agent import INSTRUCTIONS as SENTIMENT_INSTRUCTIONS
        from src.ai.agents.sentiment_agent import SentimentResult
        from src.utils.time_utils import utcnow

        all_results: list[RunResult] = []

        for effort in EFFORT_LEVELS:
            print(f"\n{'=' * 60}")
            print(f'  reasoning_effort = "{effort}"')
            print(f"{'=' * 60}")

            settings = {"openai_reasoning_effort": effort}

            sent_agent = Agent(
                f"openai-responses:{model}",
                output_type=SentimentResult,
                instructions=SENTIMENT_INSTRUCTIONS,
                model_settings=settings,
                defer_model_check=True,
            )

            out_agent = Agent(
                f"openai-responses:{model}",
                deps_type=OutcomeDeps,
                output_type=OutcomeResult,
                model_settings=settings,
                defer_model_check=True,
            )

            @out_agent.instructions
            def build_instructions(ctx):
                return OUTCOME_INSTRUCTIONS.format(
                    current_time=ctx.deps.current_time.strftime("%Y-%m-%d %H:%M:%S"),
                )

            for t_idx, t in enumerate(transcripts):
                for r in range(rounds):
                    label = f"  Transcript {t_idx + 1}/{len(transcripts)}"
                    if rounds > 1:
                        label += f", round {r + 1}/{rounds}"

                    # --- Sentiment ---
                    print(f"{label} — sentiment...", end=" ", flush=True)
                    t0 = time.monotonic()
                    try:
                        result = await sent_agent.run(f"Проанализируй тональность этого звонка:\n\n{t.transcript}")
                        elapsed = time.monotonic() - t0
                        usage = result.usage()
                        cost = (
                            usage.input_tokens * model_pricing["input"] + usage.output_tokens * model_pricing["output"]
                        ) / 1_000_000

                        all_results.append(
                            RunResult(
                                effort=effort,
                                agent="sentiment",
                                latency_s=elapsed,
                                input_tokens=usage.input_tokens,
                                output_tokens=usage.output_tokens,
                                cost_usd=cost,
                                sentiment=result.output.sentiment.value,
                                sentiment_score=result.output.sentiment_score,
                                summary=result.output.summary,
                                mood_points=len(result.output.mood_curve),
                            )
                        )
                        print(
                            f"{result.output.sentiment.value} "
                            f"({result.output.sentiment_score:+.2f}), "
                            f"{usage.input_tokens}+{usage.output_tokens} tok, "
                            f"${cost:.6f}, {elapsed:.1f}s"
                        )
                    except Exception as e:
                        elapsed = time.monotonic() - t0
                        all_results.append(
                            RunResult(
                                effort=effort,
                                agent="sentiment",
                                latency_s=elapsed,
                                input_tokens=0,
                                output_tokens=0,
                                cost_usd=0,
                                error=str(e),
                            )
                        )
                        print(f"ERROR: {e}")

                    # --- Outcome ---
                    print(f"{label} — outcome...", end="  ", flush=True)
                    deps = OutcomeDeps(current_time=utcnow())

                    t0 = time.monotonic()
                    try:
                        result = await out_agent.run(
                            f"Классифицируй итог этого звонка:\n\n{t.transcript}",
                            deps=deps,
                        )
                        elapsed = time.monotonic() - t0
                        usage = result.usage()
                        cost = (
                            usage.input_tokens * model_pricing["input"] + usage.output_tokens * model_pricing["output"]
                        ) / 1_000_000

                        all_results.append(
                            RunResult(
                                effort=effort,
                                agent="outcome",
                                latency_s=elapsed,
                                input_tokens=usage.input_tokens,
                                output_tokens=usage.output_tokens,
                                cost_usd=cost,
                                outcome=result.output.outcome.value,
                                confidence=result.output.confidence,
                                reasoning=result.output.summary,
                            )
                        )
                        print(
                            f"{result.output.outcome.value} "
                            f"(conf={result.output.confidence:.2f}), "
                            f"{usage.input_tokens}+{usage.output_tokens} tok, "
                            f"${cost:.6f}, {elapsed:.1f}s"
                        )
                    except Exception as e:
                        elapsed = time.monotonic() - t0
                        all_results.append(
                            RunResult(
                                effort=effort,
                                agent="outcome",
                                latency_s=elapsed,
                                input_tokens=0,
                                output_tokens=0,
                                cost_usd=0,
                                error=str(e),
                            )
                        )
                        print(f"ERROR: {e}")

        return all_results

    return asyncio.run(_run())


def _safe_stdev(values: list[float]) -> float:
    return statistics.stdev(values) if len(values) > 1 else 0.0


def print_report(transcripts: list[TranscriptData], results: list[RunResult], rounds: int, model: str) -> None:
    """Print formatted comparison report."""
    W = 90

    print(f"\n{'=' * W}")
    print(f"  REASONING EFFORT BENCHMARK — {model}")
    print(f"{'=' * W}")
    print(f"  Transcripts: {len(transcripts)}")
    print(f"  Rounds:      {rounds}")
    print(f"  Total runs:  {len([r for r in results if not r.error])} successful")
    print()

    for agent_name in ["sentiment", "outcome"]:
        print(f"\n  {'─' * W}")
        print(f"  {agent_name.upper()} AGENT")
        print(f"  {'─' * W}")

        # Header
        print(
            f"  {'Effort':<10} {'Latency':>10} {'In tok':>10} {'Out tok':>10} "
            f"{'Cost':>12} {'Result':>20} {'Score/Conf':>12}"
        )
        print(f"  {'─' * 10} {'─' * 10} {'─' * 10} {'─' * 10} {'─' * 12} {'─' * 20} {'─' * 12}")

        for effort in EFFORT_LEVELS:
            runs = [r for r in results if r.effort == effort and r.agent == agent_name and not r.error]
            if not runs:
                print(f"  {effort:<10} — no successful runs —")
                continue

            latencies = [r.latency_s for r in runs]
            in_toks = [r.input_tokens for r in runs]
            out_toks = [r.output_tokens for r in runs]
            costs = [r.cost_usd for r in runs]

            if agent_name == "sentiment":
                # Most common sentiment
                sentiments = [r.sentiment for r in runs if r.sentiment]
                most_common = max(set(sentiments), key=sentiments.count) if sentiments else "—"
                scores = [r.sentiment_score for r in runs if r.sentiment_score is not None]
                avg_score = statistics.mean(scores) if scores else 0
                result_str = most_common
                score_str = f"{avg_score:+.2f}"
            else:
                outcomes = [r.outcome for r in runs if r.outcome]
                most_common = max(set(outcomes), key=outcomes.count) if outcomes else "—"
                confs = [r.confidence for r in runs if r.confidence is not None]
                avg_conf = statistics.mean(confs) if confs else 0
                result_str = most_common
                score_str = f"{avg_conf:.2f}"

            print(
                f"  {effort:<10} "
                f"{statistics.mean(latencies):>9.2f}s "
                f"{statistics.mean(in_toks):>10,.0f} "
                f"{statistics.mean(out_toks):>10,.0f} "
                f"${statistics.mean(costs):>11.6f} "
                f"{result_str:>20} "
                f"{score_str:>12}"
            )

    # Aggregate comparison table
    print(f"\n\n{'=' * W}")
    print("  AGGREGATE: LATENCY & COST BY EFFORT LEVEL (both agents combined)")
    print(f"{'=' * W}")
    print(
        f"  {'Effort':<10} {'Avg Latency':>12} {'Med Latency':>12} "
        f"{'Avg Out Tok':>12} {'Avg Cost':>12} {'Cost vs none':>14}"
    )
    print(f"  {'─' * 10} {'─' * 12} {'─' * 12} {'─' * 12} {'─' * 12} {'─' * 14}")

    none_cost = None
    for effort in EFFORT_LEVELS:
        runs = [r for r in results if r.effort == effort and not r.error]
        if not runs:
            print(f"  {effort:<10} — no successful runs —")
            continue

        latencies = [r.latency_s for r in runs]
        out_toks = [r.output_tokens for r in runs]
        costs = [r.cost_usd for r in runs]

        avg_cost = statistics.mean(costs)
        if effort == "none":
            none_cost = avg_cost
            delta_str = "baseline"
        elif none_cost and none_cost > 0:
            pct = ((avg_cost / none_cost) - 1) * 100
            delta_str = f"+{pct:.0f}%"
        else:
            delta_str = "—"

        print(
            f"  {effort:<10} "
            f"{statistics.mean(latencies):>11.2f}s "
            f"{statistics.median(latencies):>11.2f}s "
            f"{statistics.mean(out_toks):>12,.0f} "
            f"${avg_cost:>11.6f} "
            f"{delta_str:>14}"
        )

    # Quality consistency check
    print(f"\n\n{'=' * W}")
    print("  QUALITY CONSISTENCY: Do results change across effort levels?")
    print(f"{'=' * W}")

    for agent_name in ["sentiment", "outcome"]:
        print(f"\n  {agent_name.upper()}:")
        for t_idx, t in enumerate(transcripts):
            print(f"    Transcript {t_idx + 1} ({t.call_id[:13]}...):")
            for effort in EFFORT_LEVELS:
                runs = [r for r in results if r.effort == effort and r.agent == agent_name and not r.error]
                # Filter to this transcript's runs (by index position)
                # Each transcript contributes `rounds` runs per effort level
                start = t_idx * rounds
                end = start + rounds
                t_runs = runs[start:end] if end <= len(runs) else runs[start:]

                if not t_runs:
                    print(f"      {effort:<8} — no data —")
                    continue

                if agent_name == "sentiment":
                    labels = [f"{r.sentiment}({r.sentiment_score:+.2f})" for r in t_runs]
                else:
                    labels = [f"{r.outcome}({r.confidence:.2f})" for r in t_runs]
                print(f"      {effort:<8} {', '.join(labels)}")

    # Monthly cost projection
    print(f"\n\n{'=' * W}")
    print("  MONTHLY COST PROJECTION (post-call analysis: sentiment + outcome)")
    print(f"{'=' * W}")
    print(f"  {'Effort':<10} {'Cost/call':>12} {'300 calls/mo':>14} {'3K calls/mo':>14} {'30K calls/mo':>14}")
    print(f"  {'─' * 10} {'─' * 12} {'─' * 14} {'─' * 14} {'─' * 14}")

    for effort in EFFORT_LEVELS:
        sent_runs = [r for r in results if r.effort == effort and r.agent == "sentiment" and not r.error]
        out_runs = [r for r in results if r.effort == effort and r.agent == "outcome" and not r.error]

        if not sent_runs or not out_runs:
            continue

        avg_sent_cost = statistics.mean([r.cost_usd for r in sent_runs])
        avg_out_cost = statistics.mean([r.cost_usd for r in out_runs])
        per_call = avg_sent_cost + avg_out_cost

        print(
            f"  {effort:<10} "
            f"${per_call:>11.6f} "
            f"${per_call * 300:>13.2f} "
            f"${per_call * 3000:>13.2f} "
            f"${per_call * 30000:>13.2f}"
        )

    print(f"\n{'=' * W}")


def main():
    parser = argparse.ArgumentParser(description="Benchmark reasoning_effort on sentiment + outcome agents")
    parser.add_argument("--call-id", help="Specific call ID to analyze")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Model to benchmark (default: {DEFAULT_MODEL})")
    parser.add_argument("--rounds", type=int, default=3, help="Rounds per transcript per effort level (default: 3)")
    parser.add_argument("--transcripts", type=int, default=3, help="Number of transcripts to test (default: 3)")
    parser.add_argument("--db-url", default=DEFAULT_DB_URL, help="Database URL")
    args = parser.parse_args()

    model = args.model
    model_pricing = _MODEL_PRICING.get(model)
    if not model_pricing:
        print(f"Unknown model '{model}'. Available: {list(_MODEL_PRICING)}")
        sys.exit(1)

    print(f"Model: {model} (${model_pricing['input']}/{model_pricing['output']} per M tokens)")

    print("Fetching transcripts...")
    limit = 1 if args.call_id else args.transcripts
    transcripts = fetch_transcripts(args.call_id, args.db_url, limit=limit)
    print(f"  Found {len(transcripts)} transcript(s)")
    for i, t in enumerate(transcripts):
        print(f"    {i + 1}. {t.call_id} — {t.caller_turns} caller turns, {len(t.transcript)} chars")

    print(
        f"\nRunning benchmark: {len(EFFORT_LEVELS)} effort levels x {len(transcripts)} transcripts x {args.rounds} rounds"
    )
    print(f"Total API calls: {len(EFFORT_LEVELS) * len(transcripts) * args.rounds * 2}")
    results = run_benchmark(transcripts, args.rounds, model, model_pricing)

    print_report(transcripts, results, args.rounds, model)


if __name__ == "__main__":
    main()
