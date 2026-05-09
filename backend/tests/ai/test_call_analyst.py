from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic_ai import RunContext

from src.ai.agents.outcome_agent import OutcomeDeps, OutcomeResult, build_instructions, outcome_agent
from src.ai.agents.sentiment_agent import SentimentResult, sentiment_agent
from src.ai.call_analyst import (
    _classify_from_metadata,
    _format_transcript,
    analyze_sentiment,
    classify_call_outcome,
)
from src.enums.telephony import CallOutcomeEnum, SentimentEnum, SpeakerEnum
from src.handlers.call_helpers.messages import MessageInput


@pytest.mark.parametrize(
    "messages,expected_in_output,expected_not_in_output",
    [
        ([], ["Разговор не зафиксирован"], []),
        ([MessageInput(SpeakerEnum.CALLER, "Hello")], ["Собеседник: Hello"], []),
        ([MessageInput(SpeakerEnum.ASSISTANT, "Hi")], ["Ассистент: Hi"], []),
        (
            [MessageInput(SpeakerEnum.SYSTEM, "Call started"), MessageInput(SpeakerEnum.CALLER, "Hello")],
            ["Собеседник: Hello"],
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
    "answered_by,end_reason,expected_outcome,expected_summary_fragment",
    [
        ("machine_start", None, CallOutcomeEnum.NO_CONNECTION, "Автоответчик"),
        ("voicemail", None, CallOutcomeEnum.NO_CONNECTION, "Автоответчик"),
        ("fax", None, CallOutcomeEnum.NO_CONNECTION, "Факс"),
        (None, "voicemail_detected", CallOutcomeEnum.NO_CONNECTION, "Автоответчик"),
        (None, "timeout", CallOutcomeEnum.ERROR, "таймауту"),
        (None, "silence_timeout", CallOutcomeEnum.ERROR, "таймауту"),
        (None, "error_occurred", CallOutcomeEnum.ERROR, "Техническая"),
        (None, None, CallOutcomeEnum.NO_CONNECTION, "не ответил"),
        ("human", None, CallOutcomeEnum.NO_CONNECTION, "не ответил"),
    ],
)
def test_classify_from_metadata(answered_by, end_reason, expected_outcome, expected_summary_fragment):
    outcome, summary = _classify_from_metadata(answered_by, end_reason)
    assert outcome == expected_outcome
    assert expected_summary_fragment in summary


async def test_classify_call_outcome_no_conversation_uses_metadata():
    messages = [MessageInput(SpeakerEnum.SYSTEM, "Call started")]

    result = await classify_call_outcome(
        messages,
        answered_by="voicemail",
        end_reason=None,
        system_prompt="",
    )

    assert result is not None
    assert result.outcome.outcome == CallOutcomeEnum.NO_CONNECTION
    assert result.outcome.confidence == 1.0
    assert "Автоответчик" in result.outcome.summary
    assert result.usage is None  # rule-based path, no LLM call


async def test_classify_call_outcome_with_conversation_uses_llm(monkeypatch):
    mock_result = MagicMock(
        output=OutcomeResult(
            outcome=CallOutcomeEnum.RESOLVED,
            summary="Клиент подтвердил заказ и оплатит при получении",
            confidence=0.85,
            extracted_data={"product": "widget"},
        )
    )
    monkeypatch.setattr(outcome_agent, "run", AsyncMock(return_value=mock_result))

    messages = [
        MessageInput(SpeakerEnum.ASSISTANT, "Hi, can I tell you about our products?"),
        MessageInput(SpeakerEnum.CALLER, "Yes, I'm interested!"),
    ]

    result = await classify_call_outcome(
        messages,
        answered_by="human",
        end_reason=None,
        system_prompt="",
    )

    assert result is not None
    assert result.outcome.outcome == CallOutcomeEnum.RESOLVED
    assert result.outcome.confidence == 0.85
    assert result.outcome.summary == "Клиент подтвердил заказ и оплатит при получении"
    assert result.outcome.extracted_data == {"product": "widget"}
    assert result.usage is not None  # LLM path returns usage


@pytest.mark.parametrize("error", [Exception("API Error"), TimeoutError()], ids=["generic_exception", "timeout"])
async def test_classify_call_outcome_llm_fails_falls_back_to_metadata(monkeypatch, error):
    monkeypatch.setattr(outcome_agent, "run", AsyncMock(side_effect=error))

    messages = [
        MessageInput(SpeakerEnum.ASSISTANT, "Hello"),
        MessageInput(SpeakerEnum.CALLER, "Hi"),
    ]

    result = await classify_call_outcome(
        messages,
        answered_by=None,
        end_reason="user_hangup",
        system_prompt="",
    )

    # Falls back to metadata classification. "user_hangup" matches no special
    # pattern so we land in the default NO_CONNECTION bucket.
    assert result is not None
    assert result.outcome.outcome == CallOutcomeEnum.NO_CONNECTION
    assert result.usage is None  # fallback path, no LLM usage


async def test_classify_call_outcome_short_conversation_uses_metadata():
    # Only one conversation message → skip LLM, use metadata.
    messages = [MessageInput(SpeakerEnum.CALLER, "Hello?")]

    result = await classify_call_outcome(
        messages,
        answered_by=None,
        end_reason="timeout",
        system_prompt="",
    )

    assert result is not None
    assert result.outcome.outcome == CallOutcomeEnum.ERROR
    assert result.usage is None  # rule-based path


def test_outcome_agent_build_instructions():
    test_time = datetime(2025, 6, 15, 14, 30, 0, tzinfo=UTC)
    deps = OutcomeDeps(current_time=test_time, system_prompt="")
    ctx = MagicMock(spec=RunContext)
    ctx.deps = deps

    instructions = build_instructions(ctx)

    assert "2025-06-15 14:30:00" in instructions
    for bucket in ("resolved", "partial", "unresolved", "no_connection", "error"):
        assert bucket in instructions
    assert isinstance(instructions, str)
    assert len(instructions) > 100
    # Empty system_prompt → no assistant context block.
    assert "Инструкции ассистента:" not in instructions


def test_outcome_agent_build_instructions_includes_system_prompt():
    deps = OutcomeDeps(
        current_time=datetime(2025, 6, 15, 14, 30, 0, tzinfo=UTC),
        system_prompt="  Запиши клиента к парикмахеру. Не предлагай скидки.  ",
    )
    ctx = MagicMock(spec=RunContext)
    ctx.deps = deps

    instructions = build_instructions(ctx)

    assert "Инструкции ассистента:" in instructions
    assert "Запиши клиента к парикмахеру. Не предлагай скидки." in instructions
    # Surrounding whitespace stripped.
    assert "Инструкции ассистента:\n---\nЗапиши" in instructions


async def test_analyze_sentiment_too_few_messages():
    # Only one conversation message (system messages are filtered out).
    messages = [MessageInput(SpeakerEnum.SYSTEM, "Call started"), MessageInput(SpeakerEnum.CALLER, "Hello")]

    result = await analyze_sentiment(messages)

    assert result is None


async def test_analyze_sentiment_successful(monkeypatch):
    mock_output = SentimentResult(
        summary="Customer asked about menu and was satisfied.",
        sentiment=SentimentEnum.POSITIVE,
        sentiment_score=0.8,
        mood_curve=[],
    )
    mock_result = MagicMock()
    mock_result.output = mock_output
    mock_result.usage.return_value = MagicMock(input_tokens=200, output_tokens=80)
    monkeypatch.setattr(sentiment_agent, "run", AsyncMock(return_value=mock_result))

    messages = [
        MessageInput(SpeakerEnum.ASSISTANT, "Welcome! How can I help?"),
        MessageInput(SpeakerEnum.CALLER, "What's on the menu today?"),
    ]

    result = await analyze_sentiment(messages)

    assert result is not None
    assert result.result.sentiment == SentimentEnum.POSITIVE
    assert result.result.sentiment_score == 0.8
    assert result.result.summary == "Customer asked about menu and was satisfied."
    assert result.usage is not None


@pytest.mark.parametrize("error", [Exception("API Error"), TimeoutError()], ids=["generic_exception", "timeout"])
async def test_analyze_sentiment_errors_return_none(monkeypatch, error):
    monkeypatch.setattr(sentiment_agent, "run", AsyncMock(side_effect=error))

    messages = [MessageInput(SpeakerEnum.ASSISTANT, "Hello"), MessageInput(SpeakerEnum.CALLER, "Hi there")]

    result = await analyze_sentiment(messages)

    assert result is None


async def test_analyze_sentiment_filters_non_conversation_messages(monkeypatch):
    messages = [
        MessageInput(SpeakerEnum.SYSTEM, "Call started"),
        MessageInput(SpeakerEnum.TOOL_CALL, "lookup_order"),
        MessageInput(SpeakerEnum.CALLER, "Help me"),
    ]

    # Only 1 conversation message after filtering → should return None without calling the agent.
    result = await analyze_sentiment(messages)

    assert result is None
