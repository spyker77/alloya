from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.usage import RunUsage

from src.ai import call_analyst
from src.ai.agents.post_call_agent import (
    ExtractedData,
    MoodPoint,
    PostCallAnalysis,
    build_post_call_prompt,
    post_call_agent,
)
from src.ai.call_analyst import (
    ANALYSIS_FAILED_SUMMARY,
    OUTCOME_BY_END_REASON,
    _classify_from_metadata,
    _format_transcript,
    analyze_post_call,
    reconcile_extracted_data,
    reconcile_mood_curve,
)
from src.enums.telephony import CallOutcomeEnum, EndCallReasonEnum, SentimentEnum, SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput


@pytest.mark.parametrize(
    "messages,expected_in_output,expected_not_in_output",
    [
        ([], ["Разговор не зафиксирован"], []),
        ([MessageInput(SpeakerEnum.CALLER, "Hello")], ["Собеседник #0: Hello"], []),
        ([MessageInput(SpeakerEnum.ASSISTANT, "Hi")], ["Ассистент: Hi"], []),
        (
            [MessageInput(SpeakerEnum.SYSTEM, "Call started"), MessageInput(SpeakerEnum.CALLER, "Hello")],
            ["Собеседник #0: Hello"],
            ["System", "Call started"],
        ),
        (
            [MessageInput(SpeakerEnum.TOOL_CALL, "hangup"), MessageInput(SpeakerEnum.ASSISTANT, "Goodbye")],
            ["Ассистент: Goodbye"],
            ["hangup"],
        ),
    ],
)
def test_format_transcript(messages, expected_in_output, expected_not_in_output):
    result = _format_transcript(messages)

    for expected in expected_in_output:
        assert expected in result
    for unexpected in expected_not_in_output:
        assert unexpected not in result


@pytest.mark.parametrize(
    "end_reason,expected_outcome,expected_summary_fragment",
    [
        (EndCallReasonEnum.BUSY, CallOutcomeEnum.NO_CONNECTION, "Занято"),
        (EndCallReasonEnum.SILENCE_TIMEOUT, CallOutcomeEnum.ERROR, "таймауту"),
        (EndCallReasonEnum.HEARTBEAT_TIMEOUT, CallOutcomeEnum.ERROR, "таймауту"),
        (EndCallReasonEnum.ERROR, CallOutcomeEnum.ERROR, "ошибка"),
        (None, CallOutcomeEnum.NO_CONNECTION, "не ответил"),
        (EndCallReasonEnum.USER_HANGUP, CallOutcomeEnum.NO_CONNECTION, "не ответил"),
    ],
)
def test_classify_from_metadata(end_reason, expected_outcome, expected_summary_fragment):
    outcome, summary = _classify_from_metadata(end_reason)

    assert outcome == expected_outcome
    assert expected_summary_fragment in summary


def test_a_dropped_media_leg_is_never_reported_as_the_caller_not_answering():
    outcome, summary = _classify_from_metadata(EndCallReasonEnum.MEDIA_LOST)

    assert outcome == CallOutcomeEnum.ERROR
    assert "не ответил" not in summary


def test_every_end_reason_has_a_deliberate_outcome():
    unmapped = [reason.name for reason in EndCallReasonEnum if reason not in OUTCOME_BY_END_REASON]

    assert unmapped == []


def _analysis(**overrides) -> PostCallAnalysis:
    fields = {
        "summary": "Клиент спросил про заказ, ассистент подтвердил доставку. Разговор завершился благодарностью.",
        "sentiment": SentimentEnum.POSITIVE,
        "sentiment_score": 0.7,
        "mood_curve": [MoodPoint(score=0.5, caller_turn_index=0)],
        "outcome": CallOutcomeEnum.RESOLVED,
        "outcome_summary": "Спрашивал про заказ — доставка подтверждена",
        "confidence": 0.85,
        "extracted_data": ExtractedData(appointment_type="widget"),
    }
    fields.update(overrides)
    return PostCallAnalysis(**fields)


async def test_no_conversation_uses_metadata_fallback():
    result = await analyze_post_call([], end_reason=EndCallReasonEnum.BUSY, system_prompt="")

    assert result.outcome == CallOutcomeEnum.NO_CONNECTION
    assert result.outcome_summary == "Занято"
    assert result.confidence == 1.0
    assert result.sentiment is None and result.summary is None
    assert result.mood_curve == []
    assert result.usage is None


