from types import SimpleNamespace

from src.ai.agents.callback_extract_agent import INSTRUCTIONS as CALLBACK_INSTRUCTIONS
from src.ai.agents.email_compose_agent import ComposedEmail, ComposeDeps, build_instructions
from src.ai.agents.message_extract_agent import INSTRUCTIONS as MESSAGE_INSTRUCTIONS
from src.ai.agents.outcome_agent import INSTRUCTIONS as OUTCOME_INSTRUCTIONS
from src.ai.agents.prompt_guards import TRANSCRIPT_INJECTION_GUARD
from src.ai.agents.reflection_agent import INSTRUCTIONS as REFLECTION_INSTRUCTIONS
from src.ai.agents.sentiment_agent import INSTRUCTIONS as SENTIMENT_INSTRUCTIONS


def test_composed_email_defaults():
    e = ComposedEmail(should_send=False)
    assert (e.email, e.subject, e.body) == (None, None, None)


def test_build_instructions_injects_business_context():
    ctx = SimpleNamespace(deps=ComposeDeps(business_context="  Салон «Локон». Стрижка 1500 рублей.  "))
    text = build_instructions(ctx)
    assert "Стрижка 1500 рублей." in text  # facts are what the composer must ground on
    assert "<контекст_компании>" in text and "НИКОГДА не выдумывай" in text  # the anti-hallucination guardrail


def test_all_transcript_consumers_carry_the_injection_guard():
    ctx = SimpleNamespace(deps=ComposeDeps(business_context="x"))
    assert TRANSCRIPT_INJECTION_GUARD in build_instructions(ctx)
    for instructions in (
        CALLBACK_INSTRUCTIONS,
        MESSAGE_INSTRUCTIONS,
        REFLECTION_INSTRUCTIONS,
        OUTCOME_INSTRUCTIONS,
        SENTIMENT_INSTRUCTIONS,
    ):
        assert TRANSCRIPT_INJECTION_GUARD in instructions
