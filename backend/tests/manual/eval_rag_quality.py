"""RAG quality evaluation using Pydantic Evals.

Indexes a test knowledge document, runs eval cases through the full
retrieval + generation pipeline. Reports quality and latency metrics.

Test cases span 8 categories reflecting real voice call patterns:
  - factual: clean factual lookups (baseline)
  - conversational: spoken/informal language
  - stt_artifacts: filler words, false starts, STT noise
  - russian: Russian language queries
  - vocab_gap: caller uses different terms than document
  - ambiguous: vague or under-specified queries
  - multi_part: compound questions
  - negative: info NOT in the knowledge base

Metrics:
  - faithfulness (LLM judge): answer grounded in retrieved context
  - relevancy (LLM judge): answer addresses the question
  - contextual_precision (LLM judge): retrieved chunks are relevant
  - retrieval_recall (assertion): required facts appear in retrieved chunks
  - context_not_empty (assertion): at least one chunk was retrieved
  + latency per query (embedding + Qdrant breakdown)

Run via Docker:
    docker compose exec backend python -m tests.manual.eval_rag_quality

Requires OPENAI_API_KEY environment variable.
"""

import asyncio
import contextlib
import math
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic_ai.settings import ModelSettings
from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext, LLMJudge
from pydantic_evals.evaluators.llm_as_a_judge import set_default_judge_model

from src.ai.models import DEFAULT_CHAT_MODEL, DEFAULT_EMBEDDING_MODEL, MODEL_REGISTRY
from src.enums.assistant import FirstMessageModeEnum, OpenAIVoiceEnum
from src.enums.common import LanguageEnum
from src.enums.knowledge import KnowledgeDocumentStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.openrouter import get_openrouter_client as get_openai_client
from src.infrastructure.qdrant import get_qdrant_client
from src.infrastructure.storage import save_file
from src.models.assistant import assistant_knowledge_documents
from src.models.knowledge_document import KnowledgeDocument
from src.models.user import User
from src.models.workspace import Workspace
from src.schemas.assistant import AssistantCreate
from src.services.assistant import AssistantService
from src.services.knowledge import KnowledgeService

DOC_PATH = Path(__file__).parent.parent / "restaurant_knowledge.md"

# Per-metric pass thresholds.
THRESHOLDS: dict[str, float] = {"faithfulness": 0.90, "relevancy": 0.80, "contextual_precision": 0.35}

# Score metrics tracked by the LLM judge.
SCORE_METRICS = ("faithfulness", "relevancy", "contextual_precision")


# ---------------------------------------------------------------------------
# Query categories
# ---------------------------------------------------------------------------

QueryCategory = Literal[
    "factual",
    "conversational",
    "stt_artifacts",
    "russian",
    "vocab_gap",
    "ambiguous",
    "multi_part",
    "negative",
]


# ---------------------------------------------------------------------------
# Task I/O types
# ---------------------------------------------------------------------------


@dataclass
class RAGInput:
    query: str
    category: QueryCategory


@dataclass
class RAGOutput:
    answer: str
    retrieval_context: list[str]


@dataclass
class RAGMetadata:
    must_contain: str | None = None


# ---------------------------------------------------------------------------
# Latency tracker
# ---------------------------------------------------------------------------


