"""RAG embedding model comparison via OpenRouter.

Routes every embedding call AND the LLM judge through a single OpenRouter
endpoint so the comparison stays apples-to-apples (same auth, same proxy
latency, same retry behaviour) and we manage one API key instead of
three. Trade-off: OpenRouter adds ~5% pricing markup and a small proxy
hop on top of provider latency. For an eval we accept that for the
unified-config win; production routing decisions can revisit later.

Models compared (via OpenRouter slugs, all confirmed live 2026-04):
  - openai/text-embedding-3-small      — current production (1536d native)
  - openai/text-embedding-3-large      — 3072d, more capacity
  - google/gemini-embedding-2-preview  — Gemini 2 line, 3072d native
  - perplexity/pplx-embed-v1-4b        — 4B-param, 2560d native (int8-quantized,
                                         unnormalized — keep as-is for cosine)

Judge: deepseek/deepseek-v4-pro with reasoning enabled (chosen to avoid the
OpenAI-judges-OpenAI self-favouritism bias the harness used to have — the
judge is in a different model family from any of the candidates, and
reasoning produces more deliberate scores than single-pass models).

Each model gets its own Qdrant collection so retrieval is isolated;
indexing happens once, eval queries reuse the index.

Latency split (matters because we run inside a realtime call loop):
  - embed_query_ms   ← single-query embedding call. Blocks the user.
  - retrieval_ms     ← Qdrant nearest-neighbour search.
  - rag_total_ms     ← embed_query + retrieval. The "user spoke → context
                       is on the LLM's desk" critical path.
  - answer_gen_ms    ← Eval-only. Production has the realtime LLM doing this.
  - judge_ms         ← Eval-only.

For each metric we report mean / P50 / P95 / P99 across all 20 cases —
P95 is what users actually feel under load; mean alone hides tail-latency
regressions. The current 20 cases are restaurant-domain only by design;
expand to a second corpus before making a production swap decision.

Run via Docker once OPENROUTER_API_KEY is configured:
    docker compose exec backend python -m tests.manual.eval_rag_embedding_comparison
    docker compose exec backend python -m tests.manual.eval_rag_embedding_comparison --only google,perplexity
"""

import argparse
import asyncio
import contextlib
import os
import statistics
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from langchain_text_splitters import RecursiveCharacterTextSplitter
from openai import AsyncOpenAI
from pydantic import BaseModel, Field
from qdrant_client.models import Distance, PointStruct, VectorParams


class JudgeScores(BaseModel):
    # Single structured judgment over all three rubrics — one call instead
    # of three. Bounded floats; the model can't return values outside [0, 1]
    # without Pydantic raising. ValidationError → fall back to zeros (noisy
    # but doesn't crash the run).
    faithfulness: float = Field(ge=0.0, le=1.0)
    relevancy: float = Field(ge=0.0, le=1.0)
    contextual_precision: float = Field(ge=0.0, le=1.0)


_BACKEND_ROOT = str(Path(__file__).resolve().parents[2])
if _BACKEND_ROOT not in sys.path:
    sys.path.insert(0, _BACKEND_ROOT)

from src.infrastructure.qdrant import get_qdrant_client

DOC_PATH = Path(__file__).parent.parent / "restaurant_knowledge.md"

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

# OpenRouter's documented attribution headers — passed as ``extra_headers``
# on every call per their official OpenAI-SDK example. They scope per-app
# rate limits and surface the eval cleanly in the OpenRouter dashboard.
OPENROUTER_HEADERS = {
    "HTTP-Referer": "https://alloya.ru",
    "X-OpenRouter-Title": "Alloya RAG Embedding Eval",
}

# Different model family from any of the embedding candidates → avoids the
# "judge favours its own family" bias that hits OpenAI-judging-OpenAI runs.
# Reasoning enabled so the judge thinks before scoring (extra tokens billed
# but the eval produces ~80 judge calls total — the deliberation premium is
# worth it for trustworthy scores).
JUDGE_MODEL = "deepseek/deepseek-v4-pro"
# Reasoning DISABLED based on calibration sweep (tests/manual/judge_calibration.py):
#   - With reasoning on, the consolidated 1-call format was unstable across
#     runs (MAE swung 0.100 → 0.278 between identical runs).
#   - 3-call sequential without reasoning was tied for best accuracy
#     (0.086 MAE) AND deterministic across runs.
# Auto-routing across DeepSeek-v4-Pro providers — OpenRouter picks by
# price/latency/availability with no pin from us. Earlier attempt to pin
# Together died on a 429 mid-run; auto-routing gives resilience for free.
JUDGE_EXTRA_BODY: dict | None = None

