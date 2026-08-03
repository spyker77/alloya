import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

import httpx2
import orjson
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.e2e.conftest import CALLER
from tests.e2e.fake_vendor import HANG_FIRST_NAME, INTROSPECTION_PORT, RECEIVED_PATH
from tests.e2e.fake_yandex import ORDER_TURNS

from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.readback import READBACK_REQUIRED_MESSAGE
from src.handlers.call_helpers.write_ledger import (
    CAP_REACHED_MESSAGE,
    MAX_WRITES_PER_CALL,
    UNCONFIRMED_WRITE_MESSAGE,
)
from src.infrastructure.db import engine
from src.models.call import Call
from src.models.message import Message

logger = logging.getLogger(__name__)

pytestmark = [pytest.mark.e2e, pytest.mark.write]

VENDOR_INTROSPECTION_URL = f"http://fake-vendor:{INTROSPECTION_PORT}{RECEIVED_PATH}"
ORDER_CREATED = "Заказ создан в retailCRM"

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


async def _vendor_orders() -> list[dict]:
    async with httpx2.AsyncClient(timeout=10) as http:
        response = await http.get(VENDOR_INTROSPECTION_URL)
        response.raise_for_status()
        return response.json()["orders"]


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
async def write_run(writing_workspace, dial_loopback) -> WriteRun:
    await dial_loopback(room="e2e-write")

    timeline: list[tuple[SpeakerEnum, str]] = []
    for _ in range(120):
        timeline = await _timeline(writing_workspace)
        contents = [content for _, content in timeline]
        if any(CAP_REACHED_MESSAGE in c for c in contents) and any(ORDER_TURNS[-1] in c for c in contents):
            break
        await asyncio.sleep(1)

    orders = await _vendor_orders()
    logger.warning("write run timeline: %s", timeline)
    logger.warning("write run vendor orders: %s", orders)
    return WriteRun(timeline, orders)


async def test_a_declared_write_reaches_the_vendor_and_settles(write_run):
    landed = write_run.orders_named(FIRST_WRITE["first_name"])
    assert len(landed) == 1, (
        f"the first declared write never reached the vendor — the function_call -> integration dispatch chain "
        f"is broken. vendor received: {write_run.orders}"
    )
    assert landed[0]["phone"] == CALLER, (
        f"the write reached the vendor without the caller's line: the server-side phone injection did not run, "
        f"so the order is unattributable. order: {landed[0]}"
    )
    # A settled ledger entry is what the replay in the next test reads; an unsettled one would hang the repeat.
    assert any(ORDER_CREATED in result for result in write_run.results()), (
        f"the vendor wrote the order but the assistant was never told — the write outcome did not settle. "
        f"tool results seen: {write_run.results()}"
    )


async def test_the_same_write_twice_in_one_call_is_replayed_not_rewritten(write_run):
    assert REPEAT_OF_FIRST_WRITE == FIRST_WRITE, "the tape must repeat the SAME request for this to mean anything"

    assert len(write_run.orders_named(FIRST_WRITE["first_name"])) == 1, (
        f"the caller was charged twice for one request: the identical repeat was dispatched to the vendor "
        f"instead of being replayed from the ledger. vendor received: {write_run.orders}"
    )
    confirmations = [result for result in write_run.results() if ORDER_CREATED in result]
    assert len(confirmations) >= 2, (
        f"the repeat produced no answer at all — a deduped write must still confirm to the model, or the "
        f"assistant is left silent mid-call. tool results seen: {write_run.results()}"
    )


async def test_the_write_cap_refuses_the_extra_write_without_ending_the_call(write_run):
    assert len(write_run.orders) == MAX_WRITES_PER_CALL, (
        f"the vendor received {len(write_run.orders)} requests for a call capped at {MAX_WRITES_PER_CALL} "
        f"writes. vendor received: {write_run.orders}"
    )
    assert write_run.orders_named(OVER_THE_CAP["first_name"]) == [], (
        f"the write past the cap still reached the vendor — the blast cap does not bound a runaway call. "
        f"vendor received: {write_run.orders}"
    )
    assert any(CAP_REACHED_MESSAGE in result for result in write_run.results()), (
        f"the capped write was refused without telling the model why. tool results seen: {write_run.results()}"
    )
    # The caller must still be in a conversation after the refusal, not holding a dead line.
    refused_at = write_run.position_of(CAP_REACHED_MESSAGE)
    spoke_after_cap = [
        index
        for index, (speaker, _) in enumerate(write_run.timeline)
        if speaker == SpeakerEnum.ASSISTANT and index > refused_at
    ]
    assert spoke_after_cap, (
        f"nobody said anything after the cap refusal — the call went silent on a caller who is still on the "
        f"line. timeline: {write_run.timeline}"
    )


async def test_an_unconfirmed_value_is_nudged_once_and_the_retry_goes_through(write_run):
    assert NEVER_READ_BACK == READ_BACK_RETRY, "the tape must retry the SAME request for this to mean anything"
    assert NEVER_READ_BACK["phone"] != CALLER, "a caller-supplied phone, not the ANI — the ANI is never read back"

    nudges = [result for result in write_run.results() if READBACK_REQUIRED_MESSAGE in result]
    assert len(nudges) == 1, (
        f"a phone the assistant never said out loud was written after {len(nudges)} nudges — the gate must "
        f"nudge exactly once and then stop refusing. tool results seen: {write_run.results()}"
    )
    landed = write_run.orders_named(NEVER_READ_BACK["first_name"])
    assert len(landed) == 1, (
        f"the retry after the nudge never reached the vendor — the read-back gate turned into a permanent veto "
        f"and the caller's order was silently dropped. vendor received: {write_run.orders}"
    )
    assert landed[0]["phone"] == NEVER_READ_BACK["phone"]


async def test_a_write_whose_outcome_is_unknown_is_not_retried(write_run):
    assert OUTCOME_UNKNOWN == REPEAT_AFTER_UNKNOWN, "the tape must retry the SAME request for this to mean anything"
    assert OUTCOME_UNKNOWN["first_name"] == HANG_FIRST_NAME, "the vendor only stops answering for this order"

    assert len(write_run.orders_named(HANG_FIRST_NAME)) == 1, (
        f"the timed-out write was sent to the vendor again: the vendor accepted the order and then went quiet, "
        f"so the retry is a second real order the caller never asked for. vendor received: {write_run.orders}"
    )
    unconfirmed = [result for result in write_run.results() if UNCONFIRMED_WRITE_MESSAGE in result]
    assert len(unconfirmed) == 2, (
        f"the model was not told both times that the outcome is unknown and must not be repeated. "
        f"tool results seen: {write_run.results()}"
    )
