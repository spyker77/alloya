"""RAG vs Context Injection benchmark.

Head-to-head comparison of the current RAG pipeline (Qdrant hybrid search +
embeddings) against a simpler context injection approach (full knowledge base
stuffed into the system prompt).

Reuses the same 29 test cases and LLM judge evaluators from eval_rag_quality.py
for an apples-to-apples quality comparison.  Additionally tracks per-query
latency, token usage, and cost — then projects costs at scale with and without
OpenAI prompt caching.

Run via Docker:
    docker compose exec backend python -m tests.manual.bench_rag_vs_context
    docker compose exec backend python -m tests.manual.bench_rag_vs_context --pipeline ci
    docker compose exec backend python -m tests.manual.bench_rag_vs_context --model gpt-4o

Requires OPENAI_API_KEY environment variable.
"""

import asyncio
import math
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from typing import Literal

from pydantic_evals import Dataset
from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext
from pydantic_evals.evaluators.llm_as_a_judge import set_default_judge_model
from tests.manual.eval_rag_quality import (
    DOC_PATH,
    ContextNotEmpty,
    RAGInput,
    RAGMetadata,
    RAGOutput,
    RetrievalRecall,
    SearchMetrics,
    build_eval_cases,
    build_judge_evaluators,
    cleanup,
    instrumented_search,
    setup_knowledge_env,
)

from src.ai.models import DEFAULT_CHAT_MODEL, DEFAULT_EMBEDDING_MODEL, MODEL_REGISTRY
from src.infrastructure.db import db_context
from src.infrastructure.openrouter import get_openrouter_client as get_openai_client
from src.services.knowledge import KnowledgeService

# ---------------------------------------------------------------------------
# Pipeline type
# ---------------------------------------------------------------------------

Pipeline = Literal["rag", "ci"]


# ---------------------------------------------------------------------------
# Cost tracking
# ---------------------------------------------------------------------------


@dataclass
class PipelineCosts:
    """Tracks per-query token usage and latency for a single pipeline run."""

    input_tokens: list[int] = field(default_factory=list)
    output_tokens: list[int] = field(default_factory=list)
    embedding_tokens: list[int] = field(default_factory=list)
    latencies_ms: list[float] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.latencies_ms)

    def avg(self, lst: list) -> float:
        return sum(lst) / len(lst) if lst else 0.0

    def stddev(self, lst: list) -> float:
        if len(lst) < 2:
            return 0.0
        mean = self.avg(lst)
        return math.sqrt(sum((x - mean) ** 2 for x in lst) / (len(lst) - 1))

    def total_cost(self, model: str) -> float:
        """Total cost across all queries (no caching)."""
        spec = MODEL_REGISTRY.get(model)
        if not spec:
            return 0.0
        input_cost = sum(self.input_tokens) * spec.input_per_m / 1_000_000
        output_cost = sum(self.output_tokens) * spec.output_per_m / 1_000_000

        embed_cost = 0.0
        embed_spec = MODEL_REGISTRY.get(DEFAULT_EMBEDDING_MODEL)
        if embed_spec and self.embedding_tokens:
            embed_cost = sum(self.embedding_tokens) * embed_spec.input_per_m / 1_000_000

        return input_cost + output_cost + embed_cost

    def cost_per_query(self, model: str) -> float:
        return self.total_cost(model) / self.n if self.n else 0.0


# ---------------------------------------------------------------------------
# System prompt constants (reused by single-turn and multi-turn)
# ---------------------------------------------------------------------------

RAG_SYSTEM_PROMPT = (
    "You are a helpful restaurant assistant for «Золотой олень». "
    "Answer the user's question using ONLY the knowledge base context provided. "
    "If the context doesn't contain the answer, say so. "
    "Answer concisely. Do not add generic offers for help."
)


def build_ci_system_prompt(full_doc_text: str) -> str:
    """Build the CI system prompt with the full KB embedded."""
    return (
        "You are a helpful restaurant assistant for «Золотой олень». "
        "Answer the user's question using ONLY the knowledge base below. "
        "If the knowledge base doesn't contain the answer, say so. "
        "Answer concisely. Do not add generic offers for help.\n\n"
        "--- KNOWLEDGE BASE ---\n"
        f"{full_doc_text}\n"
        "--- END KNOWLEDGE BASE ---"
    )


# ---------------------------------------------------------------------------
# Multi-turn data structures
# ---------------------------------------------------------------------------


@dataclass
class ConversationTurn:
    """A single turn in a multi-turn conversation scenario."""

    query: str
    must_contain: str | None = None
    is_followup: bool = False  # needs prior context to answer correctly


@dataclass
class ConversationScenario:
    """A multi-turn conversation scenario for benchmarking."""

    name: str
    description: str
    language: str
    turns: list[ConversationTurn]


@dataclass
class TurnMetrics:
    """Metrics collected for a single turn in a multi-turn conversation."""

    turn_number: int
    query: str
    answer: str
    input_tokens: int
    cached_tokens: int  # actual API-reported cached tokens
    output_tokens: int
    latency_ms: float
    embedding_tokens: int = 0
    search_latency_ms: float = 0.0
    faithfulness: float = 0.0
    relevancy: float = 0.0
    must_contain_passed: bool | None = None


@dataclass
class ScenarioResult:
    """Results from running a single scenario through a single pipeline."""

    scenario: ConversationScenario
    pipeline: str  # "rag" | "ci"
    turns: list[TurnMetrics]
    total_cost: float
    total_cost_rt: float  # projected Realtime API cost


# ---------------------------------------------------------------------------
# Multi-turn scenario definitions
# ---------------------------------------------------------------------------


