import asyncio
import logging
from dataclasses import dataclass

from pydantic_ai.usage import RunUsage

from src.ai.agents.outcome_agent import OutcomeDeps, OutcomeResult, outcome_agent
from src.ai.agents.sentiment_agent import SentimentResult, sentiment_agent
from src.enums.telephony import CallOutcomeEnum, SpeakerEnum
from src.handlers.call_helpers.constants import ANALYSIS
from src.handlers.call_helpers.messages import MessageInput
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

SENTIMENT_TIMEOUT = 30.0


@dataclass(frozen=True)
class ClassificationResult:
    outcome: OutcomeResult
    usage: RunUsage | None  # None for rule-based path (no LLM call)


@dataclass(frozen=True)
class SentimentAnalysisResult:
    result: SentimentResult
    usage: RunUsage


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


def _classify_from_metadata(answered_by: str | None, end_reason: str | None) -> tuple[CallOutcomeEnum, str]:
    # Summary is a short Russian phrase for call-list display.
    if answered_by:
        answered_by_lower = answered_by.lower()
        if "machine" in answered_by_lower or "voicemail" in answered_by_lower:
            return CallOutcomeEnum.NO_CONNECTION, "Автоответчик"
        if "fax" in answered_by_lower:
            return CallOutcomeEnum.NO_CONNECTION, "Факс или недействительный номер"

    if end_reason:
        end_reason_lower = end_reason.lower()
        if "voicemail" in end_reason_lower:
            return CallOutcomeEnum.NO_CONNECTION, "Автоответчик"
        if "timeout" in end_reason_lower or "silence" in end_reason_lower:
            return CallOutcomeEnum.ERROR, "Звонок прерван по таймауту"
        if "error" in end_reason_lower:
            return CallOutcomeEnum.ERROR, "Техническая ошибка"

    return CallOutcomeEnum.NO_CONNECTION, "Абонент не ответил"


async def classify_call_outcome(
    messages: list[MessageInput],
    answered_by: str | None,
    end_reason: str | None,
    system_prompt: str,
) -> ClassificationResult | None:
    # LLM path with ≥2 conversation messages, rule-based metadata fallback otherwise.
    conversation = _get_conversation_messages(messages)

    if len(conversation) >= 2:
        result = await _classify_with_llm(conversation, system_prompt)
        if result:
            return result

    outcome, summary = _classify_from_metadata(answered_by, end_reason)
    return ClassificationResult(
        outcome=OutcomeResult(
            outcome=outcome,
            summary=summary,
            confidence=1.0,
            extracted_data=None,
        ),
        usage=None,
    )


async def _classify_with_llm(conversation: list[MessageInput], system_prompt: str) -> ClassificationResult | None:
    try:
        transcript = _format_transcript(conversation)
        deps = OutcomeDeps(current_time=utcnow(), system_prompt=system_prompt)
        async with asyncio.timeout(ANALYSIS.OUTCOME_TIMEOUT):
            result = await outcome_agent.run(f"Классифицируй итог этого звонка:\n\n{transcript}", deps=deps)
        logger.info(
            f"LLM outcome classification: {result.output.outcome.value} "
            f"(confidence={result.output.confidence:.2f}) — {result.output.summary}"
        )
        return ClassificationResult(outcome=result.output, usage=result.usage())
    except TimeoutError:
        logger.warning(f"Outcome classification timed out after {ANALYSIS.OUTCOME_TIMEOUT}s")
        return None
    except Exception:
        logger.exception("Failed to classify outcome with LLM")
        return None


async def analyze_sentiment(messages: list[MessageInput]) -> SentimentAnalysisResult | None:
    conversation = _get_conversation_messages(messages)
    if len(conversation) < 2:
        return None

    try:
        transcript = _format_transcript(conversation)
        async with asyncio.timeout(SENTIMENT_TIMEOUT):
            result = await sentiment_agent.run(f"Проанализируй тональность этого звонка:\n\n{transcript}")
        logger.info(f"Sentiment analysis: {result.output.sentiment.value}, score={result.output.sentiment_score:.2f}")
        return SentimentAnalysisResult(result=result.output, usage=result.usage())
    except TimeoutError:
        logger.warning(f"Sentiment analysis timed out after {SENTIMENT_TIMEOUT}s")
        return None
    except Exception:
        logger.exception("Failed to analyze sentiment")
        return None