# Editorial vendor-risk dimensions, NOT measured by this eval. Refresh
# before any production swap — provider policies, regional availability,
# and deprecation timelines change. Last reviewed: 2026-04. The eval
# measures quality, latency, and live cost; this table fills the
# strategic-decision gaps the eval cannot reach (vendor stability, lock-in,
# regional access for our RU/BY/KZ workspaces).
VENDOR_RISK = {
    "oai-small": {
        "provider": "OpenAI (direct or OpenRouter)",
        "regional_availability": "Global; OpenAI restricts RU billing — verify per-workspace routing or proxy via OpenRouter",
        "model_maturity": "Production since 2024-01; well-documented deprecation playbook (~12mo notice)",
        "lock_in": "Proprietary; switching = full reindex of every workspace's vector store",
    },
    "oai-large": {
        "provider": "OpenAI (direct or OpenRouter)",
        "regional_availability": "Same as small — OpenAI billing restrictions for RU apply",
        "model_maturity": "Production since 2024-01; same line as small, same deprecation policy",
        "lock_in": "Proprietary; 3072d vectors not portable to smaller-dim models without reindex",
    },
    "google": {
        "provider": "Google AI / Gemini (via OpenRouter)",
        "regional_availability": "Gemini API has regional gates; OpenRouter proxy works but check ToS for production RU traffic",
        "model_maturity": "Gemini-2 embeddings are newer than OAI text-embedding-3 line; less battle-tested for RU",
        "lock_in": "Proprietary; 3072d native — same reindex cost as oai-large",
    },
    "perplexity": {
        "provider": "Perplexity (via OpenRouter)",
        "regional_availability": "Smaller provider; check Perplexity ToS for commercial use, no public RU stance",
        "model_maturity": "pplx-embed-v1-4b is recent (2024+); less SLA track record vs OAI/Google",
        "lock_in": "Proprietary 4B-param model; int8-quantized output is unusual — migration tooling immature",
    },
}

# All four candidates are confirmed live on OpenRouter as of 2026-04. ``dim``
# is the native output dimensionality each model returns by default — we
# do NOT pass a ``dimensions`` parameter at the request layer because
# OpenRouter's /v1/embeddings reference doesn't document one. Trusting
# native avoids a "silently returns the wrong dim, mismatches our Qdrant
# collection" trap.
#
# pplx-embed-v1-4b emits int8-quantized, unnormalized float vectors per
# Perplexity's spec and explicitly requires cosine similarity. Qdrant's
# COSINE metric normalizes internally for distance, so storing unnormalized
# is correct — do NOT add a normalization step before upsert.
# Embedding pricing fetched manually from each model's /pricing page on
# OpenRouter (verified 2026-04-28). The /models API endpoint does NOT
# return embedding-model pricing — only chat models — so we can't fetch
# live like we do for the judge. Re-verify each value before any
# production swap; OpenRouter pricing changes without notice.
EMBEDDING_MODELS = {
    "oai-small": {
        "label": "OAI small (1536d)",
        "openrouter_slug": "openai/text-embedding-3-small",
        "dim": 1536,
        "price_per_1m_in": 0.02,
    },
    "oai-large": {
        "label": "OAI large (3072d)",
        "openrouter_slug": "openai/text-embedding-3-large",
        "dim": 3072,
        "price_per_1m_in": 0.13,
    },
    "google": {
        "label": "Google Gemini-2 (3072d)",
        "openrouter_slug": "google/gemini-embedding-2-preview",
        "dim": 3072,
        "price_per_1m_in": 0.20,
    },
    "perplexity": {
        "label": "Perplexity pplx-4b (2560d)",
        "openrouter_slug": "perplexity/pplx-embed-v1-4b",
        "dim": 2560,
        "price_per_1m_in": 0.03,
    },
}
EMBEDDING_PRICING_VERIFIED = "2026-04-28"