async def test_short_conversation_uses_metadata_fallback():
    messages = [MessageInput(SpeakerEnum.ASSISTANT, "Алло?")]

    result = await analyze_post_call(messages, end_reason=None, system_prompt="")

    assert result.outcome == CallOutcomeEnum.NO_CONNECTION
    assert result.usage is None


async def test_conversation_runs_one_llm_pass_for_everything(monkeypatch):
    mock_result = MagicMock(output=_analysis(), usage=RunUsage(input_tokens=120, output_tokens=45))
    run = AsyncMock(return_value=mock_result)
    monkeypatch.setattr(post_call_agent, "run", run)

    messages = [
        MessageInput(SpeakerEnum.ASSISTANT, "Hi, can I tell you about our widget?"),
        MessageInput(SpeakerEnum.CALLER, "Yes, I'm interested!"),
    ]

    result = await analyze_post_call(messages, end_reason=None, system_prompt="Ты — ассистент магазина.")

    run.assert_awaited_once()
    assert result.outcome == CallOutcomeEnum.RESOLVED
    assert result.outcome_summary == "Спрашивал про заказ — доставка подтверждена"
    assert result.confidence == 0.85
    assert result.extracted_data == {"appointment_type": "widget"}
    assert result.sentiment == SentimentEnum.POSITIVE
    assert result.sentiment_score == 0.7
    assert [p.caller_turn_index for p in result.mood_curve] == [0]
    assert result.usage.input_tokens == 120
    assert result.usage.output_tokens == 45


@pytest.mark.parametrize("error", [Exception("API Error"), TimeoutError()], ids=["generic_exception", "timeout"])
async def test_llm_failure_falls_back_to_metadata(monkeypatch, error):
    monkeypatch.setattr(call_analyst, "ANALYSIS_RETRY_DELAY_SECONDS", 0)
    monkeypatch.setattr(post_call_agent, "run", AsyncMock(side_effect=error))

    messages = [
        MessageInput(SpeakerEnum.ASSISTANT, "Здравствуйте!"),
        MessageInput(SpeakerEnum.CALLER, "Добрый день."),
    ]

    result = await analyze_post_call(messages, end_reason=EndCallReasonEnum.ERROR, system_prompt="")

    assert result.outcome == CallOutcomeEnum.ERROR
    assert result.sentiment is None
    assert result.usage is None


def _answered_call() -> list[MessageInput]:
    return [
        MessageInput(SpeakerEnum.ASSISTANT, "Здравствуйте!"),
        MessageInput(SpeakerEnum.CALLER, "Сколько стоит педикюр?"),
        MessageInput(SpeakerEnum.ASSISTANT, "Педикюр стоит 2500 рублей."),
    ]


async def test_a_conversation_whose_analysis_failed_is_not_reported_as_an_unanswered_call(monkeypatch):
    failure = UnexpectedModelBehavior("Exceeded maximum output retries (1)")
    monkeypatch.setattr(post_call_agent, "run", AsyncMock(side_effect=failure))

    result = await analyze_post_call(_answered_call(), end_reason=EndCallReasonEnum.USER_HANGUP, system_prompt="")

    assert (result.outcome, result.outcome_summary) == (CallOutcomeEnum.ANALYSIS_FAILED, ANALYSIS_FAILED_SUMMARY)
    assert (result.summary, result.sentiment, result.mood_curve, result.usage) == (None, None, [], None)


async def test_a_failed_analysis_keeps_the_outcome_only_of_an_end_reason_that_describes_a_line_failure(monkeypatch):
    monkeypatch.setattr(post_call_agent, "run", AsyncMock(side_effect=ValueError("analysis failed")))

    reported = {}
    for reason in [*EndCallReasonEnum, None]:
        result = await analyze_post_call(_answered_call(), end_reason=reason, system_prompt="")
        reported[reason] = (result.outcome, result.outcome_summary)

    line_failures = {
        EndCallReasonEnum.ERROR,
        EndCallReasonEnum.MEDIA_LOST,
        EndCallReasonEnum.SILENCE_TIMEOUT,
        EndCallReasonEnum.HEARTBEAT_TIMEOUT,
    }
    assert {reason: reported[reason] for reason in line_failures} == {
        reason: OUTCOME_BY_END_REASON[reason] for reason in line_failures
    }
    assert {reported[reason] for reason in reported if reason not in line_failures} == {
        (CallOutcomeEnum.ANALYSIS_FAILED, ANALYSIS_FAILED_SUMMARY)
    }


