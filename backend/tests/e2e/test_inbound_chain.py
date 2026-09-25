import pytest

from src.enums.telephony import SpeakerEnum
from tests.e2e.conftest import (
    CHAIN_TAPE_CALLS,
)
from tests.e2e.fake_vendor import KNOWN_CUSTOMER_ID

pytestmark = [pytest.mark.e2e, pytest.mark.chain]


LOOKUP, WRITE = CHAIN_TAPE_CALLS
LOOKUP_NAME, WRITE_NAME = LOOKUP["name"], WRITE["name"]


async def test_a_tool_result_is_followed_by_a_second_tool_call_in_the_same_turn(chain_run):
    lookup_at = chain_run.index_of(SpeakerEnum.TOOL_CALL, LOOKUP_NAME)
    result_at = chain_run.index_of(SpeakerEnum.SYSTEM, f"Результат инструмента {LOOKUP_NAME}")
    write_at = chain_run.index_of(SpeakerEnum.TOOL_CALL, WRITE_NAME)

    assert lookup_at < result_at < write_at
    assert chain_run.caller_turns_before(write_at) == 1


async def test_the_chained_write_reaches_the_vendor_with_the_looked_up_id(chain_run):
    landed = [order for order in chain_run.orders if order.get("firstName") == WRITE["arguments"]["first_name"]]
    assert len(landed) == 1
    assert landed[0].get("customer") == {"id": KNOWN_CUSTOMER_ID}
