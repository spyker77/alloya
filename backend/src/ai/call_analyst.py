import asyncio
import logging
from dataclasses import dataclass

from pydantic_ai.usage import RunUsage

from src.ai.agents.post_call_agent import MoodPoint, PostCallAnalysis, build_post_call_prompt, post_call_agent
from src.enums.telephony import CallOutcomeEnum, SentimentEnum, SpeakerEnum
from src.handlers.call_helpers.constants import LIMITS
from src.handlers.call_helpers.messages import MessageInput
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PostCallResult:
    outcome: CallOutcomeEnum
    outcome_summary: str
    confidence: float
    extracted_data: dict | None
    summary: str | None
    sentiment: SentimentEnum | None
    sentiment_score: float | None
    mood_curve: list[MoodPoint]
    usage: RunUsage | None  # None for the rule-based fallback (no LLM call)


def _format_transcript(messages: list[MessageInput]) -> str:
    lines = []
    for message in messages:
        match message.speaker:
            case SpeakerEnum.CALLER:
                lines.append(f"Собеседник: {message.content}")
            case SpeakerEnum.ASSISTANT:
                lines.append(f"Ассистент: {message.content}")
    return "\n".join(lines) if lines else "Разговор не зафиксирован."


def _get_conversation_messages(messages: list[MessageInput]) -> list[MessageInput]:
    return [m for m in messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]


def _classify_from_metadata(end_reason: str | None) -> tuple[CallOutcomeEnum, str]:
    if end_reason:
        end_reason_lower = end_reason.lower()
        if "busy" in end_reason_lower:
            return CallOutcomeEnum.NO_CONNECTION, "Занято"
        if "timeout" in end_reason_lower or "silence" in end_reason_lower:
            return CallOutcomeEnum.ERROR, "Звонок прерван по таймауту"
        if "error" in end_reason_lower:
            return CallOutcomeEnum.ERROR, "Техническая ошибка"

    return CallOutcomeEnum.NO_CONNECTION, "Абонент не ответил"


def _fallback_result(end_reason: str | None) -> PostCallResult:
    outcome, summary = _classify_from_metadata(end_reason)
    return PostCallResult(
        outcome=outcome,
        outcome_summary=summary,
        confidence=1.0,
        extracted_data=None,
        summary=None,
        sentiment=None,
        sentiment_score=None,
        mood_curve=[],
        usage=None,
    )


async def analyze_post_call(messages: list[MessageInput], end_reason: str | None, system_prompt: str) -> PostCallResult:
    conversation = _get_conversation_messages(messages)
    if len(conversation) < 2:
        return _fallback_result(end_reason)

    analysis, usage = await _analyze_with_llm(conversation, system_prompt)
    if analysis is None:
        return _fallback_result(end_reason)
    return PostCallResult(
        outcome=analysis.outcome,
        outcome_summary=analysis.outcome_summary,
        confidence=analysis.confidence,
        extracted_data=analysis.extracted_data,
        summary=analysis.summary,
        sentiment=analysis.sentiment,
        sentiment_score=analysis.sentiment_score,
        mood_curve=analysis.mood_curve,
        usage=usage,
    )


async def _analyze_with_llm(
    conversation: list[MessageInput],
    system_prompt: str,
) -> tuple[PostCallAnalysis | None, RunUsage | None]:
    try:
        prompt = build_post_call_prompt(_format_transcript(conversation), utcnow(), system_prompt)
        async with asyncio.timeout(LIMITS.OUTCOME_TIMEOUT):
            result = await post_call_agent.run(prompt)
        analysis = result.output
        logger.info(
            f"Post-call analysis: outcome={analysis.outcome.value} (confidence={analysis.confidence:.2f}), "
            f"sentiment={analysis.sentiment.value} ({analysis.sentiment_score:.2f}) — {analysis.outcome_summary}"
        )
        return analysis, result.usage
    except TimeoutError:
        logger.warning(f"Post-call analysis timed out after {LIMITS.OUTCOME_TIMEOUT}s")
        return None, None
    except Exception:
        logger.exception("Post-call analysis failed")
        return None, None
