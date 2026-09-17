import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

import orjson
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.e2e.caller import speaking_caller
from tests.e2e.conftest import (
    CALLED,
    FAKE_YANDEX_CONTROL,
    forget_vendor_orders,
    post_shape,
    vendor_orders,
)
from tests.e2e.fake_vendor import KNOWN_CUSTOMER_ID
from tests.e2e.seed import seed_writing_assistant

from src.enums.telephony import SpeakerEnum
from src.infrastructure.db import engine
from src.models.call import Call
from src.models.message import Message

logger = logging.getLogger(__name__)

pytestmark = [pytest.mark.e2e, pytest.mark.chain]


CHAIN_TAPE = Path(__file__).parent / "stack" / "chain_tape.json"
TAPE = orjson.loads((Path(__file__).parent / "stack" / "chain_tape.json").read_bytes())
LOOKUP, WRITE = TAPE
LOOKUP_NAME, WRITE_NAME = LOOKUP["name"], WRITE["name"]


@dataclass(frozen=True)
class ChainRun:
    timeline: list[tuple[SpeakerEnum, str]]
    orders: list[dict]

    def index_of(self, speaker: SpeakerEnum, needle: str) -> int:
        found = [i for i, (s, c) in enumerate(self.timeline) if s == speaker and needle in c]
        assert found
        return found[0]

    def caller_turns_before(self, index: int) -> int:
        return sum(1 for speaker, _ in self.timeline[:index] if speaker == SpeakerEnum.CALLER)


async def _timeline(workspace_id) -> list[tuple[SpeakerEnum, str]]:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        rows = await db.execute(
            select(Message.speaker, Message.content)
            .join(Call, Message.call_id == Call.id)
            .where(Call.workspace_id == workspace_id)
            .order_by(Message.sequence)
        )
        return [(speaker, content) for speaker, content in rows.all()]


@pytest.fixture(scope="module")
async def chain_run(dial_and_await_room) -> ChainRun:
    writing_workspace = await seed_writing_assistant(CALLED)
    await forget_vendor_orders()
    await post_shape(FAKE_YANDEX_CONTROL, {"script": "orders", "tool_calls": CHAIN_TAPE.read_text()})
    try:
        yield await _chain_run(writing_workspace, dial_and_await_room)
    finally:
        await post_shape(FAKE_YANDEX_CONTROL, {})


async def _chain_run(writing_workspace, dial_and_await_room) -> ChainRun:
    caller_room = "e2e-chain"
    assert await dial_and_await_room(room=caller_room)

    timeline: list[tuple[SpeakerEnum, str]] = []
    async with speaking_caller(caller_room, "chain-caller") as turn:
        await turn()
        for _ in range(90):
            timeline = await _timeline(writing_workspace)
            if any(speaker == SpeakerEnum.TOOL_CALL and WRITE_NAME in content for speaker, content in timeline):
                break
            await asyncio.sleep(1)

    orders = await vendor_orders()
    logger.warning("chain run timeline: %s", timeline)
    logger.warning("chain run vendor orders: %s", orders)
    return ChainRun(timeline, orders)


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