@dataclass
class SearchMetrics:
    """Collects per-query latency data across an eval run."""

    search_latencies_ms: list[float] = field(default_factory=list)
    embedding_latencies_ms: list[float] = field(default_factory=list)
    qdrant_latencies_ms: list[float] = field(default_factory=list)
    embedding_tokens: list[int] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)

    def avg(self, lst: list) -> float:
        return sum(lst) / len(lst) if lst else 0.0

    def stddev(self, lst: list) -> float:
        if len(lst) < 2:
            return 0.0
        mean = self.avg(lst)
        return math.sqrt(sum((x - mean) ** 2 for x in lst) / (len(lst) - 1))

    def print_summary(self, label: str) -> None:
        n = len(self.search_latencies_ms)
        print(f"\n{'─' * 60}")
        print(f"  {label} — {n} queries")
        print(f"{'─' * 60}")

        print(
            f"  Total search latency (avg ± std): {self.avg(self.search_latencies_ms):>7.0f} ± {self.stddev(self.search_latencies_ms):>5.0f} ms"
        )
        print(
            f"    ├─ Embedding latency (avg ± std):{self.avg(self.embedding_latencies_ms):>6.0f} ± {self.stddev(self.embedding_latencies_ms):>5.0f} ms"
        )
        print(
            f"    └─ Qdrant search (avg ± std):    {self.avg(self.qdrant_latencies_ms):>6.0f} ± {self.stddev(self.qdrant_latencies_ms):>5.0f} ms"
        )

        embed_spec = MODEL_REGISTRY.get(DEFAULT_EMBEDDING_MODEL)
        if embed_spec and self.embedding_tokens:
            total_emb = sum(self.embedding_tokens)
            embed_cost = (total_emb * embed_spec.input_per_m) / 1_000_000
            print(f"\n  Embedding cost (total):          ${embed_cost:.6f}")
            print(f"  Embedding tokens (avg):          {total_emb / n:.0f}")


# ---------------------------------------------------------------------------
# Custom evaluators
# ---------------------------------------------------------------------------


@dataclass
class RetrievalRecall(Evaluator[RAGInput, RAGOutput, RAGMetadata]):
    """Check that retrieved chunks contain a required factual substring."""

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
            return EvaluationReason(value=True, reason=f"Found '{ctx.metadata.must_contain}' in retrieved chunks")

        return EvaluationReason(
            value=False,
            reason=f"'{ctx.metadata.must_contain}' missing from {len(ctx.output.retrieval_context)} retrieved chunks",
        )


@dataclass
class ContextNotEmpty(Evaluator[RAGInput, RAGOutput, RAGMetadata]):
    """Assert that the retrieval returned at least one chunk."""

    def evaluate(self, ctx: EvaluatorContext[RAGInput, RAGOutput, RAGMetadata]) -> EvaluationReason:
        n = len(ctx.output.retrieval_context)
        if n > 0:
            return EvaluationReason(value=True, reason=f"Retrieved {n} chunk(s)")
        return EvaluationReason(value=False, reason="Retrieval returned 0 chunks")


# ---------------------------------------------------------------------------
# Knowledge environment setup / teardown
# ---------------------------------------------------------------------------


async def setup_knowledge_env() -> dict:
    """Create a fresh workspace and index the test document."""
    async with db_context() as db:
        slug = f"eval-{uuid.uuid4().hex[:8]}"
        workspace = Workspace(name="eval-rag", slug=slug)
        db.add(workspace)
        await db.flush()

        user = User(
            email=f"eval-{slug}@alloya.test",
            password_hash="not-a-real-hash",
            workspace_id=workspace.id,
        )
        db.add(user)
        await db.flush()

        workspace_id = workspace.id

        assistant_service = AssistantService(db)
        assistant = await assistant_service.create_assistant(
            AssistantCreate(
                name="Eval Restaurant Agent",
                system_prompt="Вы — голосовой ассистент ресторана. Отвечайте на вопросы, используя базу знаний.",
                language=LanguageEnum.RU.value,
                voice=OpenAIVoiceEnum.MARIN.value,
                llm_model="gpt-realtime-1.5",
                first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
                first_message="Здравствуйте, ресторан «Золотой олень». Чем могу помочь?",
                recording_enabled=True,
                recording_consent_message="Этот звонок может быть записан для контроля качества.",
            ),
            workspace_id,
        )

        doc_content = DOC_PATH.read_bytes()
        doc = KnowledgeDocument(
            filename="restaurant_knowledge.md",
            original_filename="restaurant_knowledge.md",
            content_type="text/markdown",
            file_size=len(doc_content),
            storage_key=f"knowledge/{workspace_id}/eval/restaurant_knowledge.md",
            chunk_count=0,
            status=KnowledgeDocumentStatusEnum.PROCESSING,
            workspace_id=workspace_id,
        )
        db.add(doc)
        await db.commit()

        await save_file(doc.storage_key, doc_content, content_type="text/markdown")

        knowledge_service = KnowledgeService(db)
        await knowledge_service.process_document(doc, doc_content)
        await db.commit()

        await db.execute(
            assistant_knowledge_documents.insert().values(assistant_id=assistant.id, knowledge_document_id=doc.id)
        )
        await db.commit()

        print(f"  Indexed {doc.chunk_count} chunks  |  Model: {DEFAULT_EMBEDDING_MODEL}")

        return {
            "workspace_id": workspace_id,
            "assistant_id": assistant.id,
        }


