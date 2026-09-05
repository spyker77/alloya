import asyncio
import logging
from dataclasses import dataclass
from uuid import UUID

from pydantic_ai.usage import RunUsage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.ai.agents.dedup_agent import DedupDeps, dedup_agent
from src.ai.agents.reflection_agent import (
    MAX_ACTIVE_GUIDELINES,  # noqa: F401 — re-exported for task module convenience
    Guideline,
    ReflectionDeps,
    ReflectionResult,
    reflection_agent,
)
from src.enums.assistant import AgentRoleEnum, AssistantGuidelineStatusEnum
from src.enums.telephony import CallOutcomeEnum, SentimentEnum
from src.models.assistant_guideline import AssistantGuideline

logger = logging.getLogger(__name__)

REFLECTION_TIMEOUT = 30.0
DEDUP_TIMEOUT = 15.0
REFLECTION_LOCK_TTL = 60

NEGATIVE_SENTIMENT_SCORE_THRESHOLD = -0.3


@dataclass(frozen=True)
class ReflectionRunResult:
    output: ReflectionResult
    reflection_usage: RunUsage | None
    dedup_usage: RunUsage | None


def should_reflect(
    outcome: CallOutcomeEnum | None,
    sentiment: SentimentEnum | None,
    sentiment_score: float | None,
    message_count: int,
) -> bool:
    if message_count < 2:
        return False
    if outcome in (CallOutcomeEnum.NO_CONNECTION, CallOutcomeEnum.ERROR):
        return False
    if outcome == CallOutcomeEnum.RESOLVED:
        if sentiment == SentimentEnum.NEGATIVE:
            return True
        return sentiment_score is not None and sentiment_score < NEGATIVE_SENTIMENT_SCORE_THRESHOLD
    return True


def normalize_guideline(text: str) -> str:
    return text.strip().rstrip(".").lower()


def build_enhanced_prompt(base_prompt: str, active_guidelines: list[str]) -> str:
    if not active_guidelines:
        return base_prompt
    lines = "\n".join(f"- {g}" for g in active_guidelines)
    return f"{base_prompt}\n\n## Усвоенные рекомендации\n\n{lines}"


async def rebuilt_enhanced_prompt(db: AsyncSession, assistant_id: UUID, system_prompt: str | None) -> str | None:
    if not system_prompt:
        return None
    active = await db.execute(
        select(AssistantGuideline)
        .where(
            AssistantGuideline.assistant_id == assistant_id,
            AssistantGuideline.status == AssistantGuidelineStatusEnum.ACTIVE,
        )
        .order_by(AssistantGuideline.created_at)
    )
    guidelines = [row.guideline for row in active.scalars().all()]
    return build_enhanced_prompt(system_prompt, guidelines) if guidelines else None


async def _is_semantic_duplicate(candidate: Guideline, existing_guidelines: list[str]) -> tuple[bool, RunUsage | None]:
    deps = DedupDeps(existing_guidelines=existing_guidelines)
    try:
        async with asyncio.timeout(DEDUP_TIMEOUT):
            result = await dedup_agent.run(f"Рекомендация-кандидат:\n\n{candidate.guideline}", deps=deps)
    except TimeoutError:
        logger.warning(f"Dedup check timed out after {DEDUP_TIMEOUT}s — keeping candidate")
        return False, None
    except Exception:
        logger.exception("Dedup agent failed — keeping candidate")
        return False, None

    verdict = result.output
    if verdict.duplicate_of is not None:
        logger.info(
            f"Dedup dropped {candidate.guideline!r} — duplicates existing #{verdict.duplicate_of}: {verdict.reasoning}"
        )
    return verdict.duplicate_of is not None, result.usage


async def filter_semantic_duplicates(
    guidelines: list[Guideline],
    existing_guidelines: list[str],
) -> tuple[list[Guideline], RunUsage | None]:
    if not guidelines or not existing_guidelines:
        return guidelines, None

    verdicts = await asyncio.gather(*(_is_semantic_duplicate(g, existing_guidelines) for g in guidelines))

    kept: list[Guideline] = []
    total_usage: RunUsage | None = None
    for guideline, (is_dup, usage) in zip(guidelines, verdicts, strict=True):
        if usage is not None:
            total_usage = usage if total_usage is None else total_usage + usage
        if not is_dup:
            kept.append(guideline)
    return kept, total_usage


async def run_reflection(
    role: AgentRoleEnum,
    role_name: str,
    transcript: str,
    outcome: CallOutcomeEnum,
    outcome_summary: str | None,
    sentiment: SentimentEnum | None,
    sentiment_score: float | None,
    existing_guidelines: list[str],
    knowledge: str,
) -> ReflectionRunResult | None:
    def _deps(kb: str) -> ReflectionDeps:
        return ReflectionDeps(
            role=role,
            role_name=role_name,
            outcome=outcome,
            outcome_summary=outcome_summary,
            sentiment=sentiment,
            sentiment_score=sentiment_score,
            existing_guidelines=existing_guidelines,
            knowledge=kb,
        )

    async def _pass(kb: str):
        try:
            async with asyncio.timeout(REFLECTION_TIMEOUT):
                return await reflection_agent.run(
                    f"Проанализируй расшифровку этого звонка:\n\n{transcript}",
                    deps=_deps(kb),
                )
        except TimeoutError:
            logger.warning(f"Reflection timed out after {REFLECTION_TIMEOUT}s")
            return None
        except Exception:
            logger.exception("Reflection agent failed")
            return None

    gate = await _pass("")
    if gate is None:
        return None

    result = gate
    usage = gate.usage
    if knowledge.strip() and gate.output.guidelines:
        grounded = await _pass(knowledge)
        if grounded is not None and grounded.output.guidelines:
            result = grounded
            usage = gate.usage + grounded.usage if gate.usage and grounded.usage else (grounded.usage or gate.usage)

    filtered, dedup_usage = await filter_semantic_duplicates(result.output.guidelines, existing_guidelines)

    return ReflectionRunResult(
        output=ReflectionResult(lapse=result.output.lapse, guidelines=filtered),
        reflection_usage=usage,
        dedup_usage=dedup_usage,
    )
