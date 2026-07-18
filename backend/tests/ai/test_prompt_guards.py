from pathlib import Path

import pytest

from src.ai.agents.callback_extract_agent import INSTRUCTIONS as CALLBACK_INSTRUCTIONS
from src.ai.agents.outcome_agent import INSTRUCTIONS as OUTCOME_INSTRUCTIONS
from src.ai.agents.prompt_guards import TRANSCRIPT_INJECTION_GUARD
from src.ai.agents.reflection_agent import INSTRUCTIONS as REFLECTION_INSTRUCTIONS
from src.ai.agents.sentiment_agent import INSTRUCTIONS as SENTIMENT_INSTRUCTIONS

TRANSCRIPT_CONSUMERS = {
    "callback_extract_agent": CALLBACK_INSTRUCTIONS,
    "outcome_agent": OUTCOME_INSTRUCTIONS,
    "reflection_agent": REFLECTION_INSTRUCTIONS,
    "sentiment_agent": SENTIMENT_INSTRUCTIONS,
}

AGENTS_DIR = Path(__file__).resolve().parents[2] / "src" / "ai" / "agents"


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