EVAL_CASES = [
    {
        "name": "ru_svinaya_rulka",
        "query": "Сколько стоит свиная рулька?",
        "category": "russian",
        "must_contain": "1490",
    },
    {
        "name": "ru_chasy_raboty",
        "query": "Когда вы открыты в субботу?",
        "category": "russian",
        "must_contain": "23:00",
    },
    {
        "name": "ru_bronirovanie",
        "query": "Могу ли я у вас забронировать столик?",
        "category": "russian",
        "must_contain": "бронирован",
    },
    {
        "name": "ru_detskoe_menu",
        "query": "У вас есть что-нибудь для детей в меню?",
        "category": "russian",
        "must_contain": "490",
    },
    {
        "name": "ru_biznes_lanch",
        "query": "У вас есть бизнес-ланч в будние дни?",
        "category": "russian_compound",
        "must_contain": None,
    },
    {
        "name": "ru_letnyaya_veranda",
        "query": "Можно ли у вас посидеть на летней веранде?",
        "category": "russian_compound",
        "must_contain": None,
    },
    {
        "name": "ru_blyudo_dnya",
        "query": "Есть ли у вас блюдо дня или рекомендации шеф-повара?",
        "category": "russian_compound",
        "must_contain": None,
    },
    {
        "name": "ru_eda_s_soboy",
        "query": "Вы делаете еду на вынос?",
        "category": "russian_compound",
        "must_contain": None,
    },
    {
        "name": "ru_korporativ",
        "query": "Мы хотели бы провести у вас корпоратив",
        "category": "russian_compound",
        "must_contain": None,
    },
    {
        "name": "ru_zdravstvuyte",
        "query": "Здравствуйте, есть ли свободные столики на сегодняшний вечер?",
        "category": "russian_dialect",
        "must_contain": None,
    },
    {
        "name": "ru_garnir",
        "query": "Подскажите, какой гарнир идёт к шницелю?",
        "category": "russian_dialect",
        "must_contain": "шницел",
    },
    {
        "name": "ru_allergeny",
        "query": "Не могли бы вы сообщить об аллергенах в основных блюдах?",
        "category": "russian_formal",
        "must_contain": None,
    },
    {
        "name": "ru_dostupnost",
        "query": "Доступен ли ресторан для посетителей на инвалидных колясках?",
        "category": "russian_formal",
        "must_contain": None,
    },
    {
        "name": "ru_ozhidanie",
        "query": "Какое время ожидания без брони?",
        "category": "russian_formal",
        "must_contain": None,
    },
    {"name": "en_head_chef", "query": "Who is the head chef?", "category": "english", "must_contain": "Brenner"},
    {"name": "en_parking", "query": "Is there parking nearby?", "category": "english", "must_contain": "Тверской"},
    {
        "name": "en_pork_knuckle",
        "query": "How much is the roasted pork knuckle?",
        "category": "english",
        "must_contain": "1490",
    },
    {
        "name": "en_private_room",
        "query": "Can I book a private room for a birthday party?",
        "category": "english",
        "must_contain": "40",
    },
    {
        "name": "ru_stt_goryachee",
        "query": "Эээ, подскажите пожалуйста, какое у вас самое дорогое горячее блюдо",
        "category": "russian_stt",
        "must_contain": "1790",
    },
    {
        "name": "ru_stt_vegetarianskoe",
        "query": "Ну это, у вас есть какие-нибудь вегетарианские штуки",
        "category": "russian_stt",
        "must_contain": None,
    },
]


@dataclass
class CaseResult:
    name: str
    query: str
    category: str
    must_contain: str | None
    retrieval_recall: bool = False
    context_not_empty: bool = False
    faithfulness: float = 0.0
    relevancy: float = 0.0
    contextual_precision: float = 0.0
    answer: str = ""
    chunks_retrieved: int = 0
    embed_query_ms: float = 0.0
    retrieval_ms: float = 0.0
    answer_gen_ms: float = 0.0
    judge_ms: float = 0.0

    @property
    def rag_total_ms(self) -> float:
        # Production-relevant critical path: query embedding + retrieval.
        # Excludes answer generation and judging which only happen during eval.
        return self.embed_query_ms + self.retrieval_ms


@dataclass
class ModelResults:
    key: str
    label: str
    cases: list[CaseResult] = field(default_factory=list)
    index_latency_ms: float = 0.0
    total_index_tokens: int = 0
    total_query_tokens: int = 0


async def fetch_pricing(client: AsyncOpenAI) -> dict[str, dict[str, float]]:
    # Live fetch from OpenRouter's /models endpoint — pricing changes
    # without notice, hardcoded values go stale fast. Returns
    # {slug: {"prompt": $/1M, "completion": $/1M}}. On failure returns {}
    # so the eval still runs but cost columns show "N/A".
    #
    # Caveat: OpenRouter's /models endpoint only lists *chat* models —
    # the four embedding slugs we test are NOT returned by it (verified
    # 2026-04). So this works for the judge cost but embedding cost
    # shows "verify on model page" — refresh manually before any
    # production swap. We don't hardcode embedding prices on purpose
    # (per the project's "verify current versions" rule — stale prices
    # in code are worse than an explicit gap pointing at the live page).
    try:
        # OpenRouter returns prices as $/token strings; we multiply by 1M
        # to display $/1M-tokens (the unit everyone reasons in).
        # Use the underlying http client to hit the unauthenticated /models
        # endpoint — OpenAI SDK has no first-class accessor for it.
        http = client._client  # AsyncOpenAI wraps an httpx.AsyncClient
        response = await http.get(f"{OPENROUTER_BASE_URL}/models")
        response.raise_for_status()
        models = response.json().get("data", [])
        return {
            m["id"]: {
                "prompt": float(m["pricing"]["prompt"]) * 1_000_000,
                "completion": float(m["pricing"]["completion"]) * 1_000_000,
            }
            for m in models
            if "pricing" in m and "id" in m
        }
    except Exception as exc:
        print(f"  ⚠️  Pricing fetch failed ({exc}); cost columns will show N/A.")
        return {}


