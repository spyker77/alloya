from unittest.mock import AsyncMock, patch

from src.ai.agents.specialty_agent import SPECIALTY_CHARS, DerivedSpecialty, derive_specialty


async def test_empty_prompt_derives_nothing():
    assert await derive_specialty(None) is None
    assert await derive_specialty("   ") is None


async def test_derived_specialty_is_bounded_and_whitespace_normalised():
    long_zone = "запись на приём " * 200
    with patch("src.ai.agents.specialty_agent.specialty_agent.run", new=AsyncMock()) as run:
        run.return_value.output = DerivedSpecialty(specialty=f"  {long_zone}  ")
        specialty = await derive_specialty("Ты — администратор.")
    assert len(specialty) <= SPECIALTY_CHARS
    assert "  " not in specialty


async def test_a_failed_derivation_never_blocks_the_save():
    with patch("src.ai.agents.specialty_agent.specialty_agent.run", new=AsyncMock(side_effect=RuntimeError("down"))):
        assert await derive_specialty("Ты — администратор салона.") is None


async def test_the_bound_never_cuts_mid_word():
    with patch("src.ai.agents.specialty_agent.specialty_agent.run", new=AsyncMock()) as run:
        run.return_value.output = DerivedSpecialty(specialty="запись " * 200)
        specialty = await derive_specialty("Ты — администратор.")
    assert len(specialty) <= SPECIALTY_CHARS
    assert specialty.endswith("запись"), "a mid-word cut feeds the router garbled text for the field routing depends on"
