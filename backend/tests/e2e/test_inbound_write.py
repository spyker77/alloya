import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

import orjson
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.e2e.caller import BETWEEN_TURNS_SECONDS, speaking_caller
from tests.e2e.conftest import (
    CALLED,
    CALLER,
    FAKE_YANDEX_CONTROL,
    forget_vendor_orders,
    post_shape,
    vendor_orders,
)
from tests.e2e.fake_vendor import HANG_FIRST_NAME
from tests.e2e.fake_yandex import ORDER_TURNS
from tests.e2e.seed import seed_writing_assistant

from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.messages import TOOL_RESULT_PREVIEW_LIMIT
from src.handlers.call_helpers.readback import READBACK_REQUIRED_MESSAGE
from src.handlers.call_helpers.write_ledger import (
    CAP_REACHED_MESSAGE,
    MAX_WRITES_PER_CALL,
    UNCONFIRMED_WRITE_MESSAGE,
)
from src.infrastructure.db import engine
from src.integrations.retailcrm.provider import ORDER_CREATED_MESSAGE
from src.models.call import Call
from src.models.message import Message

logger = logging.getLogger(__name__)

pytestmark = [pytest.mark.e2e, pytest.mark.write]

WRITE_TAPE = Path(__file__).parent / "stack" / "write_tape.json"
ORDER_CREATED = ORDER_CREATED_MESSAGE

TAPE = orjson.loads((Path(__file__).parent / "stack" / "write_tape.json").read_bytes())
(
    FIRST_WRITE,
    REPEAT_OF_FIRST_WRITE,
    NEVER_READ_BACK,
    READ_BACK_RETRY,
    OUTCOME_UNKNOWN,
    REPEAT_AFTER_UNKNOWN,
    OVER_THE_CAP,
) = [entry["arguments"] for entry in TAPE]


@dataclass(frozen=True)
class WriteRun:
    timeline: list[tuple[SpeakerEnum, str]]
    orders: list[dict]

    def results(self) -> list[str]:
        return [content for speaker, content in self.timeline if speaker == SpeakerEnum.SYSTEM]

    def position_of(self, needle: str) -> int:
        return next(i for i, (_, content) in enumerate(self.timeline) if needle in content)

    def orders_named(self, first_name: str) -> list[dict]:
        return [order for order in self.orders if order.get("firstName") == first_name]


async def _timeline(workspace_id) -> list[tuple[SpeakerEnum, str]]:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        rows = await db.execute(
            select(Message.speaker, Message.content)
            .join(Call, Message.call_id == Call.id)
            .where(Call.workspace_id == workspace_id)
            .order_by(Message.sequence)
        )
        return [(speaker, content) for speaker, content in rows.all()]


SETTLE_TIMEOUT_SECONDS = 30
TOOL_RESULT_PREFIX = "Результат инструмента"


def _tape_is_exhausted(timeline: list[tuple[SpeakerEnum, str]]) -> bool:
    contents = [content for _, content in timeline]
    return any(CAP_REACHED_MESSAGE in c for c in contents) and any(ORDER_TURNS[-1] in c for c in contents)


def _tool_in_flight(timeline: list[tuple[SpeakerEnum, str]]) -> bool:
    dispatched = len([1 for speaker, _ in timeline if speaker is SpeakerEnum.TOOL_CALL])
    settled = len([1 for speaker, content in timeline if content.startswith(TOOL_RESULT_PREFIX)])
    return dispatched > settled


async def _await_settled(workspace_id) -> list[tuple[SpeakerEnum, str]]:
    timeline: list[tuple[SpeakerEnum, str]] = []
    for _ in range(SETTLE_TIMEOUT_SECONDS):
        timeline = await _timeline(workspace_id)
        if not _tool_in_flight(timeline) or _tape_is_exhausted(timeline):
            break
        await asyncio.sleep(1)
    return timeline