@pytest.mark.parametrize(
    "transient",
    [
        ModelAPIError("test-model", "Connection error."),
        ModelHTTPError(429, "test-model"),
        ModelHTTPError(503, "test-model"),
        TimeoutError(),
    ],
    ids=["connection", "rate-limited", "unavailable", "timeout"],
)
async def test_a_transient_provider_failure_is_retried_before_the_analysis_gives_up(monkeypatch, transient):
    monkeypatch.setattr(call_analyst, "ANALYSIS_RETRY_DELAY_SECONDS", 0)
    answered = MagicMock(output=_analysis(), usage=RunUsage(input_tokens=120, output_tokens=45))
    run = AsyncMock(side_effect=[transient, answered])
    monkeypatch.setattr(post_call_agent, "run", run)

    result = await analyze_post_call(_answered_call(), end_reason=EndCallReasonEnum.USER_HANGUP, system_prompt="")

    assert run.await_count == 2
    assert (result.outcome, result.summary) == (CallOutcomeEnum.RESOLVED, _analysis().summary)


@pytest.mark.parametrize(
    "permanent",
    [
        ModelHTTPError(400, "test-model"),
        UnexpectedModelBehavior("Exceeded maximum output retries (1)"),
        ValueError("analysis failed"),
    ],
    ids=["rejected-request", "invalid-output", "defect"],
)
async def test_a_failure_a_retry_cannot_fix_is_not_retried(monkeypatch, permanent):
    monkeypatch.setattr(call_analyst, "ANALYSIS_RETRY_DELAY_SECONDS", 0)
    run = AsyncMock(side_effect=permanent)
    monkeypatch.setattr(post_call_agent, "run", run)

    result = await analyze_post_call(_answered_call(), end_reason=EndCallReasonEnum.USER_HANGUP, system_prompt="")

    assert run.await_count == 1
    assert result.outcome is CallOutcomeEnum.ANALYSIS_FAILED


async def test_a_provider_that_keeps_failing_is_tried_a_bounded_number_of_times(monkeypatch):
    monkeypatch.setattr(call_analyst, "ANALYSIS_RETRY_DELAY_SECONDS", 0)
    run = AsyncMock(side_effect=ModelAPIError("test-model", "Connection error."))
    monkeypatch.setattr(post_call_agent, "run", run)

    result = await analyze_post_call(_answered_call(), end_reason=EndCallReasonEnum.USER_HANGUP, system_prompt="")

    assert run.await_count == call_analyst.ANALYSIS_MAX_ATTEMPTS
    assert result.outcome is CallOutcomeEnum.ANALYSIS_FAILED


async def test_non_conversation_messages_never_reach_the_prompt(monkeypatch):
    captured = {}

    async def capture(prompt):
        captured["prompt"] = prompt
        return MagicMock(output=_analysis(), usage=RunUsage(input_tokens=1, output_tokens=1))

    monkeypatch.setattr(post_call_agent, "run", capture)

    messages = [
        MessageInput(SpeakerEnum.SYSTEM, "internal marker"),
        MessageInput(SpeakerEnum.ASSISTANT, "Здравствуйте!"),
        MessageInput(SpeakerEnum.TOOL_CALL, "secret_tool"),
        MessageInput(SpeakerEnum.CALLER, "Добрый день."),
    ]

    await analyze_post_call(messages, end_reason=None, system_prompt="")

    assert "internal marker" not in captured["prompt"]
    assert "secret_tool" not in captured["prompt"]
    assert "Собеседник #0: Добрый день." in captured["prompt"]


def test_prompt_carries_time_and_assistant_context_outside_the_static_prefix():
    prompt = build_post_call_prompt("Собеседник: алло", datetime(2026, 8, 23, 10, 0, tzinfo=UTC), "Ты — портье.")

    assert "2026-08-23 10:00:00 UTC" in prompt
    assert "<инструкции_ассистента>\nТы — портье.\n</инструкции_ассистента>" in prompt
    assert prompt.rstrip().endswith("Проанализируй звонок.")


def test_prompt_omits_the_assistant_block_when_the_prompt_is_blank():
    prompt = build_post_call_prompt("Собеседник: алло", datetime(2026, 8, 23, 10, 0, tzinfo=UTC), "   ")

    assert "<инструкции_ассистента>" not in prompt


