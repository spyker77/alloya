from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic_ai.usage import RunUsage

from src.ai.agents.post_call_agent import MoodPoint, PostCallAnalysis, build_post_call_prompt, post_call_agent
from src.ai.call_analyst import (
    OUTCOME_BY_END_REASON,
    _classify_from_metadata,
    _format_transcript,
    analyze_post_call,
)
from src.enums.telephony import CallOutcomeEnum, EndCallReasonEnum, SentimentEnum, SpeakerEnum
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
        "extracted_data": {"product": "widget"},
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
        MessageInput(SpeakerEnum.ASSISTANT, "Hi, can I tell you about our products?"),
        MessageInput(SpeakerEnum.CALLER, "Yes, I'm interested!"),
    ]

    result = await analyze_post_call(messages, end_reason=None, system_prompt="Ты — ассистент магазина.")

    run.assert_awaited_once()  # sentiment + summary + mood + outcome ride ONE call — the transcript is paid once
    assert result.outcome == CallOutcomeEnum.RESOLVED
    assert result.outcome_summary == "Спрашивал про заказ — доставка подтверждена"
    assert result.confidence == 0.85
    assert result.extracted_data == {"product": "widget"}
    assert result.sentiment == SentimentEnum.POSITIVE
    assert result.sentiment_score == 0.7
    assert [p.caller_turn_index for p in result.mood_curve] == [0]
    assert result.usage.input_tokens == 120  # the LLM run's usage is threaded through (→ billing)
    assert result.usage.output_tokens == 45


@pytest.mark.parametrize("error", [Exception("API Error"), TimeoutError()], ids=["generic_exception", "timeout"])
async def test_llm_failure_falls_back_to_metadata(monkeypatch, error):
    monkeypatch.setattr(post_call_agent, "run", AsyncMock(side_effect=error))

    messages = [
        MessageInput(SpeakerEnum.ASSISTANT, "Здравствуйте!"),
        MessageInput(SpeakerEnum.CALLER, "Добрый день."),
    ]

    result = await analyze_post_call(messages, end_reason=EndCallReasonEnum.ERROR, system_prompt="")

    assert result.outcome == CallOutcomeEnum.ERROR
    assert result.sentiment is None  # sentiment is best-effort; the outcome quad must still land
    assert result.usage is None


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
    assert "Собеседник: Добрый день." in captured["prompt"]


def test_prompt_carries_time_and_assistant_context_outside_the_static_prefix():
    prompt = build_post_call_prompt("Собеседник: алло", datetime(2026, 8, 23, 10, 0, tzinfo=UTC), "Ты — портье.")

    assert "2026-08-23 10:00:00 UTC" in prompt
    assert "<инструкции_ассистента>\nТы — портье.\n</инструкции_ассистента>" in prompt
    assert prompt.rstrip().endswith("Проанализируй звонок.")


def test_prompt_omits_the_assistant_block_when_the_prompt_is_blank():
    prompt = build_post_call_prompt("Собеседник: алло", datetime(2026, 8, 23, 10, 0, tzinfo=UTC), "   ")

    assert "<инструкции_ассистента>" not in prompt