async def embed_texts(client: AsyncOpenAI, texts: list[str], slug: str) -> tuple[list[list[float]], int]:
    # ``encoding_format="float"`` matches OpenRouter's documented OpenAI-SDK
    # example — explicitly asks for float vectors (the alternative is
    # base64) so providers that default differently don't break the SDK's
    # response parser. ``extra_headers`` is per-call by OpenRouter
    # convention; ``default_headers`` on the client uses the wrong header
    # name spelling for their dashboard attribution.
    response = await client.embeddings.create(
        model=slug,
        input=texts,
        encoding_format="float",
        extra_headers=OPENROUTER_HEADERS,
    )
    vectors = [item.embedding for item in response.data]
    tokens = response.usage.prompt_tokens if response.usage else 0
    return vectors, tokens


async def chat_completion(
    client: AsyncOpenAI,
    messages: list[dict],
    max_tokens: int | None,
    *,
    with_reasoning: bool,
    response_format: dict | None = None,
) -> tuple[str, float, int, int]:
    # Returns (content, latency_ms, prompt_tokens, completion_tokens). Token
    # counts feed the cost-per-eval-run report. ``with_reasoning`` toggles
    # the DeepSeek reasoning channel — judges get it (deliberation > speed
    # for trustworthy scores), answer-gen does not (mimics production where
    # the realtime LLM has no reasoning budget).
    #
    # ``max_tokens`` is None for judge calls (model stops on its own once
    # it has the single-number answer; capping is an arbitrary floor that
    # could cut off legitimate deliberation on hard cases). Answer-gen
    # passes a real cap because there it mirrors a production budget.
    t0 = time.monotonic()
    # Reasoning channel only on judge calls — answer-gen mimics production
    # where the realtime LLM has no reasoning budget. With auto-routing
    # there's no provider config to forward when reasoning is off.
    extra_body = JUDGE_EXTRA_BODY if with_reasoning else None
    kwargs: dict = {
        "model": JUDGE_MODEL,
        "messages": messages,
        "temperature": 0,
        "extra_headers": OPENROUTER_HEADERS,
    }
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    if response_format is not None:
        kwargs["response_format"] = response_format
    if extra_body is not None:
        kwargs["extra_body"] = extra_body
    response = await client.chat.completions.create(**kwargs)
    latency_ms = (time.monotonic() - t0) * 1000
    content = response.choices[0].message.content or "" if response.choices else ""
    usage = response.usage
    p_tokens = usage.prompt_tokens if usage else 0
    c_tokens = usage.completion_tokens if usage else 0
    return content, latency_ms, p_tokens, c_tokens


_RUBRICS = {
    "faithfulness": (
        "Score 0.0-1.0. The answer uses ONLY information present in the context. "
        "No hallucinated facts. If context is empty and answer says it cannot find info, score 1.0."
    ),
    "relevancy": (
        "Score 0.0-1.0. The answer directly and completely addresses the question. "
        "A partial answer missing key facts scores lower. Honest 'I don't know' when info exists scores 0.2."
    ),
    "contextual_precision": (
        "Score 0.0-1.0. The retrieved context chunks are relevant to answering the question. "
        "High score = most chunks directly help. Empty context = 0.0."
    ),
}


async def _judge_one_rubric(
    client: AsyncOpenAI, query: str, answer: str, context_text: str, metric: str
) -> tuple[float, float, int, int]:
    # Single-number response — model stops naturally; no max_tokens cap.
    content, latency_ms, p_tokens, c_tokens = await chat_completion(
        client,
        messages=[
            {
                "role": "system",
                "content": (
                    f"You are an evaluation judge. {_RUBRICS[metric]} "
                    "Respond with ONLY a number between 0.0 and 1.0. Nothing else."
                ),
            },
            {"role": "user", "content": f"Question: {query}\n\nRetrieved context:\n{context_text}\n\nAnswer: {answer}"},
        ],
        max_tokens=None,
        with_reasoning=False,
    )
    raw = content.strip()
    try:
        score = float(raw)
    except ValueError:
        # Some routes append stray tokens — scan for the first parseable float.
        score = 0.0
        for tok in raw.replace(",", ".").split():
            try:
                score = float(tok)
                break
            except ValueError:
                continue
    score = max(0.0, min(1.0, score))
    return score, latency_ms, p_tokens, c_tokens