def build_multi_turn_scenarios() -> list[ConversationScenario]:
    """Build realistic multi-turn conversation scenarios.

    Modeled on actual demo patterns from check_knowledge.py and
    demos/scenarios/*.py, grounded in restaurant_knowledge.md content.
    """
    return [
        # Scenario 1: Actual check_knowledge.py caller flow.
        ConversationScenario(
            name="restaurant_info_ru",
            description="Restaurant Info (RU, 3 turns)",
            language="ru",
            turns=[
                ConversationTurn(query="Сколько стоит свиная рулька?", must_contain="1490"),
                ConversationTurn(query="Вы работаете в субботу и до скольки?", must_contain="23:00"),
                ConversationTurn(query="Какая у вас политика отмены брони?", must_contain="24"),
            ],
        ),
        # Scenario 2: Contextual follow-ups (CI advantage — model already has full context).
        ConversationScenario(
            name="contextual_followups_en",
            description="Contextual Follow-ups (EN, 4 turns)",
            language="en",
            turns=[
                ConversationTurn(query="What are your opening hours on Saturday?", must_contain="23:00"),
                ConversationTurn(query="And what about Sunday?", must_contain="21:00", is_followup=True),
                ConversationTurn(query="Do you have a private room for about 20 people?", must_contain="40"),
                ConversationTurn(query="How much would that cost per person?", must_contain="2500", is_followup=True),
            ],
        ),
        # Scenario 3: Mixed topics across the full document.
        ConversationScenario(
            name="mixed_topics_ru",
            description="Mixed Topics (RU, 5 turns)",
            language="ru",
            turns=[
                ConversationTurn(query="У вас есть что-нибудь для детей в меню?", must_contain="490"),
                ConversationTurn(
                    query="А вегетарианские варианты у вас есть?", must_contain="вегетар", is_followup=True
                ),
                ConversationTurn(query="Сколько стоит телячий шницель?", must_contain="1690"),
                ConversationTurn(query="Можно ли забронировать столик на вечер пятницы?", must_contain="бронирован"),
                ConversationTurn(query="Есть ли рядом парковка?", must_contain="Тверской"),
            ],
        ),
        # Scenario 4: Info NOT in KB, then recovery to info that IS in KB.
        ConversationScenario(
            name="negative_recovery_en",
            description="Negative + Recovery (EN, 3 turns)",
            language="en",
            turns=[
                ConversationTurn(query="Do you have Wi-Fi for customers?", must_contain=None),
                ConversationTurn(query="OK, what about parking? Is there a garage nearby?", must_contain="Тверской"),
                ConversationTurn(query="And what's the nearest public transport?", must_contain="Пушкинская"),
            ],
        ),
        # Scenario 5: Messy spoken language with filler words.
        ConversationScenario(
            name="stt_artifacts_en",
            description="STT Artifacts (EN, 4 turns)",
            language="en",
            turns=[
                ConversationTurn(
                    query="hey so my friend told me you guys have this amazing pork thing how much is that",
                    must_contain="1490",
                ),
                ConversationTurn(
                    query="uh yeah and do you have like a um rewards card or something",
                    must_contain="Постоянный",
                ),
                ConversationTurn(query="what kind of um what beers do you have on tap", must_contain="Жигулёвское"),
                ConversationTurn(query="oh nice and uh what time do you close on saturdays", must_contain="23:00"),
            ],
        ),
    ]


# ---------------------------------------------------------------------------
# Multi-turn: per-turn LLM judge
# ---------------------------------------------------------------------------


async def judge_turn(
    query: str,
    answer: str,
    context: str,
    conversation_history: str,
    is_followup: bool,
    model: str,
) -> tuple[float, float]:
    """Score a single turn's answer for faithfulness and relevancy.

    Returns: (faithfulness_score, relevancy_score)  each 0.0 - 1.0
    """
    openai = get_openai_client()

    async def _score(rubric: str) -> float:
        response = await openai.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are an evaluation judge. Score the assistant's answer on a scale of 0.0 to 1.0. "
                        "Respond with ONLY a single decimal number (e.g. 0.85). No other text."
                    ),
                },
                {"role": "user", "content": rubric},
            ],
            temperature=0,
            max_completion_tokens=10,
        )
        text = (response.choices[0].message.content or "0").strip()
        try:
            return max(0.0, min(1.0, float(text)))
        except ValueError:
            return 0.0

    # Faithfulness: answer grounded in context.
    faith_rubric = (
        f"Context:\n{context}\n\n"
        f"Question: {query}\n"
        f"Answer: {answer}\n\n"
        "Score how well the answer uses ONLY information present in the context. "
        "1.0 = perfectly grounded, 0.0 = entirely hallucinated. "
        "If context is empty and the answer says it couldn't find info, score 1.0."
    )

    # Relevancy: answer addresses the question.
    rel_rubric = (
        f"{'Conversation so far:\\n' + conversation_history + '\\n\\n' if is_followup else ''}"
        f"Question: {query}\n"
        f"Answer: {answer}\n\n"
        "Score how well the answer addresses the question. "
        "1.0 = complete and concise, 0.0 = completely irrelevant. "
        f"{'Note: this is a follow-up question — the answer should correctly use prior conversation context.' if is_followup else ''}"
    )

    faithfulness, relevancy = await asyncio.gather(_score(faith_rubric), _score(rel_rubric))
    return faithfulness, relevancy


# ---------------------------------------------------------------------------
# Multi-turn: cost helpers
# ---------------------------------------------------------------------------


def _extract_cached_tokens(usage: object) -> int:
    """Extract cached_tokens from OpenAI API response usage object."""
    if not usage:
        return 0
    details = getattr(usage, "prompt_tokens_details", None)
    if not details:
        return 0
    return getattr(details, "cached_tokens", 0) or 0


def calculate_turn_cost(metrics: TurnMetrics, model: str) -> float:
    """Calculate cost for a single turn, accounting for cached tokens."""
    spec = MODEL_REGISTRY.get(model)
    if not spec:
        return 0.0

    non_cached = metrics.input_tokens - metrics.cached_tokens
    # Chat API: cached tokens are 50% cheaper.
    input_cost = (non_cached * spec.input_per_m + metrics.cached_tokens * spec.input_per_m * 0.5) / 1_000_000
    output_cost = metrics.output_tokens * spec.output_per_m / 1_000_000

    embed_cost = 0.0
    if metrics.embedding_tokens > 0:
        embed_spec = MODEL_REGISTRY.get(DEFAULT_EMBEDDING_MODEL)
        if embed_spec:
            embed_cost = metrics.embedding_tokens * embed_spec.input_per_m / 1_000_000

    return input_cost + output_cost + embed_cost


