import pytest

from src.ai.self_improve import (
    MAX_ACTIVE_GUIDELINES,
    build_enhanced_prompt,
    normalize_guideline,
    should_reflect,
)
from src.enums.telephony import CallOutcomeEnum, SentimentEnum

# should_reflect tests


def test_should_reflect_skips_when_no_conversation():
    assert should_reflect(CallOutcomeEnum.UNRESOLVED, SentimentEnum.NEGATIVE, -0.8, 0) is False
    assert should_reflect(CallOutcomeEnum.UNRESOLVED, SentimentEnum.NEGATIVE, -0.8, 1) is False


@pytest.mark.parametrize("outcome", [CallOutcomeEnum.NO_CONNECTION, CallOutcomeEnum.ERROR])
def test_should_reflect_skips_no_connection_or_error(outcome):
    # Even with bad sentiment, no conversation means nothing to learn
    assert should_reflect(outcome, SentimentEnum.NEGATIVE, -0.8, 10) is False


def test_should_reflect_skips_resolved_with_positive_sentiment():
    assert should_reflect(CallOutcomeEnum.RESOLVED, SentimentEnum.POSITIVE, 0.7, 10) is False


def test_should_reflect_skips_resolved_with_neutral_sentiment():
    assert should_reflect(CallOutcomeEnum.RESOLVED, SentimentEnum.NEUTRAL, 0.0, 10) is False


def test_should_reflect_reflects_resolved_with_negative_sentiment():
    # Success with a frustrated caller is worth learning from
    assert should_reflect(CallOutcomeEnum.RESOLVED, SentimentEnum.NEGATIVE, -0.5, 10) is True


def test_should_reflect_reflects_resolved_with_low_sentiment_score():
    assert should_reflect(CallOutcomeEnum.RESOLVED, None, -0.4, 10) is True


@pytest.mark.parametrize("outcome", [CallOutcomeEnum.PARTIAL, CallOutcomeEnum.UNRESOLVED])
def test_should_reflect_reflects_partial_or_unresolved_regardless_of_sentiment(outcome):
    assert should_reflect(outcome, SentimentEnum.POSITIVE, 0.8, 10) is True
    assert should_reflect(outcome, SentimentEnum.NEGATIVE, -0.8, 10) is True


def test_should_reflect_no_outcome_still_reflects_if_conversation_present():
    # Safety net: missing outcome shouldn't block reflection
    assert should_reflect(None, SentimentEnum.NEGATIVE, -0.5, 10) is True


# build_enhanced_prompt tests


def test_build_enhanced_prompt_no_guidelines_returns_base():
    assert build_enhanced_prompt("Ты помощник.", []) == "Ты помощник."


def test_build_enhanced_prompt_appends_guidelines():
    prompt = build_enhanced_prompt("Ты помощник.", ["Подтверди номер", "Говори коротко"])
    assert "## Усвоенные рекомендации" in prompt
    assert "- Подтверди номер" in prompt
    assert "- Говори коротко" in prompt
    assert prompt.startswith("Ты помощник.")


# normalize_guideline tests


def test_normalize_guideline_lowercases():
    assert normalize_guideline("Ask Caller") == normalize_guideline("ask caller")


def test_normalize_guideline_strips_trailing_period():
    assert normalize_guideline("Ask caller.") == normalize_guideline("Ask caller")


def test_normalize_guideline_strips_whitespace():
    assert normalize_guideline("  Ask caller  ") == "ask caller"


def test_normalize_guideline_detects_near_duplicates():
    a = normalize_guideline("Подтверди номер телефона.")
    b = normalize_guideline("  Подтверди номер телефона  ")
    c = normalize_guideline("подтверди номер телефона")
    assert a == b == c


# Sanity constant check


def test_max_active_guidelines_is_positive():
    assert MAX_ACTIVE_GUIDELINES > 0