async def judge_all_metrics(
    client: AsyncOpenAI, query: str, answer: str, context: list[str]
) -> tuple[JudgeScores, float, int, int]:
    # 3 separate calls (per calibration: stable across runs, unlike 1-call
    # JSON which swung MAE 0.100→0.278). Run in parallel via asyncio.gather
    # so wall-clock latency ≈ slowest single rubric call, not 3× sequential.
    context_text = "\n---\n".join(context) if context else "(empty)"
    f_task, r_task, p_task = await asyncio.gather(
        _judge_one_rubric(client, query, answer, context_text, "faithfulness"),
        _judge_one_rubric(client, query, answer, context_text, "relevancy"),
        _judge_one_rubric(client, query, answer, context_text, "contextual_precision"),
    )
    f_score, f_lat, f_p, f_c = f_task
    r_score, r_lat, r_p, r_c = r_task
    p_score, p_lat, p_p, p_c = p_task
    scores = JudgeScores(faithfulness=f_score, relevancy=r_score, contextual_precision=p_score)
    # Wall-clock latency is max of the three (parallel), not sum.
    latency_ms = max(f_lat, r_lat, p_lat)
    return scores, latency_ms, f_p + r_p + p_p, f_c + r_c + p_c


async def generate_answer(client: AsyncOpenAI, query: str, context: list[str]) -> tuple[str, float, int, int]:
    if not context:
        return "I couldn't find specific information about that in the knowledge base.", 0.0, 0, 0
    context_text = "\n\n---\n\n".join(context)
    return await chat_completion(
        client,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a helpful restaurant assistant for «Золотой олень». "
                    "Answer using ONLY the context provided. If the context doesn't contain the answer, say so. "
                    "Answer concisely in the same language as the question."
                ),
            },
            {"role": "user", "content": f"Context:\n{context_text}\n\nQuestion: {query}"},
        ],
        max_tokens=200,
        with_reasoning=False,
    )


def _percentiles(values: list[float]) -> dict[str, float]:
    # P95/P99 matter more than mean for realtime — tail-latency is what
    # users feel under load. P50 is the typical case; mean is the
    # arithmetic-stats default; max is the worst-case ceiling.
    if not values:
        return {"mean": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0}
    sorted_vals = sorted(values)
    return {
        "mean": statistics.mean(values),
        "p50": statistics.median(values),
        "p95": sorted_vals[min(len(sorted_vals) - 1, int(len(sorted_vals) * 0.95))],
        "p99": sorted_vals[min(len(sorted_vals) - 1, int(len(sorted_vals) * 0.99))],
        "max": sorted_vals[-1],
    }