def calculate_turn_cost_rt(metrics: TurnMetrics) -> float:
    """Project Realtime API cost for a single turn.

    Uses the 90% cached input discount ($0.40/M vs $4.00/M).
    """
    rt_spec = MODEL_REGISTRY.get("gpt-realtime-1.5")
    if not rt_spec or not rt_spec.pricing:
        return 0.0

    p = rt_spec.pricing
    non_cached = metrics.input_tokens - metrics.cached_tokens
    input_cost = (non_cached * p.INPUT_TEXT_PER_M + metrics.cached_tokens * p.CACHED_INPUT_TEXT_PER_M) / 1_000_000
    output_cost = metrics.output_tokens * p.OUTPUT_TEXT_PER_M / 1_000_000

    embed_cost = 0.0
    if metrics.embedding_tokens > 0:
        embed_spec = MODEL_REGISTRY.get(DEFAULT_EMBEDDING_MODEL)
        if embed_spec:
            embed_cost = metrics.embedding_tokens * embed_spec.input_per_m / 1_000_000

    return input_cost + output_cost + embed_cost


# ---------------------------------------------------------------------------
# Multi-turn: scenario runner
# ---------------------------------------------------------------------------


async def run_multi_turn_scenario(
    scenario: ConversationScenario,
    pipeline: str,
    full_doc_text: str,
    model: str,
    workspace_id: uuid.UUID | None = None,
    assistant_id: uuid.UUID | None = None,
) -> ScenarioResult:
    """Run a single conversation scenario through one pipeline."""

    openai_client = get_openai_client()

    # Build initial messages.
    if pipeline == "ci":
        messages: list[dict] = [{"role": "system", "content": build_ci_system_prompt(full_doc_text)}]
    else:
        messages = [{"role": "system", "content": RAG_SYSTEM_PROMPT}]

    turn_metrics: list[TurnMetrics] = []
    conversation_log: list[str] = []  # human-readable log for judge context

    for i, turn in enumerate(scenario.turns):
        t0 = time.perf_counter()

        embedding_tokens = 0
        search_latency_ms = 0.0

        if pipeline == "rag":
            assert workspace_id is not None and assistant_id is not None
            # Search knowledge.
            search_t0 = time.perf_counter()
            async with db_context() as db:
                knowledge_service = KnowledgeService(db)
                outcome = await knowledge_service.search(
                    workspace_id=workspace_id,
                    query=turn.query,
                    limit=3,
                    assistant_id=assistant_id,
                )
            search_latency_ms = (time.perf_counter() - search_t0) * 1000
            embedding_tokens = outcome.embedding_tokens
            retrieval_context = [r.text for r in outcome.results]

            # Embed context in user message (same pattern as single-turn RAG).
            context_text = "\n".join(retrieval_context)
            messages.append(
                {"role": "user", "content": f"Knowledge base context:\n{context_text}\n\nQuestion: {turn.query}"}
            )
        else:
            # CI: plain query — KB is already in system prompt.
            messages.append({"role": "user", "content": turn.query})
            retrieval_context = [full_doc_text]
            context_text = full_doc_text

        # Generate response with full history.
        response = await openai_client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0,
            max_completion_tokens=300,
        )

        elapsed = (time.perf_counter() - t0) * 1000
        usage = response.usage
        answer = response.choices[0].message.content or ""

        # Append assistant response to history.
        messages.append({"role": "assistant", "content": answer})

        input_tokens = usage.prompt_tokens if usage else 0
        output_tokens = usage.completion_tokens if usage else 0
        cached_tokens = _extract_cached_tokens(usage)

        # Quality judges.
        conversation_history = "\n".join(conversation_log)
        faithfulness, relevancy = await judge_turn(
            query=turn.query,
            answer=answer,
            context=context_text,
            conversation_history=conversation_history,
            is_followup=turn.is_followup,
            model=model,
        )

        # must_contain assertion.
        must_contain_passed = None
        if turn.must_contain is not None:
            must_contain_passed = turn.must_contain.lower() in answer.lower()

        # Update conversation log for subsequent judge calls.
        conversation_log.append(f"User: {turn.query}")
        conversation_log.append(f"Assistant: {answer}")

        turn_metrics.append(
            TurnMetrics(
                turn_number=i + 1,
                query=turn.query,
                answer=answer,
                input_tokens=input_tokens,
                cached_tokens=cached_tokens,
                output_tokens=output_tokens,
                latency_ms=elapsed,
                embedding_tokens=embedding_tokens,
                search_latency_ms=search_latency_ms,
                faithfulness=faithfulness,
                relevancy=relevancy,
                must_contain_passed=must_contain_passed,
            )
        )

    # Calculate costs.
    total_cost = sum(calculate_turn_cost(t, model) for t in turn_metrics)
    total_cost_rt = sum(calculate_turn_cost_rt(t) for t in turn_metrics)

    return ScenarioResult(
        scenario=scenario,
        pipeline=pipeline,
        turns=turn_metrics,
        total_cost=total_cost,
        total_cost_rt=total_cost_rt,
    )


# ---------------------------------------------------------------------------
# Multi-turn: output formatting
# ---------------------------------------------------------------------------


