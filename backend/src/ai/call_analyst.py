import asyncio
import json
import logging
import unicodedata
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace

import orjson
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError
from pydantic_ai.usage import RunUsage
from tenacity import AsyncRetrying, RetryCallState, retry_if_exception, stop_after_attempt, wait_fixed

from src.ai.agents.control_agent import SideActionEnum
from src.ai.agents.post_call_agent import (
    ConclusionKindEnum,
    ExtractedData,
    MoodPoint,
    PostCallAnalysis,
    build_post_call_prompt,
    post_call_agent,
)
from src.ai.grounding import said_in_one_turn
from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.telephony import CallOutcomeEnum, EndCallReasonEnum, MessageKindEnum, SentimentEnum, SpeakerEnum
from src.handlers.call_helpers.constants import LIMITS
from src.handlers.call_helpers.conversation_context import recorded_outcome
from src.handlers.call_helpers.messages import ACTION_SUMMARIES, MessageInput, is_meaningful_transcript
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PostCallResult:
    outcome: CallOutcomeEnum
    outcome_summary: str
    extracted_data: dict | None
    summary: str | None
    sentiment: SentimentEnum | None
    sentiment_score: float | None
    mood_curve: list[MoodPoint]
    usage: RunUsage | None


def _format_transcript(messages: list[MessageInput]) -> str:
    lines = []
    caller_turn = 0
    action = 0
    assistant_turn = 0
    for message in messages:
        if message.kind is MessageKindEnum.ACTION and message.speaker is SpeakerEnum.SYSTEM:
            if (receipt := recorded_outcome(message)) is not None:
                result = orjson.dumps(
                    {
                        "assistant": receipt.assistant_name,
                        "tool": receipt.tool_name,
                        "outcome": receipt.outcome,
                        "result": ACTION_SUMMARIES[receipt.outcome],
                    }
                ).decode()
                lines.append(f"Результат платформы #{action}: {result}")
                action += 1
            continue
        if message.kind is not MessageKindEnum.SPEECH:
            continue
        match message.speaker:
            case SpeakerEnum.CALLER:
                lines.append(f"Собеседник #{caller_turn}: {orjson.dumps(message.content).decode()}")
                caller_turn += 1
            case SpeakerEnum.ASSISTANT:
                qualifier = " (реплика прервана)" if message.interrupted else ""
                lines.append(f"Ассистент #{assistant_turn}{qualifier}: {orjson.dumps(message.content).decode()}")
                assistant_turn += 1
    return "\n".join(lines) if lines else "Разговор не зафиксирован."


def _get_conversation_messages(messages: list[MessageInput]) -> list[MessageInput]:
    return [
        m
        for m in messages
        if m.kind is MessageKindEnum.SPEECH and m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)
    ]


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
    return OUTCOME_BY_END_REASON[end_reason]


