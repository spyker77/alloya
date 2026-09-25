import asyncio
import logging
from dataclasses import dataclass, replace

from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError
from pydantic_ai.usage import RunUsage
from tenacity import AsyncRetrying, RetryCallState, retry_if_exception, stop_after_attempt, wait_fixed

from src.ai.agents.post_call_agent import (
    ExtractedData,
    MoodPoint,
    PostCallAnalysis,
    build_post_call_prompt,
    post_call_agent,
)
from src.ai.grounding import said_in_one_turn
from src.enums.telephony import CallOutcomeEnum, EndCallReasonEnum, SentimentEnum, SpeakerEnum
from src.handlers.call_helpers.constants import LIMITS
from src.handlers.call_helpers.messages import MessageInput, speech_text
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
    usage: RunUsage | None


def _format_transcript(messages: list[MessageInput]) -> str:
    lines = []
    caller_turn = 0
    for message in messages:
        match message.speaker:
            case SpeakerEnum.CALLER:
                lines.append(f"Собеседник #{caller_turn}: {message.content}")
                caller_turn += 1
            case SpeakerEnum.ASSISTANT:
                lines.append(f"Ассистент: {speech_text(message.content, message.interrupted)}")
    return "\n".join(lines) if lines else "Разговор не зафиксирован."


def _get_conversation_messages(messages: list[MessageInput]) -> list[MessageInput]:
    return [m for m in messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]


OUTCOME_BY_END_REASON: dict[EndCallReasonEnum, tuple[CallOutcomeEnum, str]] = {
    EndCallReasonEnum.BUSY: (CallOutcomeEnum.NO_CONNECTION, "Занято"),
    EndCallReasonEnum.NO_ANSWER: (CallOutcomeEnum.NO_CONNECTION, "Абонент не ответил"),
    EndCallReasonEnum.SILENCE_TIMEOUT: (CallOutcomeEnum.ERROR, "Звонок прерван по таймауту"),
    EndCallReasonEnum.HEARTBEAT_TIMEOUT: (CallOutcomeEnum.ERROR, "Звонок прерван по таймауту"),
    EndCallReasonEnum.ERROR: (CallOutcomeEnum.ERROR, "Техническая ошибка"),
    EndCallReasonEnum.MEDIA_LOST: (CallOutcomeEnum.ERROR, "Связь прервалась"),
    EndCallReasonEnum.USER_HANGUP: (CallOutcomeEnum.NO_CONNECTION, "Абонент не ответил"),
    EndCallReasonEnum.ASSISTANT_HANGUP: (CallOutcomeEnum.NO_CONNECTION, "Абонент не ответил"),
    EndCallReasonEnum.ASSISTANT_REQUEST: (CallOutcomeEnum.NO_CONNECTION, "Абонент не ответил"),
    EndCallReasonEnum.MAX_DURATION_REACHED: (CallOutcomeEnum.NO_CONNECTION, "Абонент не ответил"),
    EndCallReasonEnum.UNKNOWN: (CallOutcomeEnum.NO_CONNECTION, "Абонент не ответил"),
}
NO_METADATA_OUTCOME = (CallOutcomeEnum.NO_CONNECTION, "Абонент не ответил")
ANALYSIS_FAILED_SUMMARY = "Разговор состоялся, итог определить не удалось"
ANALYSIS_MAX_ATTEMPTS = 3
ANALYSIS_RETRY_DELAY_SECONDS = 1.0


def _classify_from_metadata(end_reason: EndCallReasonEnum | None) -> tuple[CallOutcomeEnum, str]:
    if end_reason is None:
        return NO_METADATA_OUTCOME
    return OUTCOME_BY_END_REASON.get(end_reason, NO_METADATA_OUTCOME)


def _fallback_result(end_reason: EndCallReasonEnum | None) -> PostCallResult:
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


def _unanalyzed_result(end_reason: EndCallReasonEnum | None) -> PostCallResult:
    fallback = _fallback_result(end_reason)
    if fallback.outcome is CallOutcomeEnum.ERROR:
        return fallback
    return replace(fallback, outcome=CallOutcomeEnum.ANALYSIS_FAILED, outcome_summary=ANALYSIS_FAILED_SUMMARY)


def _is_transient(error: BaseException) -> bool:
    if isinstance(error, ModelHTTPError):
        return error.status_code == 429 or error.status_code >= 500
    return isinstance(error, ModelAPIError | TimeoutError)


def _log_retry(state: RetryCallState) -> None:
    error = state.outcome.exception() if state.outcome else None
    logger.warning(f"Post-call analysis attempt {state.attempt_number} failed ({error!r}); retrying")


def reconcile_mood_curve(curve: list[MoodPoint], conversation: list[MessageInput]) -> list[MoodPoint]:
    caller_turns = sum(1 for m in conversation if m.speaker is SpeakerEnum.CALLER)
    kept: dict[int, MoodPoint] = {}
    for point in curve:
        if 0 <= point.caller_turn_index < caller_turns and point.caller_turn_index not in kept:
            kept[point.caller_turn_index] = point
    if len(kept) != len(curve):
        logger.warning(
            f"Post-call mood curve claimed {len(curve)} point(s) over {caller_turns} caller turn(s); "
            f"{len(kept)} survived reconciliation"
        )
    return [kept[index] for index in sorted(kept)]


def reconcile_extracted_data(extracted: ExtractedData | None, conversation: list[MessageInput]) -> dict | None:
    if extracted is None:
        return None
    spoken = [m.content for m in conversation]
    grounded = {}
    for name, value in extracted.model_dump(exclude_none=True).items():
        if said_in_one_turn(value, spoken):
            grounded[name] = value
        else:
            logger.warning(f"Post-call extracted {name}={value!r}, which nobody said — dropping it")
    return grounded or None


async def analyze_post_call(
    messages: list[MessageInput],
    end_reason: EndCallReasonEnum | None,
    system_prompt: str,
) -> PostCallResult:
    conversation = _get_conversation_messages(messages)
    if len(conversation) < 2:
        return _fallback_result(end_reason)

    analysis, usage = await _analyze_with_llm(conversation, system_prompt)
    if analysis is None:
        return _unanalyzed_result(end_reason)
    return PostCallResult(
        outcome=analysis.outcome,
        outcome_summary=analysis.outcome_summary,
        confidence=analysis.confidence,
        extracted_data=reconcile_extracted_data(analysis.extracted_data, conversation),
        summary=analysis.summary,
        sentiment=analysis.sentiment,
        sentiment_score=analysis.sentiment_score,
        mood_curve=reconcile_mood_curve(analysis.mood_curve, conversation),
        usage=usage,
    )


async def _analyze_with_llm(
    conversation: list[MessageInput],
    system_prompt: str,
) -> tuple[PostCallAnalysis | None, RunUsage | None]:
    try:
        prompt = build_post_call_prompt(_format_transcript(conversation), utcnow(), system_prompt)
        async for attempt in AsyncRetrying(
            retry=retry_if_exception(_is_transient),
            stop=stop_after_attempt(ANALYSIS_MAX_ATTEMPTS),
            wait=wait_fixed(ANALYSIS_RETRY_DELAY_SECONDS),
            before_sleep=_log_retry,
            reraise=True,
        ):
            with attempt:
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
