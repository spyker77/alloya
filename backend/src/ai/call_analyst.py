import asyncio
import logging
import re
from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from zoneinfo import ZoneInfo

import orjson
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError
from pydantic_ai.usage import RunUsage
from tenacity import AsyncRetrying, RetryCallState, retry_if_exception, stop_after_attempt, wait_fixed

from src.ai.agents.post_call_agent import (
    CALLER_EXCERPT_MAX_CHARS,
    NARRATED_GOALS,
    PHONE_ACTION_SUMMARIES,
    AgreedCallbackTerms,
    CallConclusion,
    ConclusionKindEnum,
    MoodPoint,
    NoConnectionReasonEnum,
    PostCallAnalysis,
    build_post_call_prompt,
    post_call_agent,
)
from src.ai.grounding import said_in_one_turn
from src.config import CONFIG
from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.telephony import (
    CallOutcomeEnum,
    EndCallReasonEnum,
    MessageKindEnum,
    SentimentEnum,
    SideActionEnum,
    SpeakerEnum,
)
from src.handlers.call_helpers.constants import LIMITS
from src.handlers.call_helpers.conversation_context import recorded_outcome
from src.handlers.call_helpers.messages import ACTION_SUMMARIES, MessageInput, is_meaningful_transcript
from src.handlers.call_helpers.readback import SENTENCE_BREAK, CallbackTerms, ends_with_confirmation_question
from src.utils.phone import normalize_to_e164
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

ANSWER_SPEAKERS = (SpeakerEnum.ASSISTANT, SpeakerEnum.OPERATOR)
ANSWER_SPEAKER_LABELS = {
    SpeakerEnum.ASSISTANT: "Ассистент",
    SpeakerEnum.OPERATOR: "Человек",
}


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
    answer_turn = 0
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
            case SpeakerEnum.ASSISTANT | SpeakerEnum.OPERATOR:
                label = ANSWER_SPEAKER_LABELS[message.speaker]
                qualifier = " (реплика прервана)" if message.interrupted else ""
                lines.append(f"{label} #{answer_turn}{qualifier}: {orjson.dumps(message.content).decode()}")
                answer_turn += 1
    return "\n".join(lines) if lines else "Разговор не зафиксирован."


def _get_conversation_messages(messages: list[MessageInput]) -> list[MessageInput]:
    return [
        m for m in messages if m.kind is MessageKindEnum.SPEECH and m.speaker in (SpeakerEnum.CALLER, *ANSWER_SPEAKERS)
    ]