def _fallback_result(end_reason: EndCallReasonEnum | None) -> PostCallResult:
    outcome, summary = _classify_from_metadata(end_reason)
    return PostCallResult(
        outcome=outcome,
        outcome_summary=summary,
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


PHONE_ACTION_SUMMARIES = {
    SideActionEnum.SCHEDULE_CALLBACK: "Назначен перезвон",
    SideActionEnum.CANCEL_CALLBACK: "Назначенный перезвон отменён",
    SideActionEnum.OPT_OUT: "Будущие звонки запрещены",
}
NONFINAL_ACTION_OUTCOMES = {
    IntegrationOutcomeStatusEnum.ACCEPTED,
    IntegrationOutcomeStatusEnum.UNKNOWN,
    IntegrationOutcomeStatusEnum.READBACK_REQUIRED,
}
OUTCOME_SUMMARY_LIMIT = 280
REPORT_QUOTE_LIMIT = 500
NO_ACTION_CONFIRMATION = "Подтверждений выполнения нет"
REPORT_DETAIL_POINTER = "Подробности — в резюме"
REPORT_ACTION_SUMMARIES = {
    IntegrationOutcomeStatusEnum.READ: "Получены сведения",
    IntegrationOutcomeStatusEnum.CONFIRMED: "Внешнее действие выполнено",
    IntegrationOutcomeStatusEnum.ACCEPTED: "Заявка принята; выполнение не подтверждено",
    IntegrationOutcomeStatusEnum.DECLINED: "Действие не выполнено",
    IntegrationOutcomeStatusEnum.UNKNOWN: "Результат действия не подтверждён",
    IntegrationOutcomeStatusEnum.BLOCKED: "Запрос не отправлен",
    IntegrationOutcomeStatusEnum.READBACK_REQUIRED: "Запрос не отправлен; нужно подтвердить данные",
}


def _quote_event(
    turn_index: int | None,
    messages: list[MessageInput],
    speaker: SpeakerEnum,
) -> tuple[int, MessageInput] | None:
    if turn_index is None:
        return None
    turns = [
        (index, row)
        for index, row in enumerate(messages)
        if row.speaker is speaker and row.kind is MessageKindEnum.SPEECH
    ]
    if not 0 <= turn_index < len(turns):
        return None
    index, row = turns[turn_index]
    if not is_meaningful_transcript(row.content):
        return None
    return index, row


def _literal(text: str) -> str:
    if len(text) > REPORT_QUOTE_LIMIT:
        text = f"{text[:REPORT_QUOTE_LIMIT]}…"
    quoted = orjson.dumps(text).decode()
    return "".join(
        json.dumps(char, ensure_ascii=True)[1:-1]
        if unicodedata.category(char) == "Cf" or char in "\u2028\u2029"
        else char
        for char in quoted
    )


def reconcile_conclusions(
    analysis: PostCallAnalysis,
    messages: list[MessageInput],
    completed_actions: Mapping[SideActionEnum, str],
) -> tuple[CallOutcomeEnum, str, str]:
    events = []
    statement_groups: dict[int, list[tuple[int, str]]] = {}
    action_requests = []
    invalid = False
    unanswered_questions: set[tuple[int, str | None]] = set()
    answered_questions: set[tuple[int, str]] = set()
    reported_data_at = -1
    terminal_disposition_at = -1
    for conclusion in analysis.conclusions:
        request = _quote_event(conclusion.caller_turn, messages, SpeakerEnum.CALLER)
        if request is None:
            invalid = True
            continue
        if conclusion.caller_excerpt is not None and (
            not is_meaningful_transcript(conclusion.caller_excerpt)
            or request[1].content.count(conclusion.caller_excerpt) != 1
        ):
            invalid = True
            continue
        statements = statement_groups.setdefault(
            request[0],
            [(request[0], f"Собеседник: {_literal(request[1].content)}")],
        )
        events.append(statements[0])
        match conclusion.kind:
            case ConclusionKindEnum.INFORMATION:
                answer = _quote_event(conclusion.answer_turn, messages, SpeakerEnum.ASSISTANT)
                if answer is not None and answer[0] > request[0]:
                    label = "Ассистент (реплика прервана)" if answer[1].interrupted else "Ассистент ответил"
                    event = (answer[0], f"{label}: {_literal(answer[1].content)}")
                    if event not in statements:
                        statements.append(event)
                    events.append(event)
                    if conclusion.caller_excerpt is not None:
                        answered_questions.add((request[0], conclusion.caller_excerpt))
                else:
                    unanswered_questions.add((request[0], conclusion.caller_excerpt))
            case ConclusionKindEnum.CALLER_INFORMATION:
                reported_data_at = max(reported_data_at, request[0])
            case ConclusionKindEnum.ACTION:
                action_requests.append(request[0])
            case ConclusionKindEnum.SCHEDULE_CALLBACK | ConclusionKindEnum.CANCEL_CALLBACK | ConclusionKindEnum.OPT_OUT:
                if SideActionEnum(conclusion.kind.value) not in completed_actions:
                    action_requests.append(request[0])
            case ConclusionKindEnum.REFUSAL | ConclusionKindEnum.WITHDRAWN:
                terminal_disposition_at = max(terminal_disposition_at, request[0])
            case ConclusionKindEnum.CALLER_COMMITMENT:
                pass
            case _:
                raise ValueError(f"Unsupported post-call conclusion kind: {conclusion.kind}")
    if statement_groups:
        opening = next(
            (
                (index, row)
                for index, row in enumerate(messages)
                if row.speaker is SpeakerEnum.CALLER
                and row.kind is MessageKindEnum.SPEECH
                and is_meaningful_transcript(row.content)
            ),
            None,
        )
        if opening is not None and opening[0] not in statement_groups:
            event = (opening[0], f"Собеседник: {_literal(opening[1].content)}")
            statement_groups[opening[0]] = [event]
            events.append(event)
    results = []
    statuses = []
    for index, row in enumerate(messages):
        if row.speaker is SpeakerEnum.SYSTEM and row.kind is MessageKindEnum.ACTION:
            receipt = recorded_outcome(row)
            if receipt is not None:
                results.append(f"Действие {len(results) + 1}: {REPORT_ACTION_SUMMARIES[receipt.outcome].lower()}")
                events.append((index, results[-1]))
                statuses.append((index, receipt.outcome))
    phone_results = [PHONE_ACTION_SUMMARIES[action] for action in completed_actions]
    confirmed_progress = any(
        index > request and status is IntegrationOutcomeStatusEnum.CONFIRMED
        for request in action_requests
        for index, status in statuses
    )
    reported_data = reported_data_at > terminal_disposition_at
    outcome = analysis.outcome
    if outcome is CallOutcomeEnum.RESOLVED:
        if action_requests:
            progress = (
                reported_data
                or completed_actions
                or any(
                    index > request and status in {*NONFINAL_ACTION_OUTCOMES, IntegrationOutcomeStatusEnum.CONFIRMED}
                    for request in action_requests
                    for index, status in statuses
                )
            )
            outcome = CallOutcomeEnum.PARTIAL if progress else CallOutcomeEnum.UNRESOLVED
        elif unanswered_questions - answered_questions:
            outcome = CallOutcomeEnum.UNRESOLVED
    if outcome is CallOutcomeEnum.UNRESOLVED and (confirmed_progress or reported_data):
        outcome = CallOutcomeEnum.PARTIAL
    if (results or phone_results) and outcome is CallOutcomeEnum.NO_CONNECTION:
        outcome = CallOutcomeEnum.PARTIAL
    if SideActionEnum.SCHEDULE_CALLBACK in completed_actions and outcome in (
        CallOutcomeEnum.RESOLVED,
        CallOutcomeEnum.UNRESOLVED,
    ):
        outcome = CallOutcomeEnum.PARTIAL
    if outcome is CallOutcomeEnum.RESOLVED and any(
        status is IntegrationOutcomeStatusEnum.CONFIRMED for _, status in statuses
    ):
        outcome = CallOutcomeEnum.PARTIAL
    if outcome in (CallOutcomeEnum.RESOLVED, CallOutcomeEnum.UNRESOLVED) and any(
        status in (IntegrationOutcomeStatusEnum.ACCEPTED, IntegrationOutcomeStatusEnum.UNKNOWN)
        for _, status in statuses
    ):
        outcome = CallOutcomeEnum.PARTIAL
    caveats = (
        [NO_ACTION_CONFIRMATION]
        if not completed_actions
        and any(not any(index > request for index, _ in statuses) for request in action_requests)
        else []
    )
    summary = ". ".join([*(text for _, text in sorted(set(events))), *phone_results, *caveats]) or (
        "Итог не определён, подробности — в расшифровке"
    )
    if invalid or (
        not events
        and not phone_results
        and _get_conversation_messages(messages)
        and outcome not in (CallOutcomeEnum.NO_CONNECTION, CallOutcomeEnum.ERROR)
    ):
        outcome = CallOutcomeEnum.ANALYSIS_FAILED
    brief = summary
    if len(brief) > OUTCOME_SUMMARY_LIMIT:
        compact = [*phone_results]
        compact.extend(caveats)
        if statuses:
            counts = Counter(status for _, status in statuses)
            detail = ". ".join(f"{REPORT_ACTION_SUMMARIES[status]}: {count}" for status, count in counts.items())
            if len(". ".join([*compact, detail, REPORT_DETAIL_POINTER])) > OUTCOME_SUMMARY_LIMIT:
                detail = f"Результаты {len(statuses)} действий — в резюме"
                if any(status in NONFINAL_ACTION_OUTCOMES for _, status in statuses):
                    compact.append("Выполнение действий не подтверждено")
            compact.append(detail)
        selected = set()
        for _, statements in sorted(statement_groups.items()):
            proposed = selected.union(statements)
            detail = [text for _, text in sorted(proposed)]
            if len(". ".join([*compact, *detail, REPORT_DETAIL_POINTER])) <= OUTCOME_SUMMARY_LIMIT:
                selected = proposed
        brief = ". ".join([*compact, *(text for _, text in sorted(selected)), REPORT_DETAIL_POINTER])
    return outcome, summary, brief


async def analyze_post_call(
    messages: list[MessageInput],
    end_reason: EndCallReasonEnum | None,
    system_prompt: str,
    completed_actions: Mapping[SideActionEnum, str],
) -> PostCallResult:
    conversation = _get_conversation_messages(messages)
    if (
        not any(m.speaker is SpeakerEnum.CALLER and is_meaningful_transcript(m.content) for m in conversation)
        and not completed_actions
        and not any(
            m.speaker is SpeakerEnum.SYSTEM and m.kind is MessageKindEnum.ACTION and m.action_outcome is not None
            for m in messages
        )
    ):
        return _fallback_result(end_reason)

    analysis, usage = await _analyze_with_llm(messages, system_prompt, completed_actions)
    if analysis is None:
        return _unanalyzed_result(end_reason)
    outcome, summary, outcome_summary = reconcile_conclusions(analysis, messages, completed_actions)
    logger.info(
        f"Post-call analysis: outcome={outcome.value}, "
        f"sentiment={analysis.sentiment.value} ({analysis.sentiment_score:.2f})"
    )
    return PostCallResult(
        outcome=outcome,
        outcome_summary=outcome_summary,
        extracted_data=reconcile_extracted_data(analysis.extracted_data, conversation),
        summary=summary,
        sentiment=analysis.sentiment,
        sentiment_score=analysis.sentiment_score,
        mood_curve=reconcile_mood_curve(analysis.mood_curve, conversation),
        usage=usage,
    )


async def _analyze_with_llm(
    conversation: list[MessageInput],
    system_prompt: str,
    completed_actions: Mapping[SideActionEnum, str],
) -> tuple[PostCallAnalysis | None, RunUsage | None]:
    try:
        prompt = build_post_call_prompt(_format_transcript(conversation), utcnow(), system_prompt, completed_actions)
        async with asyncio.timeout(LIMITS.OUTCOME_TIMEOUT):
            async for attempt in AsyncRetrying(
                retry=retry_if_exception(_is_transient),
                stop=stop_after_attempt(ANALYSIS_MAX_ATTEMPTS),
                wait=wait_fixed(ANALYSIS_RETRY_DELAY_SECONDS),
                before_sleep=_log_retry,
                reraise=True,
            ):
                with attempt:
                    result = await post_call_agent.run(prompt)
        return result.output, result.usage
    except TimeoutError:
        logger.warning(f"Post-call analysis timed out after {LIMITS.OUTCOME_TIMEOUT}s")
        return None, None
    except Exception:
        logger.exception("Post-call analysis failed")
        return None, None
