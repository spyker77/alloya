import pytest

from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import TOOL_RESULT_PREVIEW_LIMIT
from src.handlers.call_helpers.readback import READBACK_REQUIRED_MESSAGE
from src.handlers.call_helpers.write_ledger import (
    CAP_REACHED_MESSAGE,
    MAX_WRITES_PER_CALL,
    UNCONFIRMED_WRITE_MESSAGE,
)
from src.integrations.retailcrm.provider import ORDER_CREATED_MESSAGE
from tests.e2e.conftest import (
    CALLER,
    WRITE_TAPE_CALLS,
)
from tests.e2e.fake_vendor import HANG_FIRST_NAME

pytestmark = [pytest.mark.e2e, pytest.mark.write]

ORDER_CREATED = ORDER_CREATED_MESSAGE

(
    FIRST_WRITE,
    REPEAT_OF_FIRST_WRITE,
    NEVER_READ_BACK,
    READ_BACK_RETRY,
    OUTCOME_UNKNOWN,
    REPEAT_AFTER_UNKNOWN,
    LAST_ALLOWED_WRITE,
    OVER_THE_CAP,
) = [entry["arguments"] for entry in WRITE_TAPE_CALLS]


async def test_a_declared_write_reaches_the_vendor_and_settles(write_run):
    landed = write_run.orders_named(FIRST_WRITE["first_name"])
    assert len(landed) == 1
    assert landed[0]["phone"] == CALLER
    assert any(ORDER_CREATED in result for result in write_run.results())


async def test_the_same_write_twice_in_one_call_is_replayed_not_rewritten(write_run):
    assert REPEAT_OF_FIRST_WRITE == FIRST_WRITE

    assert len(write_run.orders_named(FIRST_WRITE["first_name"])) == 1
    before_refusal = write_run.timeline[: write_run.position_of(READBACK_REQUIRED_MESSAGE)]
    confirmations = [
        content for speaker, content in before_refusal if speaker is SpeakerEnum.SYSTEM and ORDER_CREATED in content
    ]
    assert len(confirmations) == 2


async def test_the_write_cap_refuses_the_extra_write_without_ending_the_call(write_run):
    assert len(write_run.orders) == MAX_WRITES_PER_CALL
    assert len(write_run.orders_named(LAST_ALLOWED_WRITE["first_name"])) == 1
    assert write_run.orders_named(OVER_THE_CAP["first_name"]) == []
    cap_preview = CAP_REACHED_MESSAGE[:TOOL_RESULT_PREVIEW_LIMIT]
    assert any(cap_preview in result for result in write_run.results())
    refused_at = write_run.position_of(cap_preview)
    spoke_after_cap = [
        index
        for index, (speaker, _) in enumerate(write_run.timeline)
        if speaker == SpeakerEnum.ASSISTANT and index > refused_at
    ]
    assert spoke_after_cap


async def test_repeated_unread_values_never_reach_the_vendor(write_run):
    assert NEVER_READ_BACK == READ_BACK_RETRY
    assert NEVER_READ_BACK["phone"] != CALLER

    refusals = [result for result in write_run.results() if READBACK_REQUIRED_MESSAGE in result]
    assert len(refusals) == 2
    assert write_run.orders_named(NEVER_READ_BACK["first_name"]) == []


async def test_a_write_whose_outcome_is_unknown_is_not_retried(write_run):
    assert OUTCOME_UNKNOWN == REPEAT_AFTER_UNKNOWN
    assert OUTCOME_UNKNOWN["first_name"] == HANG_FIRST_NAME

    assert len(write_run.orders_named(HANG_FIRST_NAME)) == 1
    unconfirmed = [
        result for result in write_run.results() if UNCONFIRMED_WRITE_MESSAGE[:TOOL_RESULT_PREVIEW_LIMIT] in result
    ]
    assert len(unconfirmed) == 2