def print_multi_turn_results(results: list[ScenarioResult], model: str) -> None:
    """Print detailed per-scenario and summary results."""

    print(f"\n{'═' * 80}")
    print("  MULTI-TURN CONVERSATION BENCHMARK")
    print(f"{'═' * 80}")

    # Group results by scenario.
    scenarios_seen: list[str] = []
    results_by_scenario: dict[str, dict[str, ScenarioResult]] = {}
    for r in results:
        name = r.scenario.name
        if name not in results_by_scenario:
            results_by_scenario[name] = {}
            scenarios_seen.append(name)
        results_by_scenario[name][r.pipeline] = r

    # Per-scenario detail.
    for scenario_name in scenarios_seen:
        pipelines = results_by_scenario[scenario_name]
        first = next(iter(pipelines.values()))
        desc = first.scenario.description

        print(f"\n{'─' * 80}")
        print(f"  {desc}")
        print(f"{'─' * 80}")

        for pipe_name in ("rag", "ci"):
            if pipe_name not in pipelines:
                continue
            result = pipelines[pipe_name]
            label = "RAG" if pipe_name == "rag" else "CI"
            print(f"\n  Pipeline: {label}")

            for t in result.turns:
                query_short = t.query[:60] + ("..." if len(t.query) > 60 else "")
                # must_contain indicator.
                mc = ""
                if t.must_contain_passed is True:
                    mc = " ✔"
                elif t.must_contain_passed is False:
                    mc = " ✘"

                followup = " [follow-up]" if first.scenario.turns[t.turn_number - 1].is_followup else ""
                print(f'    Turn {t.turn_number}: "{query_short}"{followup}')
                print(f"      → faith: {t.faithfulness:.2f}  rel: {t.relevancy:.2f}{mc}  latency: {t.latency_ms:.0f}ms")
                cache_pct = f" ({t.cached_tokens / t.input_tokens * 100:.0f}% cached)" if t.input_tokens else ""
                embed_str = f"  embed: {t.embedding_tokens}" if t.embedding_tokens else ""
                print(f"        input: {t.input_tokens}{cache_pct}  output: {t.output_tokens}{embed_str}")

            print(f"    Total: ${result.total_cost:.6f} (Chat)  |  ${result.total_cost_rt:.6f} (RT projected)")

    # ── Summary table ─────────────────────────────────────────────────────
    rag_results = [r for r in results if r.pipeline == "rag"]
    ci_results = [r for r in results if r.pipeline == "ci"]

    if rag_results and ci_results:
        print(f"\n{'═' * 80}")
        print("  MULTI-TURN SUMMARY")
        print(f"{'═' * 80}")

        # Aggregate per-turn metrics.
        rag_turns = [t for r in rag_results for t in r.turns]
        ci_turns = [t for r in ci_results for t in r.turns]

        def _avg(lst: list[float]) -> float:
            return sum(lst) / len(lst) if lst else 0.0

        header = f"  {'Metric':<28} {'RAG':>12}  {'CI':>12}  {'Delta':>12}"
        sep = "  " + "─" * 28 + "──" + "─" * 12 + "──" + "─" * 12 + "──" + "─" * 12
        print(header)
        print(sep)

        # Quality.
        rag_faith = _avg([t.faithfulness for t in rag_turns])
        ci_faith = _avg([t.faithfulness for t in ci_turns])
        print(f"  {'avg faithfulness':<28} {rag_faith:>12.3f}  {ci_faith:>12.3f}  {ci_faith - rag_faith:>+12.3f}")

        rag_rel = _avg([t.relevancy for t in rag_turns])
        ci_rel = _avg([t.relevancy for t in ci_turns])
        print(f"  {'avg relevancy':<28} {rag_rel:>12.3f}  {ci_rel:>12.3f}  {ci_rel - rag_rel:>+12.3f}")

        # Follow-up turns only.
        rag_followup = [
            t
            for t, r in zip(rag_turns, [t for r in rag_results for t in r.scenario.turns], strict=False)
            if r.is_followup
        ]
        ci_followup = [
            t
            for t, r in zip(ci_turns, [t for r in ci_results for t in r.scenario.turns], strict=False)
            if r.is_followup
        ]
        if rag_followup and ci_followup:
            rag_fu_rel = _avg([t.relevancy for t in rag_followup])
            ci_fu_rel = _avg([t.relevancy for t in ci_followup])
            print(
                f"  {'follow-up relevancy':<28} {rag_fu_rel:>12.3f}  {ci_fu_rel:>12.3f}  {ci_fu_rel - rag_fu_rel:>+12.3f}"
            )

        # must_contain pass rate.
        rag_mc = [t for t in rag_turns if t.must_contain_passed is not None]
        ci_mc = [t for t in ci_turns if t.must_contain_passed is not None]
        if rag_mc and ci_mc:
            rag_pass = sum(1 for t in rag_mc if t.must_contain_passed) / len(rag_mc)
            ci_pass = sum(1 for t in ci_mc if t.must_contain_passed) / len(ci_mc)
            print(
                f"  {'must_contain pass rate':<28} {rag_pass * 100:>11.0f}%  {ci_pass * 100:>11.0f}%  {(ci_pass - rag_pass) * 100:>+11.0f}%"
            )

        # Cost.
        rag_call_cost = _avg([r.total_cost for r in rag_results])
        ci_call_cost = _avg([r.total_cost for r in ci_results])
        print(
            f"  {'avg cost/call (Chat)':<28} ${rag_call_cost:>11.6f}  ${ci_call_cost:>11.6f}  ${ci_call_cost - rag_call_cost:>+11.6f}"
        )

        rag_rt_cost = _avg([r.total_cost_rt for r in rag_results])
        ci_rt_cost = _avg([r.total_cost_rt for r in ci_results])
        print(
            f"  {'avg cost/call (RT proj.)':<28} ${rag_rt_cost:>11.6f}  ${ci_rt_cost:>11.6f}  ${ci_rt_cost - rag_rt_cost:>+11.6f}"
        )

        # Cache hit rate.
        rag_total_input = sum(t.input_tokens for t in rag_turns)
        rag_total_cached = sum(t.cached_tokens for t in rag_turns)
        ci_total_input = sum(t.input_tokens for t in ci_turns)
        ci_total_cached = sum(t.cached_tokens for t in ci_turns)
        rag_cache_pct = (rag_total_cached / rag_total_input * 100) if rag_total_input else 0
        ci_cache_pct = (ci_total_cached / ci_total_input * 100) if ci_total_input else 0
        print(
            f"  {'cache hit rate':<28} {rag_cache_pct:>11.0f}%  {ci_cache_pct:>11.0f}%  {ci_cache_pct - rag_cache_pct:>+11.0f}%"
        )

        # Latency.
        rag_lat = _avg([t.latency_ms for t in rag_turns])
        ci_lat = _avg([t.latency_ms for t in ci_turns])
        print(f"  {'avg latency/turn (ms)':<28} {rag_lat:>12.0f}  {ci_lat:>12.0f}  {ci_lat - rag_lat:>+12.0f}")

        print(f"{'═' * 80}")


