import asyncio
import logging
from dataclasses import dataclass

import orjson
from pydantic_ai.usage import RunUsage

from src.ai.agents.dedup_agent import DedupDeps, dedup_agent
from src.ai.agents.reflection_agent import (
    MAX_ACTIVE_GUIDELINES,  # noqa: F401 — re-exported for task module convenience
    ExcerptTurn,
    Guideline,
    ReflectionDeps,
    ReflectionResult,
    reflection_agent,
)
from src.enums.assistant import AgentRoleEnum
from src.enums.telephony import CallOutcomeEnum, SentimentEnum

logger = logging.getLogger(__name__)

REFLECTION_TIMEOUT = 30.0
DEDUP_TIMEOUT = 15.0
KNOWLEDGE_TIMEOUT = 30.0
REFLECTION_LOCK_TTL = 120

NEGATIVE_SENTIMENT_SCORE_THRESHOLD = -0.3


@dataclass(frozen=True)
class ReflectionRunResult:
    output: ReflectionResult | None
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
    if outcome in (CallOutcomeEnum.NO_CONNECTION, CallOutcomeEnum.ERROR, CallOutcomeEnum.ANALYSIS_FAILED):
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


def reconcile_duplicate_index(duplicate_of: int | None, existing_guidelines: list[str]) -> int | None:
    return duplicate_of if duplicate_of is not None and 1 <= duplicate_of <= len(existing_guidelines) else None


async def _is_semantic_duplicate(candidate: Guideline, existing_guidelines: list[str]) -> tuple[bool, RunUsage | None]:
    deps = DedupDeps(existing_guidelines=existing_guidelines)
    usage = RunUsage()
    try:
        async with asyncio.timeout(DEDUP_TIMEOUT):
            result = await dedup_agent.run(f"Рекомендация-кандидат:\n\n{candidate.guideline}", deps=deps, usage=usage)
    except TimeoutError:
        logger.warning(f"Dedup check timed out after {DEDUP_TIMEOUT}s — keeping candidate")
        return False, usage if usage.requests else None
    except Exception:
        logger.exception("Dedup agent failed — keeping candidate")
        return False, usage if usage.requests else None

    verdict = result.output
    duplicate_of = reconcile_duplicate_index(verdict.duplicate_of, existing_guidelines)
    if duplicate_of is not None:
        logger.info(f"Dedup dropped {candidate.guideline!r} — duplicates existing #{duplicate_of}: {verdict.reasoning}")
    return duplicate_of is not None, result.usage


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
    transcript: list[ExcerptTurn],
    outcome: CallOutcomeEnum,
    outcome_summary: str | None,
    sentiment: SentimentEnum | None,
    sentiment_score: float | None,
    existing_guidelines: list[str],
    knowledge: str,
    policy: str | None,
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
            policy=policy,
            transcript=transcript,
        )

    async def _pass(kb: str):
        try:
            async with asyncio.timeout(REFLECTION_TIMEOUT):
                return await reflection_agent.run(
                    "Проанализируй расшифровку этого звонка (JSON, номера реплик начинаются с 1):\n\n"
                    + orjson.dumps(
                        [{"turn": index, **turn.model_dump(mode="json")} for index, turn in enumerate(transcript, 1)]
                    ).decode(),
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
        if grounded is None:
            return ReflectionRunResult(output=None, reflection_usage=usage, dedup_usage=None)
        result = grounded
        usage = gate.usage + grounded.usage if gate.usage and grounded.usage else (grounded.usage or gate.usage)

    filtered, dedup_usage = await filter_semantic_duplicates(result.output.guidelines, existing_guidelines)

    return ReflectionRunResult(
        output=ReflectionResult(lapse_turn=result.output.lapse_turn, guidelines=filtered),
        reflection_usage=usage,
        dedup_usage=dedup_usage,
    )