OUTCOME_BY_END_REASON: dict[EndCallReasonEnum, tuple[CallOutcomeEnum, str]] = {
    EndCallReasonEnum.DIAL_REJECTED: (CallOutcomeEnum.NO_CONNECTION, "Вызов отклонён"),
    EndCallReasonEnum.DIAL_UNAVAILABLE: (CallOutcomeEnum.NO_CONNECTION, "Не удалось дозвониться"),
    EndCallReasonEnum.SIP_TRUNK_FAILURE: (CallOutcomeEnum.NO_CONNECTION, "Сбой SIP-соединения"),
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
BILLING_LIMIT_CODES = (
    "billing_hard_limit_reached",
    "credit_balance_exhausted",
    "project_spend_limit_exceeded",
    "organization_spend_limit_exceeded",
)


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
        if error.status_code == 429:
            return (
                error.provider_error_code not in BILLING_LIMIT_CODES
                and error.provider_error_type not in BILLING_LIMIT_CODES
            )
        return error.status_code >= 500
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


def reconcile_extracted_data(analysis: PostCallAnalysis, conversation: list[MessageInput]) -> dict | None:
    extracted = analysis.extracted_data
    grounded = {}
    turns = _get_conversation_messages(conversation)
    spoken = [m.content for m in turns]
    caller = [m.content for m in turns if m.speaker is SpeakerEnum.CALLER]
    fields = {
        "email": (extracted.email, spoken),
        "promised_payment_amount": (extracted.promised_payment_amount, caller),
    }
    visit = extracted.appointment
    if visit and said_in_one_turn(visit.basis, spoken):
        fields["appointment_time"] = (visit.time_words, spoken)
        fields["appointment_type"] = (visit.service_words, spoken)
    for name, (value, source) in fields.items():
        if value and said_in_one_turn(value, source):
            grounded[name] = value
        elif value:
            logger.warning(f"Post-call extracted {name} without attributed speech — dropping it")
    withdrawn_at = max(
        (
            g.caller_turn
            for g in analysis.conclusions
            if g.kind in (ConclusionKindEnum.CANCEL_CALLBACK, ConclusionKindEnum.OPT_OUT)
            and _quote_event(g.caller_turn, conversation, (SpeakerEnum.CALLER,), g.caller_excerpt) is not None
        ),
        default=-1,
    )
    callbacks = [
        g
        for g in analysis.conclusions
        if g.kind is ConclusionKindEnum.SCHEDULE_CALLBACK and g.caller_turn > withdrawn_at
    ]
    if len(callbacks) == 1 and analysis.requested_operations.count(ConclusionKindEnum.SCHEDULE_CALLBACK) == 1:
        goal = callbacks[0]
        excerpt = goal.caller_excerpt
        if excerpt and len(excerpt) <= 120:
            source = _quote_event(goal.caller_turn, conversation, (SpeakerEnum.CALLER,), excerpt)
            if source and excerpt.rstrip(".!?…") in (
                sentence.rstrip(".!?…") for sentence in SENTENCE_BREAK.split(source[1].content.strip())
            ):
                grounded["callback_time"] = excerpt
    return grounded or None


NONFINAL_ACTION_OUTCOMES = {
    IntegrationOutcomeStatusEnum.ACCEPTED,
    IntegrationOutcomeStatusEnum.UNKNOWN,
    IntegrationOutcomeStatusEnum.READBACK_REQUIRED,
}
OUTCOME_SUMMARY_LIMIT = 280
SUMMARY_LIMIT = 600
NO_ACTION_CONFIRMATION = "Выполнение просьбы не подтверждено"
NO_CALLBACK_CONFIRMATION = "Назначение перезвона не подтверждено"
UNVERIFIED_ACTION_TERMS = "Осталось сверить условия"
UNVERIFIED_ACTION_LINK = "Связь с просьбой неясна"
UNANSWERED_QUESTIONS = "Остались вопросы без ответа"
REPORT_DETAIL_POINTER = "Подробнее в резюме"
REPORT_ACTION_SUMMARIES = {
    IntegrationOutcomeStatusEnum.READ: "Получены сведения",
    IntegrationOutcomeStatusEnum.CONFIRMED: "Внешнее действие выполнено",
    IntegrationOutcomeStatusEnum.ACCEPTED: "Принято, итог неизвестен",
    IntegrationOutcomeStatusEnum.DECLINED: "Действие не выполнено",
    IntegrationOutcomeStatusEnum.UNKNOWN: "Результат действия не подтверждён",
    IntegrationOutcomeStatusEnum.BLOCKED: "Запрос не отправлен",
    IntegrationOutcomeStatusEnum.READBACK_REQUIRED: "Запрос не отправлен; нужно подтвердить данные",
}
NO_CONNECTION_SUMMARIES = {
    NoConnectionReasonEnum.VOICE_ASSISTANT: "Ответил голосовой помощник. Поговорить с абонентом не удалось",
    NoConnectionReasonEnum.VOICEMAIL: "Ответил автоответчик. Поговорить с абонентом не удалось",
    NoConnectionReasonEnum.WRONG_NUMBER: "Собеседник сообщил, что ошиблись номером",
    NoConnectionReasonEnum.UNAVAILABLE: "Нужный абонент недоступен. Разговор с ним не состоялся",
    NoConnectionReasonEnum.UNSPECIFIED: "Разговор с абонентом не состоялся",
}


def _contains_quote(text: str, excerpt: str) -> bool:
    if text.count(excerpt) != 1:
        return False
    before, _, after = text.partition(excerpt)
    if re.fullmatch(r"\w\w", before[-1:] + excerpt[:1]) or re.fullmatch(r"\w\w", excerpt[-1:] + after[:1]):
        return False
    return said_in_one_turn(excerpt, [text])


def _question_citations(messages: list[MessageInput]) -> str:
    citations: dict[str, list[str]] = {}
    remaining = CALLER_EXCERPT_MAX_CHARS
    caller = (row for row in messages if row.speaker is SpeakerEnum.CALLER and row.kind is MessageKindEnum.SPEECH)
    for index, row in enumerate(caller):
        if "?" not in row.content:
            continue
        sentences = SENTENCE_BREAK.split(row.content.strip())
        if len(sentences) < 2:
            continue
        for sentence in sentences:
            if not sentence.endswith("?"):
                continue
            remaining -= len(sentence)
            if remaining < 0:
                return ""
            if _contains_quote(row.content, sentence):
                citations.setdefault(str(index), []).append(sentence)
    return orjson.dumps(citations).decode() if citations else ""


def _journal_quote(text: str) -> str | None:
    words = text.strip().removesuffix(".")
    if not words or not words.isprintable() or "«" in words or "»" in words:
        return None
    return f"«{words}»"


def _quote_event(
    turn_index: int | None,
    messages: list[MessageInput],
    speakers: tuple[SpeakerEnum, ...],
    excerpt: str | None,
) -> tuple[int, MessageInput] | None:
    if turn_index is None:
        return None
    turns = [
        (index, row)
        for index, row in enumerate(messages)
        if row.speaker in speakers and row.kind is MessageKindEnum.SPEECH
    ]
    if not 0 <= turn_index < len(turns):
        return None
    index, row = turns[turn_index]
    if not is_meaningful_transcript(row.content) or (excerpt is not None and not _contains_quote(row.content, excerpt)):
        return None
    return index, row


def _matches_callback(receipt: CallbackTerms, agreed: AgreedCallbackTerms | None) -> bool:
    if not agreed or "телефон" not in agreed:
        return False
    phone = agreed["телефон"]
    if phone is not None and re.fullmatch(r"\+?[\d\s().-]+", phone.strip()):
        phone = normalize_to_e164(phone)
    if phone != receipt.target_number:
        return False
    when = agreed.get("время")
    if receipt.asap:
        return when == "как можно скорее"
    if not when:
        return False
    try:
        local_time = datetime.strptime(when, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(CONFIG.TIMEZONE))
    except ValueError:
        return False
    return local_time == receipt.callback_dt.replace(second=0, microsecond=0)


def _only_requests_confirmation(text: str) -> bool:
    return all(ends_with_confirmation_question(sentence) for sentence in SENTENCE_BREAK.split(text.strip()))


def reconcile_conclusions(
    analysis: PostCallAnalysis,
    messages: list[MessageInput],
    completed_actions: Mapping[SideActionEnum, CallbackTerms | None],
) -> tuple[CallOutcomeEnum, str, str]:
    events = []
    statement_groups: dict[tuple[int, str], list[tuple[int, str]]] = {}
    action_requests = []
    matched_actions: set[SideActionEnum] = set()
    unverified_terms: list[str] = []
    invalid_sources: set[int] = set()
    unanswered_questions: set[tuple[int, str | None]] = set()
    invalid_answer_citation = False
    answered_questions: set[tuple[int, str]] = set()
    first_goal = len(messages)
    reported_data_at = -1
    terminal_disposition_at = -1
    has_goal_evidence = False
    external_requests_only = set(analysis.requested_operations) == {ConclusionKindEnum.ACTION}
    status_question_at = None
    answered_sources: dict[tuple[int, str], CallConclusion] = {}
    confirmation_replies: dict[int, list[str]] = {}
    for goal in analysis.conclusions:
        if goal.kind is ConclusionKindEnum.CALLER_INFORMATION and goal.caller_excerpt:
            solicitation = _quote_event(goal.collection_request_turn, messages, ANSWER_SPEAKERS, None)
            reply = _quote_event(goal.caller_turn, messages, (SpeakerEnum.CALLER,), goal.caller_excerpt)
            if (
                solicitation
                and reply
                and solicitation[0] < reply[0]
                and not _get_conversation_messages(messages[solicitation[0] + 1 : reply[0]])
                and _only_requests_confirmation(solicitation[1].content)
            ):
                confirmation_replies.setdefault(reply[0], []).append(goal.caller_excerpt)
    for conclusion in analysis.conclusions:
        request = _quote_event(conclusion.caller_turn, messages, (SpeakerEnum.CALLER,), conclusion.caller_excerpt)
        if request is None:
            invalid_sources.add(conclusion.caller_turn)
            continue
        first_goal = min(first_goal, request[0])
        disputed_role = (
            conclusion.kind in (ConclusionKindEnum.CALLER_INFORMATION, ConclusionKindEnum.CALLBACK_STATUS)
            and conclusion.caller_excerpt
            and any(conclusion.caller_excerpt in passage for passage in confirmation_replies.get(request[0], ()))
        )
        if conclusion.kind is ConclusionKindEnum.CALLER_INFORMATION and not disputed_role:
            collection_request = _quote_event(conclusion.collection_request_turn, messages, ANSWER_SPEAKERS, None)
            if conclusion.caller_excerpt is None or collection_request is None or collection_request[0] >= request[0]:
                continue
        event_at = request[0]
        if not disputed_role and conclusion.kind in NARRATED_GOALS and conclusion.request_summary:
            request_text = conclusion.request_summary.strip().rstrip(".")
            if conclusion.kind in (ConclusionKindEnum.CALLER_INFORMATION, ConclusionKindEnum.CALLER_COMMITMENT):
                request_text = f"Со слов собеседника: {request_text}"
        elif not disputed_role and conclusion.kind is ConclusionKindEnum.CALLBACK_STATUS and not external_requests_only:
            if status_question_at is None:
                status_question_at = event_at
            event_at = status_question_at
            request_text = "Собеседник уточнил, назначен ли перезвон"
        else:
            quote = _journal_quote(request[1].content)
            request_text = f"Собеседник: {quote}" if quote else "Слова собеседника — в расшифровке"
        event = (event_at, request_text)
        statements = statement_groups.setdefault(event, [])
        if event not in statements:
            statements.append(event)
        events.append(event)
        if disputed_role:
            continue
        match conclusion.kind:
            case ConclusionKindEnum.ACTION_OPTION:
                if conclusion.answer_summary:
                    offer = _quote_event(conclusion.answer_turn, messages, ANSWER_SPEAKERS, conclusion.answer_summary)
                    if offer and offer[0] > request[0]:
                        quote = _journal_quote(conclusion.answer_summary)
                        event = (
                            offer[0],
                            f"Предложенные условия: {quote}" if quote else "Предложенные условия — в расшифровке",
                        )
                        statements.append(event)
                        events.append(event)
                continue
            case ConclusionKindEnum.INFORMATION | ConclusionKindEnum.CONVERSATION | ConclusionKindEnum.CALLBACK_STATUS:
                answer = _quote_event(conclusion.answer_turn, messages, ANSWER_SPEAKERS, None)
                if (
                    answer is not None
                    and answer[0] > request[0]
                    and conclusion.kind is ConclusionKindEnum.CALLBACK_STATUS
                    and (not _contains_quote(answer[1].content, conclusion.answer_summary or ""))
                ):
                    unanswered_questions.add((request[0], conclusion.caller_excerpt))
                elif answer is not None and answer[0] > request[0]:
                    if (
                        conclusion.kind is not ConclusionKindEnum.CALLBACK_STATUS
                        and conclusion.answer_summary is not None
                    ):
                        text = conclusion.answer_summary.rstrip(".")
                        event = (answer[0], text)
                        if conclusion.caller_excerpt is not None:
                            answered_sources[request[0], conclusion.caller_excerpt] = conclusion
                        if event not in statements:
                            statements.append(event)
                        events.append(event)
                    if conclusion.caller_excerpt is not None:
                        answered_questions.add((request[0], conclusion.caller_excerpt))
                elif conclusion.answer_turn is not None and any(
                    row.speaker in ANSWER_SPEAKERS
                    and row.kind is MessageKindEnum.SPEECH
                    and is_meaningful_transcript(row.content)
                    for row in messages[request[0] + 1 :]
                ):
                    invalid_answer_citation = True
                else:
                    unanswered_questions.add((request[0], conclusion.caller_excerpt))
            case ConclusionKindEnum.CALLER_INFORMATION:
                reported_data_at = max(reported_data_at, request[0])
                has_goal_evidence = True
            case ConclusionKindEnum.ACTION:
                action_requests.append((request[0], conclusion))
            case ConclusionKindEnum.SCHEDULE_CALLBACK | ConclusionKindEnum.CANCEL_CALLBACK | ConclusionKindEnum.OPT_OUT:
                action = SideActionEnum(conclusion.kind.value)
                if action not in completed_actions:
                    action_requests.append((request[0], conclusion))
                elif (
                    _matches_callback(receipt, conclusion.agreed_terms)
                    if (receipt := completed_actions[action]) is not None
                    else action is not SideActionEnum.SCHEDULE_CALLBACK and not conclusion.agreed_terms
                ):
                    if action in matched_actions:
                        unverified_terms.append("")
                    matched_actions.add(action)
                else:
                    unverified_terms.append(_journal_quote(conclusion.caller_excerpt or "") or "")
            case ConclusionKindEnum.REFUSAL | ConclusionKindEnum.WITHDRAWN:
                terminal_disposition_at = max(terminal_disposition_at, request[0])
            case ConclusionKindEnum.CALLER_COMMITMENT:
                pass
            case _:
                raise ValueError(f"Unsupported post-call conclusion kind: {conclusion.kind}")
        if conclusion.kind is not ConclusionKindEnum.CALLER_INFORMATION:
            has_goal_evidence = True
    results = []
    statuses = []
    receipt_counts = Counter()
    first_request = min((request for request, _ in action_requests), default=None)
    receipts = [
        (index, receipt)
        for index, row in enumerate(messages)
        if row.speaker is SpeakerEnum.SYSTEM
        and row.kind is MessageKindEnum.ACTION
        and (receipt := recorded_outcome(row)) is not None
    ]
    for index, receipt in receipts:
        earlier = first_request is not None and index < first_request
        prefix = "Ранее, до этой просьбы: " if earlier else ""
        if len(receipts) > 1:
            prefix += f"Действие {len(results) + 1}: "
        result = REPORT_ACTION_SUMMARIES[receipt.outcome]
        results.append(f"{prefix}{result.lower() if prefix else result}")
        events.append((index, results[-1]))
        statuses.append((index, receipt.outcome))
        receipt_counts[earlier, receipt.outcome] += 1
    phone_results = []
    for action, terms in completed_actions.items():
        label = PHONE_ACTION_SUMMARIES[action]
        if unverified_terms and terms is not None:
            when = (
                "как можно скорее"
                if terms.asap
                else f"{terms.callback_dt.astimezone(ZoneInfo(CONFIG.TIMEZONE)):%Y-%m-%d %H:%M}"
            )
            label = f"{label} ({when})"
        phone_results.append(label)
    confirmed_progress = any(
        index > request and status is IntegrationOutcomeStatusEnum.CONFIRMED
        for request, _ in action_requests
        for index, status in statuses
    )
    action_positions = {position for position, _ in action_requests}

    def separate_answer(position: int, excerpt: str) -> bool:
        before, _, after = messages[position].content.partition(excerpt)
        return all(
            goal.caller_excerpt and (goal.caller_excerpt in before or goal.caller_excerpt in after)
            for request, goal in action_requests
            if request == position
        )

    grounded_progress = reported_data_at > terminal_disposition_at or (
        bool(action_requests)
        and any(
            (goal.kind is ConclusionKindEnum.INFORMATION or at > terminal_disposition_at) and separate_answer(at, words)
            for (at, words), goal in answered_sources.items()
        )
    )
    outcome = analysis.outcome
    requested_count = len(analysis.requested_operations)
    confirmed_count = len(matched_actions.intersection(analysis.requested_operations))
    missing_operations = requested_count > confirmed_count
    unsupported_partial = outcome is CallOutcomeEnum.PARTIAL and requested_count and not answered_questions
    if (outcome is CallOutcomeEnum.RESOLVED or unsupported_partial) and (action_requests or missing_operations):
        progress = (
            grounded_progress
            or completed_actions
            or any(
                index > request and status in {*NONFINAL_ACTION_OUTCOMES, IntegrationOutcomeStatusEnum.CONFIRMED}
                for request, _ in action_requests
                for index, status in statuses
            )
        )
        outcome = CallOutcomeEnum.PARTIAL if progress else CallOutcomeEnum.UNRESOLVED
    elif outcome is CallOutcomeEnum.RESOLVED and (invalid_answer_citation or unanswered_questions - answered_questions):
        outcome = CallOutcomeEnum.UNRESOLVED
    if outcome is CallOutcomeEnum.UNRESOLVED and (confirmed_progress or grounded_progress or completed_actions):
        outcome = CallOutcomeEnum.PARTIAL
    if (
        outcome is CallOutcomeEnum.PARTIAL
        and unanswered_questions - answered_questions
        and not (grounded_progress or completed_actions or results or answered_questions)
    ):
        outcome = CallOutcomeEnum.UNRESOLVED
    if (results or phone_results) and outcome is CallOutcomeEnum.NO_CONNECTION:
        outcome = CallOutcomeEnum.PARTIAL
    if outcome is CallOutcomeEnum.RESOLVED and (
        unverified_terms or matched_actions != completed_actions.keys() or confirmed_count < len(matched_actions)
    ):
        outcome = CallOutcomeEnum.PARTIAL
    if outcome is CallOutcomeEnum.RESOLVED and any(
        status is IntegrationOutcomeStatusEnum.CONFIRMED
        or (index > first_goal and status is not IntegrationOutcomeStatusEnum.READ)
        for index, status in statuses
    ):
        outcome = CallOutcomeEnum.PARTIAL
    if outcome in (CallOutcomeEnum.RESOLVED, CallOutcomeEnum.UNRESOLVED) and any(
        status in (IntegrationOutcomeStatusEnum.ACCEPTED, IntegrationOutcomeStatusEnum.UNKNOWN)
        for _, status in statuses
    ):
        outcome = CallOutcomeEnum.PARTIAL
    unconfirmed = {goal.kind for request, goal in action_requests if not any(index > request for index, _ in statuses)}
    subjects = ", ".join(dict.fromkeys(unverified_terms)) if all(unverified_terms) else ""
    terms_note = f"{UNVERIFIED_ACTION_TERMS}. Из разговора: {subjects}" if subjects else UNVERIFIED_ACTION_TERMS
    caveats = [terms_note] if unverified_terms else []
    if unverified_terms and requested_count > 1 and not confirmed_count:
        caveats.append(f"Запрошено отдельных действий: {requested_count}")
    if status_question_at is not None and not (
        SideActionEnum.SCHEDULE_CALLBACK in completed_actions or SideActionEnum.CANCEL_CALLBACK in completed_actions
    ):
        caveats.append(NO_CALLBACK_CONFIRMATION)
        unconfirmed -= {ConclusionKindEnum.SCHEDULE_CALLBACK, ConclusionKindEnum.CANCEL_CALLBACK}
    if missing_operations and confirmed_count:
        caveats.append(f"Подтверждено {confirmed_count} из {requested_count} запрошенных действий")
    elif unconfirmed:
        caveats.append(
            NO_CALLBACK_CONFIRMATION
            if unconfirmed == {ConclusionKindEnum.SCHEDULE_CALLBACK}
            else NO_ACTION_CONFIRMATION
        )
    if confirmed_progress:
        caveats.append(UNVERIFIED_ACTION_LINK)
    if unanswered_questions - answered_questions:
        caveats.append(UNANSWERED_QUESTIONS)

    summary = ". ".join([*(text for _, text in sorted(set(events))), *phone_results, *caveats]) or (
        "Итог не определён, подробности — в расшифровке"
    )
    if invalid_sources:
        outcome = (
            CallOutcomeEnum.PARTIAL
            if phone_results or any(goal.caller_turn not in invalid_sources for goal in answered_sources.values())
            else CallOutcomeEnum.ANALYSIS_FAILED
        )
    elif (
        not has_goal_evidence
        and not any(
            status
            in (
                IntegrationOutcomeStatusEnum.ACCEPTED,
                IntegrationOutcomeStatusEnum.UNKNOWN,
                IntegrationOutcomeStatusEnum.CONFIRMED,
            )
            for _, status in statuses
        )
        and not phone_results
        and _get_conversation_messages(messages)
        and outcome not in (CallOutcomeEnum.NO_CONNECTION, CallOutcomeEnum.ERROR)
    ):
        outcome = CallOutcomeEnum.ANALYSIS_FAILED

    if outcome is CallOutcomeEnum.NO_CONNECTION:
        reason = NoConnectionReasonEnum.UNSPECIFIED
        evidence = analysis.no_connection
        if (
            evidence is not None
            and _quote_event(evidence.caller_turn, messages, (SpeakerEnum.CALLER,), None) is not None
        ):
            reason = evidence.reason
        summary = NO_CONNECTION_SUMMARIES[reason]
        return outcome, summary, summary

    def compact_report(limit: int, pointer: str) -> str:
        compact = [*phone_results]
        compact.extend(caveats)
        writes = {
            key: count for key, count in receipt_counts.items() if key[1] is not IntegrationOutcomeStatusEnum.READ
        }
        if statuses:
            detail = ". ".join(
                f"Ранее, до этой просьбы: {REPORT_ACTION_SUMMARIES[status].lower()}: {count}"
                if earlier
                else f"{REPORT_ACTION_SUMMARIES[status]}: {count}"
                for (earlier, status), count in (writes or receipt_counts).items()
            )
            if len(". ".join([*compact, detail, pointer])) > limit:
                detail = f"Результаты {len(statuses)} действий — в расшифровке"
                if any(status in NONFINAL_ACTION_OUTCOMES for _, status in statuses):
                    compact.append("Есть действия без подтверждённого выполнения")
            compact.append(detail)
        if subjects and len(". ".join([*compact, pointer])) > limit:
            compact[compact.index(terms_note)] = UNVERIFIED_ACTION_TERMS
        cited = {f"Собеседник: {quote}" for quote in unverified_terms} if subjects and terms_note in compact else set()
        selected = set()
        for group in sorted(
            statement_groups,
            key=lambda event: (bool(writes) and event[0] in action_positions, event),
            reverse=True,
        ):
            statements = statement_groups[group]
            if len(statements) == 1 and group[1] in cited:
                continue
            for event in statements:
                if event is not statements[0] and statements[0] not in selected:
                    continue
                proposed = selected.union([event])
                detail = [text for _, text in sorted(proposed)]
                if len(". ".join([*compact, *detail, pointer])) <= limit:
                    selected = proposed
        return ". ".join([*compact, *(text for _, text in sorted(selected)), pointer])

    if len(summary) > SUMMARY_LIMIT:
        summary = compact_report(SUMMARY_LIMIT, "Подробности — в расшифровке")
    brief = (
        summary
        if len(summary) <= OUTCOME_SUMMARY_LIMIT
        else compact_report(OUTCOME_SUMMARY_LIMIT, REPORT_DETAIL_POINTER)
    )
    return outcome, summary, brief


async def analyze_post_call(
    messages: list[MessageInput],
    end_reason: EndCallReasonEnum | None,
    system_prompt: str,
    completed_actions: Mapping[SideActionEnum, CallbackTerms | None],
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

    analysis, usage = await _analyze_with_llm(messages, system_prompt, completed_actions.keys())
    if analysis is None:
        return _unanalyzed_result(end_reason)
    caller_words = [m.content for m in conversation if m.speaker is SpeakerEnum.CALLER]
    for goal in analysis.conclusions:
        quote = goal.caller_excerpt
        if quote and goal.caller_turn < len(caller_words) and quote not in caller_words[goal.caller_turn]:
            matches = [i for i, words in enumerate(caller_words) if quote in words]
            if len(matches) == 1 and caller_words[matches[0]] == quote:
                goal.caller_turn = matches[0]
    outcome, summary, outcome_summary = reconcile_conclusions(analysis, messages, completed_actions)
    logger.info(
        f"Post-call analysis: outcome={outcome.value}, "
        f"sentiment={analysis.sentiment.value} ({analysis.sentiment_score:.2f})"
    )
    return PostCallResult(
        outcome=outcome,
        outcome_summary=outcome_summary,
        extracted_data=reconcile_extracted_data(analysis, messages),
        summary=summary,
        sentiment=analysis.sentiment,
        sentiment_score=analysis.sentiment_score,
        mood_curve=reconcile_mood_curve(analysis.mood_curve, conversation),
        usage=usage,
    )


async def _analyze_with_llm(
    conversation: list[MessageInput],
    system_prompt: str,
    completed_actions: Collection[SideActionEnum],
) -> tuple[PostCallAnalysis | None, RunUsage | None]:
    try:
        prompt = build_post_call_prompt(
            _format_transcript(conversation),
            utcnow(),
            system_prompt,
            completed_actions,
        )
        excerpts = _question_citations(conversation)
        if excerpts:
            prompt += (
                "\nДословные фрагменты для caller_excerpt, по номеру реплики собеседника. "
                f"Выбирай только фрагмент своей цели: {excerpts}"
            )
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