# ---------------------------------------------------------------------------
# Multi-turn: orchestrator
# ---------------------------------------------------------------------------


async def run_multi_turn_benchmark(
    env: dict,
    full_doc_text: str,
    model: str,
    pipeline: str = "both",
) -> None:
    """Run all multi-turn scenarios through the specified pipelines."""

    scenarios = build_multi_turn_scenarios()
    total_turns = sum(len(s.turns) for s in scenarios)
    run_rag = pipeline in ("both", "rag")
    run_ci = pipeline in ("both", "ci")
    pipelines_to_run = []
    if run_rag:
        pipelines_to_run.append("rag")
    if run_ci:
        pipelines_to_run.append("ci")

    print(f"\n{'═' * 80}")
    print("  Starting Multi-Turn Benchmark")
    print(f"{'═' * 80}")
    print(f"  Scenarios:  {len(scenarios)} ({total_turns} total turns)")
    print(f"  Pipelines:  {', '.join(p.upper() for p in pipelines_to_run)}")
    print(f"  Model:      {model}")
    print(f"{'═' * 80}")

    workspace_id = env.get("workspace_id")
    assistant_id = env.get("assistant_id")

    all_results: list[ScenarioResult] = []

    for scenario in scenarios:
        for pipe in pipelines_to_run:
            label = "RAG" if pipe == "rag" else "CI"
            print(f"\n  Running: {scenario.description} [{label}] ...", end="", flush=True)

            result = await run_multi_turn_scenario(
                scenario=scenario,
                pipeline=pipe,
                full_doc_text=full_doc_text,
                model=model,
                workspace_id=workspace_id,
                assistant_id=assistant_id,
            )
            all_results.append(result)
            print(f" done ({len(result.turns)} turns, ${result.total_cost:.6f})")

    print_multi_turn_results(all_results, model)


# ---------------------------------------------------------------------------
# Context Injection: answer generation with full KB in system prompt
# ---------------------------------------------------------------------------


async def context_injection_answer(
    query: str,
    full_document_text: str,
    model: str = DEFAULT_CHAT_MODEL,
) -> tuple[str, int, int]:
    """Generate answer with the full knowledge base in the system prompt.

    Returns: (answer_text, input_tokens, output_tokens)
    """
    openai = get_openai_client()
    response = await openai.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": build_ci_system_prompt(full_document_text)},
            {"role": "user", "content": query},
        ],
        temperature=0,
        max_completion_tokens=300,
    )
    usage = response.usage
    return (
        response.choices[0].message.content or "",
        usage.prompt_tokens if usage else 0,
        usage.completion_tokens if usage else 0,
    )


# ---------------------------------------------------------------------------
# CI-specific evaluator: retrieval recall against full document
# ---------------------------------------------------------------------------


@dataclass
class FullDocRetrievalRecall(Evaluator[RAGInput, RAGOutput, RAGMetadata]):
    """Check that the full document text contains the required fact.

    For context injection the "retrieval context" is the entire document,
    so this almost always passes.  We keep it for parity with the RAG eval.
    """

    case_sensitive: bool = False

    def evaluate(self, ctx: EvaluatorContext[RAGInput, RAGOutput, RAGMetadata]) -> EvaluationReason:
        if ctx.metadata is None or ctx.metadata.must_contain is None:
            return EvaluationReason(value=True, reason="No must_contain metadata — skipped")

        needle = ctx.metadata.must_contain
        haystack = " ".join(ctx.output.retrieval_context)

        if not self.case_sensitive:
            needle = needle.lower()
            haystack = haystack.lower()

        if needle in haystack:
            return EvaluationReason(value=True, reason=f"Found '{ctx.metadata.must_contain}' in full document")

        return EvaluationReason(
            value=False,
            reason=f"'{ctx.metadata.must_contain}' missing from document text",
        )


# ---------------------------------------------------------------------------
# Cost projection at scale
# ---------------------------------------------------------------------------


