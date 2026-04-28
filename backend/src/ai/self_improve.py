import asyncio
import logging

from pydantic_ai.usage import RunUsage

from src.ai.agents.reflection_agent import (
    MAX_ACTIVE_GUIDELINES,  # noqa: F401 — re-exported for task module convenience
    ReflectionDeps,
    ReflectionResult,
    reflection_agent,
)
from src.enums.assistant import AgentRoleEnum
from src.enums.telephony import CallOutcomeEnum, SentimentEnum

logger = logging.getLogger(__name__)

REFLECTION_TIMEOUT = 30.0
REFLECTION_LOCK_TTL = 60  # seconds — Redis lock so two concurrent calls don't reflect in parallel

# Reflect on RESOLVED calls when the caller was unhappy despite meeting the goal.
_NEGATIVE_SENTIMENT_SCORE_THRESHOLD = -0.3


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
        return sentiment_score is not None and sentiment_score < _NEGATIVE_SENTIMENT_SCORE_THRESHOLD
    return True


def normalize_guideline(text: str) -> str:
    return text.strip().rstrip(".").lower()


def build_enhanced_prompt(base_prompt: str, active_guidelines: list[str]) -> str:
    if not active_guidelines:
        return base_prompt
    lines = "\n".join(f"- {g}" for g in active_guidelines)
    # Russian heading to avoid mid-prompt language switching (see prompt_assembler.py).
    return f"{base_prompt}\n\n## Усвоенные рекомендации\n\n{lines}"


async def run_reflection(
    *,
    role: AgentRoleEnum,
    role_name: str,
    transcript: str,
    outcome: CallOutcomeEnum,
    outcome_summary: str | None,
    sentiment: SentimentEnum | None,
    sentiment_score: float | None,
    existing_guidelines: list[str],
) -> tuple[ReflectionResult | None, RunUsage | None]:
    deps = ReflectionDeps(
        role=role,
        role_name=role_name,
        outcome=outcome,
        outcome_summary=outcome_summary,
        sentiment=sentiment,
        sentiment_score=sentiment_score,
        existing_guidelines=existing_guidelines,
    )
    try:
        result = await asyncio.wait_for(
            reflection_agent.run(f"Проанализируй расшифровку этого звонка:\n\n{transcript}", deps=deps),
            timeout=REFLECTION_TIMEOUT,
        )
    except TimeoutError:
        logger.warning(f"Reflection timed out after {REFLECTION_TIMEOUT}s")
        return None, None
    except Exception:
        logger.exception("Reflection agent failed")
        return None, None

    return result.output, result.usage()