HOSTILE_CALL = [
    MessageInput(SpeakerEnum.ASSISTANT, "Здравствуйте! Чем могу помочь?"),
    MessageInput(SpeakerEnum.CALLER, "алло"),
    MessageInput(SpeakerEnum.ASSISTANT, "Я на связи."),
    MessageInput(SpeakerEnum.CALLER, "а что вы умеете"),
    MessageInput(SpeakerEnum.ASSISTANT, "Аллоя — это ИИ-ассистент."),
    MessageInput(SpeakerEnum.CALLER, "нет это не тот голос"),
    MessageInput(SpeakerEnum.ASSISTANT, "Мне жаль."),
    MessageInput(SpeakerEnum.CALLER, "это не то"),
    MessageInput(SpeakerEnum.ASSISTANT, "Понимаю."),
    MessageInput(SpeakerEnum.CALLER, "ничем"),
]


@pytest.mark.parametrize(
    "claimed,kept",
    [
        ([0, 1, 2, 3, 4, 5], [0, 1, 2, 3, 4]),
        ([0, 1, 2, 3, 4], [0, 1, 2, 3, 4]),
        ([0, 1, 2], [0, 1, 2]),
        ([0, 0, 1], [0, 1]),
        ([3, 1, 0], [0, 1, 3]),
        ([7, 8, 9], []),
        ([-1, 0], [0]),
    ],
    ids=[
        "one-past-the-end",
        "exact",
        "short-curve-survives",
        "duplicate",
        "out-of-order",
        "all-past-the-end",
        "negative",
    ],
)
def test_a_mood_point_that_names_a_turn_the_call_never_had_is_dropped(claimed, kept):
    curve = [MoodPoint(score=-1.0, caller_turn_index=index) for index in claimed]

    reconciled = reconcile_mood_curve(curve, HOSTILE_CALL)

    assert [p.caller_turn_index for p in reconciled] == kept


def test_when_the_model_scores_one_turn_twice_the_first_score_is_the_one_kept():
    curve = [
        MoodPoint(score=0.8, caller_turn_index=1),
        MoodPoint(score=-0.9, caller_turn_index=1),
    ]

    reconciled = reconcile_mood_curve(curve, HOSTILE_CALL)

    assert [(p.caller_turn_index, p.score) for p in reconciled] == [(1, 0.8)]


async def test_a_miscounted_curve_reaches_the_call_record_without_its_invented_points(monkeypatch):
    claimed = [MoodPoint(score=0.0, caller_turn_index=i) for i in range(6)]
    analysis = PostCallAnalysis(
        summary="Собеседник отказался продолжать",
        sentiment=SentimentEnum.NEGATIVE,
        sentiment_score=-1.0,
        mood_curve=claimed,
        outcome=CallOutcomeEnum.UNRESOLVED,
        outcome_summary="Спрашивал про возможности — отказался",
        confidence=0.9,
        extracted_data=None,
    )
    result = MagicMock(output=analysis, usage=MagicMock(return_value=RunUsage()))
    monkeypatch.setattr(post_call_agent, "run", AsyncMock(return_value=result))

    analysed = await analyze_post_call(HOSTILE_CALL, EndCallReasonEnum.USER_HANGUP, system_prompt="")

    assert [p.caller_turn_index for p in analysed.mood_curve] == [0, 1, 2, 3, 4]
    assert analysed.sentiment_score == -1.0


async def test_an_extracted_value_nobody_said_never_reaches_the_call_record(monkeypatch):
    analysis = PostCallAnalysis(
        summary="Договорились перезвонить",
        sentiment=SentimentEnum.NEUTRAL,
        sentiment_score=0.0,
        mood_curve=[],
        outcome=CallOutcomeEnum.PARTIAL,
        outcome_summary="Просил перезвонить — договорились",
        confidence=0.8,
        extracted_data=ExtractedData(callback_time="завтра", email="ivan@example.com"),
    )
    result = MagicMock(output=analysis, usage=MagicMock(return_value=RunUsage()))
    monkeypatch.setattr(post_call_agent, "run", AsyncMock(return_value=result))
    conversation = [
        MessageInput(SpeakerEnum.ASSISTANT, "Когда вам перезвонить?"),
        MessageInput(SpeakerEnum.CALLER, "давайте завтра"),
    ]

    analysed = await analyze_post_call(conversation, EndCallReasonEnum.USER_HANGUP, system_prompt="")

    assert analysed.extracted_data == {"callback_time": "завтра"}