def project_costs_at_scale(
    base_doc_tokens: int,
    rag_cost_per_query: float,
    rag_embed_tokens_per_query: float,
    rag_input_tokens_per_query: float,
    rag_output_tokens_per_query: float,
    ci_system_overhead_tokens: int,
    ci_output_tokens_per_query: float,
    chat_model: str,
) -> None:
    """Print a cost projection table for various knowledge base sizes.

    RAG cost is roughly constant regardless of KB size (embed query + search
    top-3 chunks).  Context injection scales linearly with document size.
    """
    scale_factors = [1, 5, 10, 50, 100, 500]

    chat_spec = MODEL_REGISTRY.get(chat_model)
    rt_spec = MODEL_REGISTRY.get("gpt-realtime-1.5")
    embed_spec = MODEL_REGISTRY.get(DEFAULT_EMBEDDING_MODEL)

    if not chat_spec:
        print("  ⚠ Unknown chat model — skipping cost projections")
        return

    # Per-token costs.
    chat_in = chat_spec.input_per_m / 1_000_000
    chat_out = chat_spec.output_per_m / 1_000_000
    chat_cached_in = chat_in * 0.5  # OpenAI Chat API: 50% discount on cached input

    rt_in = rt_spec.pricing.INPUT_TEXT_PER_M / 1_000_000 if rt_spec and rt_spec.pricing else 0.0
    rt_cached_in = rt_spec.pricing.CACHED_INPUT_TEXT_PER_M / 1_000_000 if rt_spec and rt_spec.pricing else 0.0
    rt_out = rt_spec.pricing.OUTPUT_TEXT_PER_M / 1_000_000 if rt_spec and rt_spec.pricing else 0.0

    embed_in = embed_spec.input_per_m / 1_000_000 if embed_spec else 0.0

    # Header.
    print(f"\n{'═' * 100}")
    print("  COST PROJECTIONS AT SCALE")
    print(f"{'═' * 100}")
    print(f"  Base document: ~{base_doc_tokens:,} tokens  |  Chat model: {chat_model}  |  RT model: gpt-realtime-1.5")
    print(f"  Chat input: ${chat_spec.input_per_m}/M  |  Chat cached: ${chat_spec.input_per_m * 0.5}/M", end="")
    if rt_spec and rt_spec.pricing:
        print(
            f"  |  RT input: ${rt_spec.pricing.INPUT_TEXT_PER_M}/M  |  RT cached: ${rt_spec.pricing.CACHED_INPUT_TEXT_PER_M}/M"
        )
    else:
        print()
    print()

    # Table header.
    hdr = f"  {'KB Size':>16}  │ {'RAG':>12} │ {'CI':>12} │ {'CI+Cache':>12} │ {'RAG (RT)':>12} │ {'CI (RT)':>12} │ {'CI+Cache RT':>12}"
    sep = (
        "  "
        + "─" * 16
        + "──┼─"
        + "─" * 12
        + "─┼─"
        + "─" * 12
        + "─┼─"
        + "─" * 12
        + "─┼─"
        + "─" * 12
        + "─┼─"
        + "─" * 12
        + "─┼─"
        + "─" * 12
    )
    print(hdr)
    print(sep)

    for factor in scale_factors:
        doc_tokens = base_doc_tokens * factor
        label = f"{doc_tokens:>8,} ({factor}x)"

        # --- RAG (Chat API) ---
        # Roughly constant: embedding + 3 chunks input + output.
        rag_chat = rag_cost_per_query

        # --- CI (Chat API, no cache) ---
        ci_input = ci_system_overhead_tokens + doc_tokens
        ci_chat = ci_input * chat_in + ci_output_tokens_per_query * chat_out

        # --- CI (Chat API, cached) ---
        # System prompt (including KB) is cached; only user query (~20 tokens) is uncached.
        ci_uncached_tokens = 20  # approximate user query tokens
        ci_cached_tokens = ci_input - ci_uncached_tokens
        ci_chat_cached = (
            ci_cached_tokens * chat_cached_in + ci_uncached_tokens * chat_in + ci_output_tokens_per_query * chat_out
        )

        # --- RAG (Realtime API) ---
        rag_rt = (
            rag_embed_tokens_per_query * embed_in
            + rag_input_tokens_per_query * rt_in
            + rag_output_tokens_per_query * rt_out
        )

        # --- CI (Realtime API, no cache) ---
        ci_rt = ci_input * rt_in + ci_output_tokens_per_query * rt_out

        # --- CI (Realtime API, cached) ---
        ci_rt_cached = (
            ci_cached_tokens * rt_cached_in + ci_uncached_tokens * rt_in + ci_output_tokens_per_query * rt_out
        )

        print(
            f"  {label:>16}  │ ${rag_chat:>10.6f} │ ${ci_chat:>10.6f} │ ${ci_chat_cached:>10.6f} │ ${rag_rt:>10.6f} │ ${ci_rt:>10.6f} │ ${ci_rt_cached:>10.6f}"
        )

    # Crossover analysis.
    print(f"\n{'─' * 100}")
    print("  CROSSOVER ANALYSIS")
    print(f"{'─' * 100}")

    # Find the document size where CI (cached, Chat API) becomes more expensive than RAG.
    if chat_cached_in > 0 and rag_cost_per_query > 0:
        # RAG cost ≈ constant.  CI cached cost = (overhead + doc_tokens) * cached_rate + query * full_rate + output * out_rate.
        # Solve: rag_cost = ci_cost(doc_tokens) for doc_tokens.
        output_cost = ci_output_tokens_per_query * chat_out
        query_cost = 20 * chat_in
        remaining = rag_cost_per_query - output_cost - query_cost - ci_system_overhead_tokens * chat_cached_in
        if remaining > 0 and chat_cached_in > 0:
            crossover_tokens = int(remaining / chat_cached_in)
            crossover_chars = crossover_tokens * 4  # rough: 1 token ≈ 4 chars
            crossover_pages = crossover_chars / 2000  # rough: ~2000 chars per page
            print(
                f"  Chat API (cached):  RAG becomes cheaper at ~{crossover_tokens:,} tokens (~{crossover_pages:.0f} pages)"
            )
        else:
            print("  Chat API (cached):  CI is always cheaper at projected scale")

    if rt_cached_in > 0 and rag_cost_per_query > 0:
        rt_output_cost = ci_output_tokens_per_query * rt_out
        rt_query_cost = 20 * rt_in
        rt_remaining = (
            (
                rag_embed_tokens_per_query * embed_in
                + rag_input_tokens_per_query * rt_in
                + rag_output_tokens_per_query * rt_out
            )
            - rt_output_cost
            - rt_query_cost
            - ci_system_overhead_tokens * rt_cached_in
        )
        if rt_remaining > 0 and rt_cached_in > 0:
            rt_crossover = int(rt_remaining / rt_cached_in)
            rt_pages = (rt_crossover * 4) / 2000
            print(f"  Realtime API (cached): RAG becomes cheaper at ~{rt_crossover:,} tokens (~{rt_pages:.0f} pages)")
        else:
            print("  Realtime API (cached): CI is always cheaper at projected scale")


# ---------------------------------------------------------------------------
# Head-to-head comparison printer
# ---------------------------------------------------------------------------


