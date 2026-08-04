import asyncio

import pytest

from src.handlers.call_helpers.response_output import CUT_MARKER

pytestmark = [pytest.mark.e2e, pytest.mark.barge]


async def test_a_barged_in_answer_is_persisted_as_cut_not_as_fully_heard(
    seeded_workspace,
    dial_loopback,
    assistant_transcripts,
):
    await dial_loopback(room="e2e-barge")

    seen: list[str] = []
    for _ in range(45):
        seen = await assistant_transcripts(seeded_workspace)
        if any(CUT_MARKER in t for t in seen):
            break
        await asyncio.sleep(1)

    assert any(CUT_MARKER in t for t in seen), (
        f"the caller cut in one audio delta into the answer, so the rest never reached them — yet the "
        f"transcript records the whole sentence. Telephony truncated at the carrier media clock but never "
        f"stored that position, so was_interrupted() was permanently False and every barged-in turn was "
        f"persisted, and fed to sentiment/outcome/reflection, as if it had been heard. assistant messages: {seen}"
    )