@pytest.fixture(scope="module")
async def write_run(dial_and_await_room) -> WriteRun:
    writing_workspace = await seed_writing_assistant(CALLED)
    await forget_vendor_orders()
    await post_shape(FAKE_YANDEX_CONTROL, {"script": "orders", "tool_calls": WRITE_TAPE.read_text()})
    try:
        yield await _write_run(writing_workspace, dial_and_await_room)
    finally:
        await post_shape(FAKE_YANDEX_CONTROL, {})


async def _write_run(writing_workspace, dial_and_await_room) -> WriteRun:
    caller_room = "e2e-write"
    assert await dial_and_await_room(room=caller_room)

    timeline: list[tuple[SpeakerEnum, str]] = []
    async with speaking_caller(caller_room, "write-caller") as turn:
        for _ in range(len(ORDER_TURNS)):
            await turn()
            await asyncio.sleep(BETWEEN_TURNS_SECONDS)
            timeline = await _await_settled(writing_workspace)
            if _tape_is_exhausted(timeline):
                break
        for _ in range(SETTLE_TIMEOUT_SECONDS):
            timeline = await _timeline(writing_workspace)
            if _tape_is_exhausted(timeline):
                break
            await asyncio.sleep(1)

    orders = await vendor_orders()
    logger.warning("write run timeline: %s", timeline)
    logger.warning("write run vendor orders: %s", orders)
    return WriteRun(timeline, orders)


async def test_a_declared_write_reaches_the_vendor_and_settles(write_run):
    landed = write_run.orders_named(FIRST_WRITE["first_name"])
    assert len(landed) == 1
    assert landed[0]["phone"] == CALLER
    # A settled ledger entry is what the replay in the next test reads; an unsettled one would hang the repeat.
    assert any(ORDER_CREATED in result for result in write_run.results())


async def test_the_same_write_twice_in_one_call_is_replayed_not_rewritten(write_run):
    assert REPEAT_OF_FIRST_WRITE == FIRST_WRITE

    assert len(write_run.orders_named(FIRST_WRITE["first_name"])) == 1
    confirmations = [result for result in write_run.results() if ORDER_CREATED in result]
    assert len(confirmations) >= 2


async def test_the_write_cap_refuses_the_extra_write_without_ending_the_call(write_run):
    assert len(write_run.orders) == MAX_WRITES_PER_CALL
    assert write_run.orders_named(OVER_THE_CAP["first_name"]) == []
    assert any(CAP_REACHED_MESSAGE in result for result in write_run.results())
    # The caller must still be in a conversation after the refusal, not holding a dead line.
    refused_at = write_run.position_of(CAP_REACHED_MESSAGE)
    spoke_after_cap = [
        index
        for index, (speaker, _) in enumerate(write_run.timeline)
        if speaker == SpeakerEnum.ASSISTANT and index > refused_at
    ]
    assert spoke_after_cap


async def test_an_unconfirmed_value_is_nudged_once_and_the_retry_goes_through(write_run):
    assert NEVER_READ_BACK == READ_BACK_RETRY
    assert NEVER_READ_BACK["phone"] != CALLER

    nudges = [result for result in write_run.results() if READBACK_REQUIRED_MESSAGE in result]
    assert len(nudges) == 1
    landed = write_run.orders_named(NEVER_READ_BACK["first_name"])
    assert len(landed) == 1
    assert landed[0]["phone"] == NEVER_READ_BACK["phone"]


async def test_a_write_whose_outcome_is_unknown_is_not_retried(write_run):
    assert OUTCOME_UNKNOWN == REPEAT_AFTER_UNKNOWN
    assert OUTCOME_UNKNOWN["first_name"] == HANG_FIRST_NAME

    assert len(write_run.orders_named(HANG_FIRST_NAME)) == 1
    unconfirmed = [
        result for result in write_run.results() if UNCONFIRMED_WRITE_MESSAGE[:TOOL_RESULT_PREVIEW_LIMIT] in result
    ]
    assert len(unconfirmed) == 2