def print_comparison(
    rag_costs: PipelineCosts,
    ci_costs: PipelineCosts,
    rag_scores: dict[str, float],
    ci_scores: dict[str, float],
    rag_assertions: float,
    ci_assertions: float,
    model: str,
) -> None:
    """Print a side-by-side metrics comparison."""
    print(f"\n{'═' * 72}")
    print("  HEAD-TO-HEAD COMPARISON")
    print(f"{'═' * 72}")

    header = f"  {'Metric':<28} {'RAG':>12}  {'CI':>12}  {'Delta':>12}"
    sep = "  " + "─" * 28 + "──" + "─" * 12 + "──" + "─" * 12 + "──" + "─" * 12
    print(header)
    print(sep)

    # Quality scores.
    for metric in ("faithfulness", "relevancy", "contextual_precision"):
        r = rag_scores.get(metric, 0.0)
        c = ci_scores.get(metric, 0.0)
        delta = c - r
        sign = "+" if delta >= 0 else ""
        print(f"  {metric:<28} {r:>12.3f}  {c:>12.3f}  {sign}{delta:>11.3f}")

    # Assertions.
    print(
        f"  {'assertions':<28} {rag_assertions * 100:>11.0f}%  {ci_assertions * 100:>11.0f}%  {(ci_assertions - rag_assertions) * 100:>+11.0f}%"
    )

    # Latency.
    rag_lat = rag_costs.avg(rag_costs.latencies_ms)
    ci_lat = ci_costs.avg(ci_costs.latencies_ms)
    print(f"  {'avg latency (ms)':<28} {rag_lat:>12.0f}  {ci_lat:>12.0f}  {ci_lat - rag_lat:>+12.0f}")

    # Tokens.
    rag_in = rag_costs.avg(rag_costs.input_tokens)
    ci_in = ci_costs.avg(ci_costs.input_tokens)
    print(f"  {'avg input tokens':<28} {rag_in:>12.0f}  {ci_in:>12.0f}  {ci_in - rag_in:>+12.0f}")

    rag_out = rag_costs.avg(rag_costs.output_tokens)
    ci_out = ci_costs.avg(ci_costs.output_tokens)
    print(f"  {'avg output tokens':<28} {rag_out:>12.0f}  {ci_out:>12.0f}  {ci_out - rag_out:>+12.0f}")

    if rag_costs.embedding_tokens:
        rag_emb = rag_costs.avg(rag_costs.embedding_tokens)
        print(f"  {'avg embedding tokens':<28} {rag_emb:>12.0f}  {'—':>12}  {'—':>12}")

    # Cost per query.
    rag_cpq = rag_costs.cost_per_query(model)
    ci_cpq = ci_costs.cost_per_query(model)
    print(f"  {'cost per query':<28} ${rag_cpq:>11.6f}  ${ci_cpq:>11.6f}  ${ci_cpq - rag_cpq:>+11.6f}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


async def main(
    chat_model: str | None = None,
    pipeline: str = "both",
    multi_turn: bool = False,
) -> None:
    if not os.environ.get("OPENAI_API_KEY"):
        print("OPENAI_API_KEY is not set")
        sys.exit(1)

    if not DOC_PATH.exists():
        print(f"Knowledge document not found: {DOC_PATH}")
        sys.exit(1)

    eval_model = chat_model or DEFAULT_CHAT_MODEL
    full_doc_text = DOC_PATH.read_text()
    cases = build_eval_cases()

    print(f"\n{'═' * 72}")
    print("  RAG vs Context Injection Benchmark")
    print(f"{'═' * 72}")
    print(f"  Chat / judge model:   {eval_model}")
    print(f"  Embedding model:      {DEFAULT_EMBEDDING_MODEL}")
    print(f"  KB document:          {DOC_PATH.name} ({len(full_doc_text):,} chars)")
    print(f"  Cases:                {len(cases)} across {len({c.inputs.category for c in cases})} categories")
    print(f"  Pipeline:             {pipeline}")
    print(f"{'═' * 72}")

    judge_model = f"openai:{eval_model}"
    set_default_judge_model(judge_model)

    # ── Setup ──────────────────────────────────────────────────────────────
    run_rag = pipeline in ("both", "rag")
    run_ci = pipeline in ("both", "ci")

    env = None
    # Knowledge env is needed for RAG (single-turn or multi-turn).
    if run_rag or multi_turn:
        print("\nSetting up knowledge environment...")
        env = await setup_knowledge_env()

    rag_costs = PipelineCosts()
    ci_costs = PipelineCosts()
    rag_scores: dict[str, float] = {}
    ci_scores: dict[str, float] = {}
    rag_assertions = 1.0
    ci_assertions = 1.0

    try:
        # ── RAG Pipeline ──────────────────────────────────────────────────
        if run_rag:
            assert env is not None
            workspace_id = env["workspace_id"]
            assistant_id = env["assistant_id"]
            search_metrics = SearchMetrics()

            print(f"\n{'─' * 72}")
            print("  Pipeline: RAG (hybrid search)")
            print(f"{'─' * 72}")

            async def rag_task(inputs: RAGInput) -> RAGOutput:
                t0 = time.perf_counter()
                async with db_context() as db:
                    knowledge_service = KnowledgeService(db)
                    retrieval_context = await instrumented_search(
                        knowledge_service,
                        workspace_id,
                        inputs.query,
                        assistant_id,
                        search_metrics,
                        inputs.category,
                    )

                openai = get_openai_client()
                response = await openai.chat.completions.create(
                    model=eval_model,
                    messages=[
                        {"role": "system", "content": RAG_SYSTEM_PROMPT},
                        {
                            "role": "user",
                            "content": f"Knowledge base context:\n{chr(10).join(retrieval_context)}\n\nQuestion: {inputs.query}",
                        },
                    ],
                    temperature=0,
                    max_completion_tokens=300,
                )

                elapsed = (time.perf_counter() - t0) * 1000
                usage = response.usage
                rag_costs.latencies_ms.append(elapsed)
                rag_costs.input_tokens.append(usage.prompt_tokens if usage else 0)
                rag_costs.output_tokens.append(usage.completion_tokens if usage else 0)

                answer = response.choices[0].message.content or ""
                return RAGOutput(answer=answer, retrieval_context=retrieval_context)

            rag_dataset: Dataset[RAGInput, RAGOutput, RAGMetadata] = Dataset(
                cases=cases,
                evaluators=(
                    RetrievalRecall(),
                    ContextNotEmpty(),
                    *build_judge_evaluators(),
                ),
            )

            rag_report = await rag_dataset.evaluate(rag_task, name="rag")
            rag_report.print()

            # Collect embedding token data from search metrics.
            rag_costs.embedding_tokens = search_metrics.embedding_tokens
            search_metrics.print_summary("RAG search latency")

            rag_agg = rag_report.averages()
            if rag_agg and rag_agg.scores:
                rag_scores = dict(rag_agg.scores)
            if rag_agg and rag_agg.assertions is not None:
                rag_assertions = rag_agg.assertions

        # ── Context Injection Pipeline ────────────────────────────────────
        if run_ci:
            print(f"\n{'─' * 72}")
            print("  Pipeline: Context Injection (full KB in system prompt)")
            print(f"{'─' * 72}")

            async def ci_task(inputs: RAGInput) -> RAGOutput:
                t0 = time.perf_counter()
                answer, in_tokens, out_tokens = await context_injection_answer(
                    inputs.query, full_doc_text, model=eval_model
                )
                elapsed = (time.perf_counter() - t0) * 1000

                ci_costs.latencies_ms.append(elapsed)
                ci_costs.input_tokens.append(in_tokens)
                ci_costs.output_tokens.append(out_tokens)

                # The "retrieval context" is the full document — lets judges
                # score faithfulness and contextual precision identically.
                return RAGOutput(answer=answer, retrieval_context=[full_doc_text])

            ci_dataset: Dataset[RAGInput, RAGOutput, RAGMetadata] = Dataset(
                cases=cases,
                evaluators=(
                    FullDocRetrievalRecall(),
                    ContextNotEmpty(),
                    *build_judge_evaluators(),
                ),
            )

            ci_report = await ci_dataset.evaluate(ci_task, name="context-injection")
            ci_report.print()

            # Print CI latency summary.
            print(f"\n{'─' * 60}")
            print(f"  Context Injection latency — {ci_costs.n} queries")
            print(f"{'─' * 60}")
            print(
                f"  End-to-end (avg ± std): {ci_costs.avg(ci_costs.latencies_ms):>7.0f}"
                f" ± {ci_costs.stddev(ci_costs.latencies_ms):>5.0f} ms"
            )

            ci_agg = ci_report.averages()
            if ci_agg and ci_agg.scores:
                ci_scores = dict(ci_agg.scores)
            if ci_agg and ci_agg.assertions is not None:
                ci_assertions = ci_agg.assertions

        # ── Comparison ────────────────────────────────────────────────────
        if run_rag and run_ci:
            print_comparison(
                rag_costs,
                ci_costs,
                rag_scores,
                ci_scores,
                rag_assertions,
                ci_assertions,
                eval_model,
            )

            # Estimate document token count from actual CI input tokens.
            # CI input = system overhead + doc tokens + user query.
            avg_ci_input = ci_costs.avg(ci_costs.input_tokens)
            # Rough: system overhead is ~60 tokens, user query ~20 tokens.
            system_overhead = 60
            base_doc_tokens = max(1, int(avg_ci_input - system_overhead - 20))

            project_costs_at_scale(
                base_doc_tokens=base_doc_tokens,
                rag_cost_per_query=rag_costs.cost_per_query(eval_model),
                rag_embed_tokens_per_query=rag_costs.avg(rag_costs.embedding_tokens),
                rag_input_tokens_per_query=rag_costs.avg(rag_costs.input_tokens),
                rag_output_tokens_per_query=rag_costs.avg(rag_costs.output_tokens),
                ci_system_overhead_tokens=system_overhead,
                ci_output_tokens_per_query=ci_costs.avg(ci_costs.output_tokens),
                chat_model=eval_model,
            )

        # ── Verdict ───────────────────────────────────────────────────────
        if run_rag and run_ci:
            print(f"\n{'═' * 72}")
            print("  VERDICT")
            print(f"{'═' * 72}")

            faith_r = rag_scores.get("faithfulness", 0)
            faith_c = ci_scores.get("faithfulness", 0)
            rel_r = rag_scores.get("relevancy", 0)
            rel_c = ci_scores.get("relevancy", 0)

            quality_winner = "tie"
            if faith_c > faith_r + 0.02 and rel_c > rel_r + 0.02:
                quality_winner = "ci"
            elif faith_r > faith_c + 0.02 and rel_r > rel_c + 0.02:
                quality_winner = "rag"

            cost_winner = "tie"
            rag_cpq = rag_costs.cost_per_query(eval_model)
            ci_cpq = ci_costs.cost_per_query(eval_model)
            if ci_cpq < rag_cpq * 0.9:
                cost_winner = "ci"
            elif rag_cpq < ci_cpq * 0.9:
                cost_winner = "rag"

            lat_winner = "tie"
            rag_lat = rag_costs.avg(rag_costs.latencies_ms)
            ci_lat = ci_costs.avg(ci_costs.latencies_ms)
            if ci_lat < rag_lat * 0.8:
                lat_winner = "ci"
            elif rag_lat < ci_lat * 0.8:
                lat_winner = "rag"

            labels = {"rag": "RAG", "ci": "Context Injection", "tie": "Tie"}
            print(f"  Quality:   {labels[quality_winner]}")
            print(f"  Cost:      {labels[cost_winner]}  (at current KB size)")
            print(f"  Latency:   {labels[lat_winner]}")

            print()
            print("  NOTE: These results reflect the current ~800-token test KB.")
            print("  At larger KB sizes, RAG cost stays constant while CI scales linearly.")
            print("  See the cost projection table above for break-even analysis.")
            print(f"{'═' * 72}")

        # ── Multi-Turn Benchmark ──────────────────────────────────────────
        if multi_turn and env:
            await run_multi_turn_benchmark(
                env=env,
                full_doc_text=full_doc_text,
                model=eval_model,
                pipeline=pipeline,
            )

    finally:
        if env:
            await cleanup(env)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="RAG vs Context Injection benchmark")
    parser.add_argument("--model", default=None, help=f"Chat/judge model (default: {DEFAULT_CHAT_MODEL})")
    parser.add_argument(
        "--pipeline",
        choices=["both", "rag", "ci"],
        default="both",
        help="Which pipeline to benchmark (default: both)",
    )
    parser.add_argument(
        "--multi-turn",
        action="store_true",
        help="Run multi-turn conversation scenarios (in addition to single-turn eval)",
    )
    _args = parser.parse_args()
    asyncio.run(main(chat_model=_args.model, pipeline=_args.pipeline, multi_turn=_args.multi_turn))