async def cleanup(env: dict) -> None:
    """Clean up Qdrant collection."""
    with contextlib.suppress(Exception):
        qdrant = get_qdrant_client()
        await qdrant.delete_collection(f"workspace_{env['workspace_id']}")


# ---------------------------------------------------------------------------
# RAG task: search + generate
# ---------------------------------------------------------------------------


async def generate_answer(query: str, context_chunks: list[str], model: str = DEFAULT_CHAT_MODEL) -> str:
    """Generate an LLM answer using retrieved context."""
    if not context_chunks:
        return "I couldn't find specific information about that in the knowledge base."

    context_text = "\n\n---\n\n".join(context_chunks)
    openai = get_openai_client()
    response = await openai.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a helpful restaurant assistant for Золотой олень. "
                    "Answer the user's question using ONLY the knowledge base context provided. "
                    "If the context doesn't contain the answer, say so. "
                    "Answer concisely. Do not add generic offers for help."
                ),
            },
            {
                "role": "user",
                "content": f"Knowledge base context:\n{context_text}\n\nQuestion: {query}",
            },
        ],
        temperature=0,
        max_completion_tokens=300,
    )
    return response.choices[0].message.content or ""


# ---------------------------------------------------------------------------
# Instrumented search with latency breakdown
# ---------------------------------------------------------------------------


async def instrumented_search(
    knowledge_service: KnowledgeService,
    workspace_id: uuid.UUID,
    query: str,
    assistant_id: uuid.UUID,
    metrics: SearchMetrics,
    category: str,
) -> list[str]:
    """Run knowledge search with per-stage latency instrumentation."""
    overall_start = time.perf_counter()

    # Wrap _get_query_embedding_cached to measure embedding latency.
    original_embed = knowledge_service._get_query_embedding_cached

    async def timed_embed(q: str):
        t0 = time.perf_counter()
        result = await original_embed(q)
        elapsed = (time.perf_counter() - t0) * 1000
        metrics.embedding_latencies_ms.append(elapsed)
        metrics.embedding_tokens.append(result[1])
        return result

    # Wrap qdrant.query_points to measure search latency.
    original_qdrant_query = knowledge_service.qdrant.query_points

    async def timed_qdrant_query(*args, **kwargs):
        t0 = time.perf_counter()
        result = await original_qdrant_query(*args, **kwargs)
        elapsed = (time.perf_counter() - t0) * 1000
        metrics.qdrant_latencies_ms.append(elapsed)
        return result

    # Monkey-patch for instrumentation, then restore.
    knowledge_service._get_query_embedding_cached = timed_embed
    knowledge_service.qdrant.query_points = timed_qdrant_query

    try:
        outcome = await knowledge_service.search(
            workspace_id=workspace_id,
            query=query,
            limit=3,
            assistant_id=assistant_id,
        )
        overall_elapsed = (time.perf_counter() - overall_start) * 1000
        metrics.search_latencies_ms.append(overall_elapsed)
        metrics.categories.append(category)
        return [r.text for r in outcome.results]
    finally:
        knowledge_service._get_query_embedding_cached = original_embed
        knowledge_service.qdrant.query_points = original_qdrant_query


