from pathlib import Path

import pytest

import src.ai.agents
from src.ai.agents.callback_extract_agent import INSTRUCTIONS as CALLBACK_INSTRUCTIONS
from src.ai.agents.kb_qualifier_agent import INSTRUCTIONS as KB_QUALIFIER_INSTRUCTIONS
from src.ai.agents.post_call_agent import INSTRUCTIONS as POST_CALL_INSTRUCTIONS
from src.ai.agents.prompt_guards import TRANSCRIPT_INJECTION_GUARD
from src.ai.agents.reflection_agent import INSTRUCTIONS as REFLECTION_INSTRUCTIONS
from src.ai.agents.specialty_agent import INSTRUCTIONS as SPECIALTY_INSTRUCTIONS
from src.ai.agents.tool_intent_agent import INSTRUCTIONS as TOOL_INTENT_INSTRUCTIONS

TRANSCRIPT_CONSUMERS = {
    "callback_extract_agent": CALLBACK_INSTRUCTIONS,
    "kb_qualifier_agent": KB_QUALIFIER_INSTRUCTIONS,
    "post_call_agent": POST_CALL_INSTRUCTIONS,
    "reflection_agent": REFLECTION_INSTRUCTIONS,
    "specialty_agent": SPECIALTY_INSTRUCTIONS,
    "tool_intent_agent": TOOL_INTENT_INSTRUCTIONS,
}

AGENTS_DIR = Path(src.ai.agents.__file__).parent


@pytest.mark.parametrize("name", sorted(TRANSCRIPT_CONSUMERS))
def test_transcript_consumer_carries_the_injection_guard(name):
    assert TRANSCRIPT_INJECTION_GUARD in TRANSCRIPT_CONSUMERS[name]


def test_every_guard_importer_is_covered_here():
    importers = {
        path.stem
        for path in AGENTS_DIR.glob("*.py")
        if path.stem != "prompt_guards" and "TRANSCRIPT_INJECTION_GUARD" in path.read_text()
    }
    assert importers == set(TRANSCRIPT_CONSUMERS)