async def run_eval(only: list[str] | None = None) -> None:
    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        print("❌ OPENROUTER_API_KEY is not set — embedding + judge calls all route through OpenRouter.")
        print("   Configure the key in .env / docker compose env_file before running.")
        sys.exit(1)

    selected = list(EMBEDDING_MODELS.keys()) if not only else [k for k in EMBEDDING_MODELS if k in only]
    skipped = [k for k in EMBEDDING_MODELS if k not in selected]
    if not selected:
        print(f"❌ No matching models. Available: {list(EMBEDDING_MODELS.keys())}")
        sys.exit(1)

    print("=" * 80)
    print("  RAG EMBEDDING COMPARISON — OpenRouter routing, single key")
    print("=" * 80)
    print(f"  Judge model: {JUDGE_MODEL}")
    print(f"  Document:    {DOC_PATH.name}")
    print(f"  Eval cases:  {len(EVAL_CASES)}")
    print()
    for key, cfg in EMBEDDING_MODELS.items():
        tag = " ← production" if key == "oai-small" else ""
        print(f"  {cfg['label']:30s} {cfg['openrouter_slug']:45s}{tag}")
    print("=" * 80)

    doc_text = DOC_PATH.read_text()
    splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=200)
    chunks = splitter.split_text(doc_text)
    print(f"\n  Document: {len(doc_text)} chars → {len(chunks)} chunks")

    # Single OpenAI-compatible client routed through OpenRouter — embeddings
    # AND chat (judge + answer-gen) share it. This is OpenRouter's documented
    # integration path; no custom HTTP client needed.
    client = AsyncOpenAI(
        api_key=api_key,
        base_url=OPENROUTER_BASE_URL,
        # 5 retries with the SDK's built-in exponential backoff covers
        # transient rate-limits from upstream providers (we hit a 429 on
        # Together during dry-run with 2 retries). The SDK respects the
        # ``retry-after`` header so the wait is provider-driven, not guessed.
        max_retries=5,
        timeout=120.0,  # judge with reasoning can take longer than a vanilla chat call
    )

    pricing = await fetch_pricing(client)

    qdrant = get_qdrant_client()
    all_results: dict[str, ModelResults] = {}
    judge_prompt_tokens = 0
    judge_completion_tokens = 0
    answer_prompt_tokens = 0
    answer_completion_tokens = 0

    if skipped:
        print(f"\n  --only filter: skipping {skipped}\n")

    for model_key in selected:
        cfg = EMBEDDING_MODELS[model_key]
        print(f"\n{'─' * 80}")
        print(f"  EVALUATING: {cfg['label']}")
        print(f"{'─' * 80}")

        mr = ModelResults(key=model_key, label=cfg["label"])
        collection = f"eval_embed_{model_key}_{uuid.uuid4().hex[:8]}"

        try:
            await qdrant.create_collection(
                collection_name=collection,
                vectors_config=VectorParams(size=cfg["dim"], distance=Distance.COSINE),
            )

            print(f"  Indexing {len(chunks)} chunks at {cfg['dim']}d...")
            idx_start = time.monotonic()
            chunk_vecs, idx_tokens = await embed_texts(client, chunks, cfg["openrouter_slug"])
            mr.index_latency_ms = (time.monotonic() - idx_start) * 1000
            mr.total_index_tokens = idx_tokens

            points = [PointStruct(id=i, vector=vec, payload={"text": chunks[i]}) for i, vec in enumerate(chunk_vecs)]
            await qdrant.upsert(collection_name=collection, points=points)
            print(f"  Indexed in {mr.index_latency_ms:.0f}ms ({idx_tokens} tokens)")

            for case in EVAL_CASES:
                t_embed = time.monotonic()
                q_vecs, q_tokens = await embed_texts(client, [case["query"]], cfg["openrouter_slug"])
                embed_query_ms = (time.monotonic() - t_embed) * 1000
                mr.total_query_tokens += q_tokens

                t_retrieve = time.monotonic()
                search_result = await qdrant.query_points(
                    collection_name=collection,
                    query=q_vecs[0],
                    limit=3,
                )
                retrieval_ms = (time.monotonic() - t_retrieve) * 1000

                retrieved = [p.payload["text"] for p in search_result.points]

                answer, answer_gen_ms, ans_p, ans_c = await generate_answer(client, case["query"], retrieved)
                answer_prompt_tokens += ans_p
                answer_completion_tokens += ans_c

                scores, judge_ms, j_p, j_c = await judge_all_metrics(client, case["query"], answer, retrieved)
                faithfulness = scores.faithfulness
                relevancy = scores.relevancy
                precision = scores.contextual_precision
                judge_prompt_tokens += j_p
                judge_completion_tokens += j_c

                recall = True
                if case["must_contain"]:
                    haystack = " ".join(retrieved).lower()
                    recall = case["must_contain"].lower() in haystack

                cr = CaseResult(
                    name=case["name"],
                    query=case["query"],
                    category=case["category"],
                    must_contain=case["must_contain"],
                    retrieval_recall=recall,
                    context_not_empty=len(retrieved) > 0,
                    faithfulness=faithfulness,
                    relevancy=relevancy,
                    contextual_precision=precision,
                    answer=answer,
                    chunks_retrieved=len(retrieved),
                    embed_query_ms=embed_query_ms,
                    retrieval_ms=retrieval_ms,
                    answer_gen_ms=answer_gen_ms,
                    judge_ms=judge_ms,
                )
                mr.cases.append(cr)

                status = "✅" if recall and faithfulness >= 0.8 and relevancy >= 0.6 else "⚠️"
                print(
                    f"  {status} {case['name']:25s} F:{faithfulness:.2f} R:{relevancy:.2f} P:{precision:.2f}"
                    f"  recall:{'✓' if recall else '✗'}"
                    f"  rag:{cr.rag_total_ms:.0f}ms (embed:{embed_query_ms:.0f}ms ret:{retrieval_ms:.0f}ms)"
                )

            all_results[model_key] = mr

        finally:
            with contextlib.suppress(Exception):
                await qdrant.delete_collection(collection)

    print("\n" + "=" * 80)
    print("  COMPARISON REPORT")
    print("=" * 80)

    # Quality metrics — averages across all 20 cases per model.
    header = f"\n  {'Metric':30s}"
    for key in selected:
        header += f" {EMBEDDING_MODELS[key]['label']:>22s}"
    print(header)
    print(f"  {'─' * 30}" + f" {'─' * 22}" * len(selected))

    for metric in ["faithfulness", "relevancy", "contextual_precision"]:
        row = f"  {metric:30s}"
        for key in selected:
            vals = [getattr(c, metric) for c in all_results[key].cases]
            avg = sum(vals) / len(vals) if vals else 0.0
            row += f" {avg:>21.3f}"
        print(row)

    row = f"  {'retrieval_recall':30s}"
    for key in selected:
        recall_cases = [c for c in all_results[key].cases if c.must_contain]
        if recall_cases:
            pct = sum(1 for c in recall_cases if c.retrieval_recall) / len(recall_cases)
            row += f" {pct:>21.0%}"
        else:
            row += f" {'N/A':>22s}"
    print(row)

    # Latency stats — mean / P50 / P95 / P99 of the production-relevant
    # critical path (embed_query + retrieval). For realtime, P95 is the
    # right number to budget against; mean undersells what tail users feel.
    print("\n  RAG LATENCY (embed_query + retrieval, ms — what realtime feels):")
    print(f"  {'Stat':30s}", end="")
    for key in selected:
        print(f" {EMBEDDING_MODELS[key]['label']:>22s}", end="")
    print()
    print(f"  {'─' * 30}" + f" {'─' * 22}" * len(selected))
    for stat in ["mean", "p50", "p95", "p99", "max"]:
        row = f"  {stat:30s}"
        for key in selected:
            vals = [c.rag_total_ms for c in all_results[key].cases]
            row += f" {_percentiles(vals)[stat]:>21.0f}"
        print(row)

    print("\n  EMBED-QUERY LATENCY (ms — single query, the realtime block):")
    for stat in ["mean", "p50", "p95"]:
        row = f"  {stat:30s}"
        for key in selected:
            vals = [c.embed_query_ms for c in all_results[key].cases]
            row += f" {_percentiles(vals)[stat]:>21.0f}"
        print(row)

    print("\n  RETRIEVAL LATENCY (ms — Qdrant search, scales with vector dim):")
    for stat in ["mean", "p50", "p95"]:
        row = f"  {stat:30s}"
        for key in selected:
            vals = [c.retrieval_ms for c in all_results[key].cases]
            row += f" {_percentiles(vals)[stat]:>21.0f}"
        print(row)

    print("\n  INDEX-TIME LATENCY (one-shot, doesn't matter for realtime):")
    row = f"  {'index_total_ms':30s}"
    for key in selected:
        row += f" {all_results[key].index_latency_ms:>21.0f}"
    print(row)

    categories = sorted({c["category"] for c in EVAL_CASES})

    print("\n  PER-CATEGORY RELEVANCY (higher = better):")
    print(f"  {'Category':25s}", end="")
    for key in selected:
        print(f" {EMBEDDING_MODELS[key]['label']:>22s}", end="")
    print()
    print(f"  {'─' * 25}" + f" {'─' * 22}" * len(selected))

    for cat in categories:
        row = f"  {cat:25s}"
        for key in selected:
            cat_cases = [c for c in all_results[key].cases if c.category == cat]
            avg = sum(c.relevancy for c in cat_cases) / len(cat_cases) if cat_cases else 0.0
            row += f" {avg:>21.3f}"
        print(row)

    # PER-CATEGORY-RUSSIAN cut — the production market is RU-first, so the
    # combined-Russian view matters more than the global average for our
    # decision. No composite, no penalty — raw quality + raw latency.
    print(f"\n{'─' * 80}")
    print("  RUSSIAN QUERIES (combined cut — primary market)")
    print(f"{'─' * 80}")
    for key in selected:
        russian_cases = [c for c in all_results[key].cases if c.category.startswith("russian")]
        if not russian_cases:
            continue
        avg_f = sum(c.faithfulness for c in russian_cases) / len(russian_cases)
        avg_r = sum(c.relevancy for c in russian_cases) / len(russian_cases)
        avg_p = sum(c.contextual_precision for c in russian_cases) / len(russian_cases)
        recall_cases = [c for c in russian_cases if c.must_contain]
        recall = sum(1 for c in recall_cases if c.retrieval_recall) / len(recall_cases) if recall_cases else 1.0
        rag_p95 = _percentiles([c.rag_total_ms for c in russian_cases])["p95"]
        print(
            f"    {EMBEDDING_MODELS[key]['label']:30s}"
            f"  F:{avg_f:.3f}  R:{avg_r:.3f}  P:{avg_p:.3f}"
            f"  recall:{recall:.0%}  rag_p95:{rag_p95:.0f}ms"
        )

    # COST DIMENSION — embedding pricing from per-model /pricing pages
    # (manually verified — /models API doesn't expose embedding rates).
    # Judge pricing is live from /models. Tokens × unit price gives both
    # this-run cost and a 1M-query projection so the reader can plug in
    # their own volume.
    print(f"\n{'─' * 80}")
    print(f"  COST DIMENSION  (embedding $/1M verified {EMBEDDING_PRICING_VERIFIED})")
    print(f"{'─' * 80}")
    print(f"  {'Model':30s} {'$/1M-in':>9s} {'idx-tok':>9s} {'idx-cost':>10s} {'mean-q':>8s} {'$/1M-qry':>11s}")
    print(f"  {'─' * 30} {'─' * 9} {'─' * 9} {'─' * 10} {'─' * 8} {'─' * 11}")
    for key in selected:
        mr = all_results[key]
        cfg = EMBEDDING_MODELS[key]
        unit = cfg["price_per_1m_in"]
        idx_cost = mr.total_index_tokens * unit / 1_000_000
        mean_q_tokens = mr.total_query_tokens / max(len(mr.cases), 1)
        cost_per_1m = mean_q_tokens * unit  # mean tokens × $/1M-tok = $ per 1M queries
        print(
            f"  {cfg['label']:30s} ${unit:>7.4f} {mr.total_index_tokens:>9d}"
            f" ${idx_cost:>8.5f} {mean_q_tokens:>8.1f} ${cost_per_1m:>9.2f}"
        )
    print(
        "\n  Reading guide:"
        "\n    idx-cost   = one-time cost to embed the restaurant_knowledge.md fixture"
        "\n    mean-q     = mean prompt tokens per user query (incl. OpenRouter overhead)"
        "\n    $/1M-qry   = projected embedding cost for 1M production queries (no judge/answer-gen)"
    )

    # Eval-overhead cost surface — same judge across all models, so it
    # doesn't affect the comparison, but useful to know what the eval
    # itself burned. With reasoning enabled, completion tokens include the
    # internal reasoning channel.
    judge_unit_in = pricing.get(JUDGE_MODEL, {}).get("prompt")
    judge_unit_out = pricing.get(JUDGE_MODEL, {}).get("completion")
    if judge_unit_in is not None and judge_unit_out is not None:
        judge_cost = (judge_prompt_tokens * judge_unit_in + judge_completion_tokens * judge_unit_out) / 1_000_000
        answer_cost = (answer_prompt_tokens * judge_unit_in + answer_completion_tokens * judge_unit_out) / 1_000_000
        print(
            f"\n  Eval-overhead (judge + answer-gen, {JUDGE_MODEL}, auto-routed):"
            f"\n    Judge:      {judge_prompt_tokens:>7d} in + {judge_completion_tokens:>7d} out → ${judge_cost:.4f}"
            f"\n    Answer-gen: {answer_prompt_tokens:>7d} in + {answer_completion_tokens:>7d} out → ${answer_cost:.4f}"
            f"\n    Total this run: ${(judge_cost + answer_cost):.4f}"
        )
    else:
        print(f"\n  Eval-overhead: pricing unavailable for {JUDGE_MODEL}")

    # VENDOR RISK — editorial, NOT measured by this eval. Refresh before
    # any production swap; provider policies and regional access change.
    print(f"\n{'─' * 80}")
    print("  VENDOR RISK (editorial — verify before production swap)")
    print(f"{'─' * 80}")
    for key in selected:
        risk = VENDOR_RISK.get(key, {})
        if not risk:
            continue
        print(f"\n  {EMBEDDING_MODELS[key]['label']}")
        print(f"    Provider:     {risk['provider']}")
        print(f"    RU/BY/KZ:     {risk['regional_availability']}")
        print(f"    Maturity:     {risk['model_maturity']}")
        print(f"    Lock-in:      {risk['lock_in']}")

    # SUMMARY POINTER — no winner declared. Strategic decision needs more
    # data than this eval provides (real query distribution, multi-corpus,
    # production-region latency, shadow-mode validation). The orthogonal
    # axes above are decision *inputs*, not the decision itself.
    print(f"\n{'─' * 80}")
    print("  This eval is a directional screening test — not a production-swap mandate.")
    print("  Decide on quality + latency + cost + vendor risk together; reject the")
    print("  temptation to collapse them into a single composite score.")
    print(f"{'─' * 80}")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--only",
        type=str,
        default="",
        help=(
            "Comma-separated subset of model keys to run "
            f"(available: {','.join(EMBEDDING_MODELS.keys())}). "
            "Use this to skip already-validated models when iterating on a failing one — "
            "saves tokens on every retry."
        ),
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    only = [s.strip() for s in args.only.split(",") if s.strip()] if args.only else None
    asyncio.run(run_eval(only=only))