# ---------------------------------------------------------------------------
# Eval cases — 29 cases across 8 categories
# ---------------------------------------------------------------------------


def build_eval_cases() -> list[Case[RAGInput, RAGOutput, RAGMetadata]]:
    """Build the comprehensive eval case set."""
    return [
        # ── Category: factual (clean baseline) ─────────────────────────
        Case(
            name="factual_head_chef",
            inputs=RAGInput(
                query="Who is the head chef at «Золотой олень»?",
                category="factual",
            ),
            expected_output=RAGOutput(
                answer="Анна Бреннер took over as head chef in 2018.",
                retrieval_context=[],
            ),
            metadata=RAGMetadata(must_contain="Бреннер"),
        ),
        Case(
            name="factual_pork_knuckle_price",
            inputs=RAGInput(query="Сколько стоит свиная рулька?", category="factual"),
            expected_output=RAGOutput(answer="Свиная рулька стоит 1490 рублей.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="1490"),
        ),
        Case(
            name="factual_reservation_phone",
            inputs=RAGInput(query="What is the phone number for reservations?", category="factual"),
            expected_output=RAGOutput(answer="The reservation phone number is +7 495 555 0142.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="+7 495 555 0142"),
        ),
        Case(
            name="factual_saturday_hours",
            inputs=RAGInput(query="What are the opening hours on Saturday?", category="factual"),
            expected_output=RAGOutput(answer="Saturday: 11:30–23:00.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="23:00"),
        ),
        # ── Category: conversational (spoken/informal language) ────────
        Case(
            name="conv_pork_thing",
            inputs=RAGInput(
                query="hey so my friend told me you guys have this amazing pork thing on the menu how much is that",
                category="conversational",
            ),
            expected_output=RAGOutput(answer="The pork knuckle costs 1490 rubles.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="1490"),
        ),
        Case(
            name="conv_close_time",
            inputs=RAGInput(
                query="yeah so what time do you guys close on the weekend",
                category="conversational",
            ),
            expected_output=RAGOutput(
                answer="Friday and Saturday: 11:30–23:00. Sunday: 11:30–21:00.", retrieval_context=[]
            ),
            metadata=RAGMetadata(must_contain="23:00"),
        ),
        Case(
            name="conv_book_table",
            inputs=RAGInput(
                query="hi I wanted to see if I could maybe book a table for like this saturday night",
                category="conversational",
            ),
            expected_output=RAGOutput(answer="Phone: +7 495 555 0142 or online via OpenTable.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="reservation"),
        ),
        Case(
            name="conv_cheese_dumplings",
            inputs=RAGInput(
                query="do you have those cheese dumplings I keep hearing about and how much would that be",
                category="conversational",
            ),
            expected_output=RAGOutput(answer="Вареники с сыром cost 990 rubles.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="990"),
        ),
        # ── Category: STT artifacts (filler words, false starts) ──────
        Case(
            name="stt_filler_parking",
            inputs=RAGInput(
                query="uh yeah so like where do I park if I'm coming by car um is there a garage nearby",
                category="stt_artifacts",
            ),
            expected_output=RAGOutput(
                answer="Парковка на Тверской (Тверская улица 16), about 2 minutes on foot.", retrieval_context=[]
            ),
            metadata=RAGMetadata(must_contain="Тверская"),
        ),
        Case(
            name="stt_false_start_hours",
            inputs=RAGInput(
                query="what's the um I mean when are you actually open on like a tuesday",
                category="stt_artifacts",
            ),
            expected_output=RAGOutput(answer="Tuesday to Thursday: 11:30–22:00.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="22:00"),
        ),
        Case(
            name="stt_runon_private_room",
            inputs=RAGInput(
                query="so we're having this birthday party and I was wondering if you have like a room we could use for maybe thirty forty people or something",
                category="stt_artifacts",
            ),
            expected_output=RAGOutput(answer="Оленья комната seats up to 40 guests.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="40"),
        ),
        Case(
            name="stt_hesitation_beer",
            inputs=RAGInput(
                query="what kind of um what beers do you have on tap or like what do you serve",
                category="stt_artifacts",
            ),
            expected_output=RAGOutput(answer="We serve exclusively Жигулёвское beer.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="Жигулёвское"),
        ),
        # ── Category: Russian language ────────────────────────────────
        Case(
            name="ru_opening_hours",
            inputs=RAGInput(
                query="Во сколько вы открыты в субботу?",
                category="russian",
            ),
            expected_output=RAGOutput(answer="Пятница и суббота: 11:30–23:00.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="23:00"),
        ),
        Case(
            name="ru_pork_knuckle_price",
            inputs=RAGInput(
                query="Сколько у вас стоит свиная рулька?",
                category="russian",
            ),
            expected_output=RAGOutput(answer="Свиная рулька стоит 1490 рублей.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="1490"),
        ),
        Case(
            name="ru_reservation",
            inputs=RAGInput(
                query="Можно ли у вас забронировать столик? Как это сделать?",
                category="russian",
            ),
            expected_output=RAGOutput(
                answer="Телефон: +7 495 555 0142 или онлайн через OpenTable.", retrieval_context=[]
            ),
            metadata=RAGMetadata(must_contain="бронирован"),
        ),
        Case(
            name="ru_kids_menu",
            inputs=RAGInput(
                query="А есть ли у вас что-то для детей в меню?",
                category="russian",
            ),
            expected_output=RAGOutput(answer="Все детские блюда стоят 490 рублей.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="490"),
        ),
        # ── Category: vocabulary gap (caller terms ≠ doc terms) ───────
        Case(
            name="vocab_pork_knuckle",
            inputs=RAGInput(
                query="How much is the roasted pork knuckle?",
                category="vocab_gap",
            ),
            expected_output=RAGOutput(
                answer="The pork knuckle (свиная рулька) costs 1490 rubles.", retrieval_context=[]
            ),
            metadata=RAGMetadata(must_contain="1490"),
        ),
        Case(
            name="vocab_rewards_card",
            inputs=RAGInput(
                query="Do you have some kind of rewards card or loyalty points?",
                category="vocab_gap",
            ),
            expected_output=RAGOutput(
                answer="«Постоянный гость» card earns 1 point per 500 rubles.", retrieval_context=[]
            ),
            metadata=RAGMetadata(must_contain="Постоянный гость"),
        ),
        Case(
            name="vocab_subway",
            inputs=RAGInput(
                query="Is there a subway station close to the restaurant?",
                category="vocab_gap",
            ),
            expected_output=RAGOutput(answer="Accessible via metro station Пушкинская.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="Пушкинская"),
        ),
        Case(
            name="vocab_kids_meal",
            inputs=RAGInput(
                query="What do you have for kids to eat? Like a kids meal?",
                category="vocab_gap",
            ),
            expected_output=RAGOutput(answer="Children's dishes are 490 rubles each.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="490"),
        ),
        # ── Category: ambiguous/vague queries ─────────────────────────
        Case(
            name="ambig_expensive",
            inputs=RAGInput(
                query="Is it expensive there?",
                category="ambiguous",
            ),
            expected_output=RAGOutput(answer="Main courses range from 990 to 1790 rubles.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="руб"),
        ),
        Case(
            name="ambig_closed",
            inputs=RAGInput(
                query="Are you closed any day?",
                category="ambiguous",
            ),
            expected_output=RAGOutput(answer="Monday is the closed day.", retrieval_context=[]),
            metadata=RAGMetadata(must_contain="Monday"),
        ),
        Case(
            name="ambig_how_to_get_there",
            inputs=RAGInput(
                query="How do I get there?",
                category="ambiguous",
            ),
            expected_output=RAGOutput(
                answer="We are at Тверская улица 15, accessible via metro Пушкинская.", retrieval_context=[]
            ),
            metadata=RAGMetadata(must_contain="Тверская"),
        ),
        # ── Category: multi-part questions ────────────────────────────
        Case(
            name="multi_group_booking",
            inputs=RAGInput(
                query="I want to come on Saturday evening with 10 people is that possible and what's the cancellation policy",
                category="multi_part",
            ),
            expected_output=RAGOutput(
                answer="Groups of 8+ should call directly. Late cancellation fee is 1500 rubles/person for groups of 6+.",
                retrieval_context=[],
            ),
            metadata=RAGMetadata(must_contain="1500"),
        ),
        Case(
            name="multi_vegetarian_gluten",
            inputs=RAGInput(
                query="Do you have vegetarian options and can you do gluten free?",
                category="multi_part",
            ),
            expected_output=RAGOutput(
                answer="We offer vegetarian (В) and vegan (ВГ) options. Gluten-free alternatives available.",
                retrieval_context=[],
            ),
            metadata=RAGMetadata(must_contain="gluten"),
        ),
        Case(
            name="multi_private_event_cost",
            inputs=RAGInput(
                query="Can I book a private room for a company dinner and how much does it cost per person?",
                category="multi_part",
            ),
            expected_output=RAGOutput(
                answer="Оленья комната for up to 40 guests. Set menus from 2500 rubles/person (3 courses) to 4500 rubles/person (5 courses with wine).",
                retrieval_context=[],
            ),
            metadata=RAGMetadata(must_contain="2500"),
        ),
        # ── Category: negative (info NOT in KB) ──────────────────────
        Case(
            name="neg_wifi",
            inputs=RAGInput(
                query="Do you have Wi-Fi for customers?",
                category="negative",
            ),
            expected_output=RAGOutput(
                answer="I couldn't find specific information about Wi-Fi in the knowledge base.",
                retrieval_context=[],
            ),
            metadata=RAGMetadata(must_contain=None),
        ),
        Case(
            name="neg_credit_cards",
            inputs=RAGInput(
                query="What credit cards do you accept?",
                category="negative",
            ),
            expected_output=RAGOutput(
                answer="I couldn't find specific information about payment methods in the knowledge base.",
                retrieval_context=[],
            ),
            metadata=RAGMetadata(must_contain=None),
        ),
        Case(
            name="neg_wheelchair",
            inputs=RAGInput(
                query="Is the restaurant wheelchair accessible?",
                category="negative",
            ),
            expected_output=RAGOutput(
                answer="I couldn't find specific information about wheelchair accessibility in the knowledge base.",
                retrieval_context=[],
            ),
            metadata=RAGMetadata(must_contain=None),
        ),
    ]


# ---------------------------------------------------------------------------
# LLM judge evaluators
# ---------------------------------------------------------------------------


def build_judge_evaluators() -> tuple[LLMJudge, ...]:
    """Build LLM judge evaluators with deterministic temperature."""
    judge_settings = ModelSettings(temperature=0.0)

    return (
        LLMJudge(
            rubric=(
                "The answer uses ONLY information present in the retrieval_context field of the output. "
                "It does not introduce facts, numbers, or claims absent from the context. "
                "IMPORTANT: If retrieval_context is empty and the answer states it could not find the information, "
                "that is perfectly faithful — score 1.0. "
                "Penalize any hallucinated details not grounded in the context."
            ),
            include_input=True,
            model_settings=judge_settings,
            score={"evaluation_name": "faithfulness", "include_reason": True},
            assertion=False,
        ),
        LLMJudge(
            rubric=(
                "The answer directly and completely addresses the user's question. "
                "It is concise, relevant, and does not include irrelevant information. "
                "Compare against the expected_output for completeness. "
                "A partial answer that misses the key fact should score lower. "
                "An answer that correctly says it cannot find the information (when the expected answer "
                "exists) should score around 0.2 — it's honest but unhelpful."
            ),
            include_input=True,
            include_expected_output=True,
            model_settings=judge_settings,
            score={"evaluation_name": "relevancy", "include_reason": True},
            assertion=False,
        ),
        LLMJudge(
            rubric=(
                "The retrieval_context field of the output contains text chunks. "
                "Evaluate how relevant each chunk is to answering the question in the input. "
                "A high score means most or all chunks directly contribute useful information. "
                "Chunks that are unrelated or only tangentially related lower the score. "
                "If retrieval_context is empty, score 0.0 — no relevant context was retrieved."
            ),
            include_input=True,
            model_settings=judge_settings,
            score={"evaluation_name": "contextual_precision", "include_reason": True},
            assertion=False,
        ),
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


async def main(chat_model: str | None = None) -> None:
    if not os.environ.get("OPENAI_API_KEY"):
        print("OPENAI_API_KEY is not set")
        sys.exit(1)

    if not DOC_PATH.exists():
        print(f"Knowledge document not found: {DOC_PATH}")
        sys.exit(1)

    eval_model = chat_model or DEFAULT_CHAT_MODEL
    cases = build_eval_cases()

    print("RAG Quality Evaluation")
    print("=" * 60)

    judge_model = f"openai:{eval_model}"
    set_default_judge_model(judge_model)
    print(f"Chat / judge model:   {eval_model}")
    print(f"Embedding model:      {DEFAULT_EMBEDDING_MODEL}")
    print("Search strategy:      hybrid (dense + BM25 RRF)")
    print(f"Cases:                {len(cases)} across {len({c.inputs.category for c in cases})} categories")

    cats: dict[str, int] = {}
    for c in cases:
        cats[c.inputs.category] = cats.get(c.inputs.category, 0) + 1
    print(f"Categories:           {', '.join(f'{k}({v})' for k, v in sorted(cats.items()))}")

    print("\nSetting up knowledge environment...")
    env = await setup_knowledge_env()

    workspace_id = env["workspace_id"]
    assistant_id = env["assistant_id"]
    metrics = SearchMetrics()

    try:

        async def rag_task(inputs: RAGInput) -> RAGOutput:
            async with db_context() as db:
                knowledge_service = KnowledgeService(db)
                retrieval_context = await instrumented_search(
                    knowledge_service,
                    workspace_id,
                    inputs.query,
                    assistant_id,
                    metrics,
                    inputs.category,
                )
            answer = await generate_answer(inputs.query, retrieval_context, model=eval_model)
            return RAGOutput(answer=answer, retrieval_context=retrieval_context)

        dataset: Dataset[RAGInput, RAGOutput, RAGMetadata] = Dataset(
            cases=cases,
            evaluators=(
                RetrievalRecall(),
                ContextNotEmpty(),
                *build_judge_evaluators(),
            ),
        )

        report = await dataset.evaluate(rag_task, name="rag-eval")
        report.print()

        agg = report.averages()
        metrics.print_summary("rag-eval")

        # Check thresholds.
        print(f"\n{'─' * 60}")
        print("THRESHOLD CHECKS")
        print("─" * 60)
        all_passed = True
        if agg and agg.scores:
            for metric, threshold in THRESHOLDS.items():
                val = agg.scores.get(metric, 0)
                passed = val >= threshold
                status = "✔ PASS" if passed else "✘ FAIL"
                print(f"  {metric:<25} {val:.3f} >= {threshold:.2f}  {status}")
                if not passed:
                    all_passed = False

        if agg and agg.assertions is not None:
            assertion_passed = agg.assertions >= 1.0
            status = "✔ PASS" if assertion_passed else "✘ FAIL"
            print(f"  {'assertions':<25} {agg.assertions * 100:.0f}% >= 100%  {status}")
            if not assertion_passed:
                all_passed = False

        print(f"\n  Overall: {'✔ ALL PASSED' if all_passed else '✘ SOME FAILED'}")
        print("=" * 60)

    finally:
        await cleanup(env)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="RAG quality evaluation")
    parser.add_argument("--model", default=None, help=f"Chat/judge model (default: {DEFAULT_CHAT_MODEL})")
    _args = parser.parse_args()
    asyncio.run(main(chat_model=_args.model))