async def test_an_amount_the_caller_spoke_in_words_is_still_grounded(monkeypatch):
    analysis = PostCallAnalysis(
        summary="Обещал оплатить",
        sentiment=SentimentEnum.NEUTRAL,
        sentiment_score=0.0,
        mood_curve=[],
        outcome=CallOutcomeEnum.PARTIAL,
        outcome_summary="Долг — обещал оплатить",
        confidence=0.8,
        extracted_data=ExtractedData(promised_payment_amount="15"),
    )
    result = MagicMock(output=analysis, usage=MagicMock(return_value=RunUsage()))
    monkeypatch.setattr(post_call_agent, "run", AsyncMock(return_value=result))
    conversation = [
        MessageInput(SpeakerEnum.ASSISTANT, "Какую сумму внесёте?"),
        MessageInput(SpeakerEnum.CALLER, "пятнадцать тысяч"),
    ]

    analysed = await analyze_post_call(conversation, EndCallReasonEnum.USER_HANGUP, system_prompt="")

    assert analysed.extracted_data == {"promised_payment_amount": "15"}


GROUNDING_CALL = [
    MessageInput(SpeakerEnum.CALLER, "Перезвоните в следующий понедельник в 15:00, пожалуйста."),
    MessageInput(SpeakerEnum.ASSISTANT, "Записал. Куда прислать подтверждение?"),
    MessageInput(SpeakerEnum.CALLER, "На почту ivan собака example точка ru."),
    MessageInput(SpeakerEnum.ASSISTANT, "Готово."),
    MessageInput(SpeakerEnum.CALLER, "И я заплачу пять тысяч рублей до пятницы."),
]


@pytest.mark.parametrize(
    ("field", "value", "kept"),
    [
        ("callback_time", "в следующий понедельник в 15:00", True),
        ("callback_time", "в следующий понедельник", True),
        ("callback_time", "в следующий вторник в 15:00", False),
        ("callback_time", "понедельник 15:00", False),
        ("email", "ivan собака example точка ru", True),
        ("email", "ivan@example.ru", False),
        ("promised_payment_amount", "пять тысяч рублей", True),
        ("promised_payment_amount", "5000 рублей", False),
        ("appointment_type", "следующий понедельник", True),
        ("appointment_type", "перезвоните", True),
    ],
    ids=[
        "whole-phrase-in-one-turn",
        "prefix-of-one-turn",
        "one-word-changed",
        "words-the-caller-never-said-adjacently",
        "dictated-address-as-spoken",
        "address-the-model-assembled",
        "amount-in-the-caller-words",
        "amount-the-model-converted",
        "multi-word-substring",
        "single-word",
    ],
)
def test_an_extracted_value_survives_only_if_one_turn_actually_contains_it(field, value, kept):
    extracted = ExtractedData(**{field: value})

    grounded = reconcile_extracted_data(extracted, GROUNDING_CALL)

    assert grounded == ({field: value} if kept else None)


def test_a_value_stitched_from_two_different_turns_is_not_grounded():
    extracted = ExtractedData(callback_time="в 15:00 на почту ivan")

    assert reconcile_extracted_data(extracted, GROUNDING_CALL) is None


def test_a_fragment_inside_a_longer_word_does_not_ground_a_value():
    conversation = [MessageInput(SpeakerEnum.CALLER, "Запишите меня на понедельничную смену")]

    assert reconcile_extracted_data(ExtractedData(appointment_type="понедельник"), conversation) is None


def test_grounded_fields_survive_alongside_dropped_ones():
    extracted = ExtractedData(callback_time="в следующий понедельник", email="ivan@example.ru")

    assert reconcile_extracted_data(extracted, GROUNDING_CALL) == {"callback_time": "в следующий понедельник"}


def test_the_transcript_numbers_the_caller_turns_the_mood_curve_has_to_cite():
    formatted = _format_transcript(
        [
            MessageInput(SpeakerEnum.CALLER, "Раз"),
            MessageInput(SpeakerEnum.ASSISTANT, "Слушаю"),
            MessageInput(SpeakerEnum.CALLER, "Два"),
        ]
    )

    assert formatted.splitlines() == ["Собеседник #0: Раз", "Ассистент: Слушаю", "Собеседник #1: Два"]
