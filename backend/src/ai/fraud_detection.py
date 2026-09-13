import asyncio
import logging
from dataclasses import dataclass

from pydantic_ai.usage import RunUsage

from src.ai.agents.fraud_agent import FraudResult, fraud_agent
from src.ai.grounding import said_in_one_turn
from src.enums.fraud import FraudRiskLevelEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput, speech_text

logger = logging.getLogger(__name__)

FRAUD_TIMEOUT = 30.0
SHORT_CALL_SECONDS = 8
HIGH_VELOCITY_PER_HOUR = 60


@dataclass(frozen=True)
class FraudClassification:
    result: FraudResult
    usage: RunUsage


@dataclass(frozen=True)
class FraudDecision:
    flagged: bool
    reasons: list[str]


def _conversation(messages: list[MessageInput]) -> list[MessageInput]:
    return [m for m in messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]


def grounded_quote(quote: str, conversation: list[MessageInput]) -> str:
    spoken = [m.content for m in conversation if m.speaker is SpeakerEnum.ASSISTANT]
    if said_in_one_turn(quote, spoken):
        return quote
    logger.warning(f"Fraud evidence quote is in no assistant turn, dropping it: {quote!r}")
    return ""


def _format_transcript(conversation: list[MessageInput]) -> str:
    lines = [
        f"{'Собеседник' if m.speaker == SpeakerEnum.CALLER else 'Ассистент'}: {speech_text(m.content, m.interrupted)}"
        for m in conversation
    ]
    return "\n".join(lines)


async def classify_fraud(messages: list[MessageInput]) -> FraudClassification | None:
    conversation = _conversation(messages)
    if len(conversation) < 2:
        return None
    try:
        transcript = _format_transcript(conversation)
        async with asyncio.timeout(FRAUD_TIMEOUT):
            result = await fraud_agent.run(
                "Оцени этот звонок на признаки мошенничества или злоупотребления.\n\n"
                f"<расшифровка>\n{transcript}\n</расшифровка>"
            )
        logger.info(f"Fraud classification: {result.output.risk_level.value} (score={result.output.risk_score:.2f})")
        verdict = result.output.model_copy(
            update={
                "evidence_quote": grounded_quote(
                    result.output.evidence_quote,
                    conversation,
                )
            }
        )
        return FraudClassification(result=verdict, usage=result.usage)
    except TimeoutError:
        logger.warning(f"Fraud classification timed out after {FRAUD_TIMEOUT}s")
        return None
    except Exception:
        logger.exception("Failed to classify fraud risk")
        return None


def metadata_signals(duration: int | None, calls_last_hour: int) -> list[str]:
    signals = []
    if duration is not None and 0 < duration <= SHORT_CALL_SECONDS:
        signals.append("short_call")
    if calls_last_hour >= HIGH_VELOCITY_PER_HOUR:
        signals.append("high_velocity")
    return signals


def decide(result: FraudResult | None, signals: list[str]) -> FraudDecision:
    if result is None:
        return FraudDecision(flagged=False, reasons=list(signals))
    reasons = list(dict.fromkeys([c.value for c in result.categories] + signals))
    flagged = result.risk_level == FraudRiskLevelEnum.HIGH or (
        result.risk_level == FraudRiskLevelEnum.MEDIUM and bool(signals)
    )
    return FraudDecision(flagged=flagged, reasons=reasons)
