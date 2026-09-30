import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import orjson
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.ai.agents.callback_extract_agent import ExtractedCallback
from src.ai.agents.control_agent import ControlAction, SideActionEnum
from src.ai.control import ControlOutcome
from src.enums.telephony import CallbackDestinationEnum, CallbackRequestEnum, CallStatusEnum, SpeakerEnum
from src.handlers.call_helpers import control_plane as cp
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.lines import CALLBACK_CANCEL_FAILED_LINE, SpokenLineEnum
from src.handlers.call_helpers.messages import MessageInput
from src.infrastructure.db import db_context
from src.models.call import Call
from tests.handlers._factories import DrivenClock
from tests.handlers._parity import TEAM_LEGS

pytestmark = pytest.mark.usefixtures("parity_boundaries")

CONFIRMED = ExtractedCallback(
    request_turn=2,
    request_state=CallbackRequestEnum.CONFIRMED,
    datetime_iso="2099-01-02T15:00:00",
    destination=CallbackDestinationEnum.CURRENT_LINE,
)
WITHDRAWN = ExtractedCallback(
    request_turn=3,
    request_state=CallbackRequestEnum.WITHDRAWN,
    destination=CallbackDestinationEnum.UNCHANGED,
)
WITHDRAWAL = "Нет, я передумал. Не перезванивайте."


async def consenting_handler(assistant):
    h = TEAM_LEGS[1](clock=DrivenClock()).h
    h.assistant_config = h.assistant_config.model_copy(update={"workspace_id": assistant.workspace_id, "teammates": []})
    h._cp_callback_notice = AsyncMock(return_value=True)
    h._cp_play_reengagement = AsyncMock(return_value=True)
    h._cp_compensate = Mock(wraps=h._cp_compensate)
    async with db_context() as db:
        h.call = Call(
            workspace_id=assistant.workspace_id,
            assistant_id=assistant.id,
            called_number="+70000000001",
            outgoing_number="+70000000002",
            assistant_config=h.assistant_config.model_dump(mode="json"),
        )
        db.add(h.call)
        await db.commit()
    h.state.messages = [
        MessageInput(speaker=SpeakerEnum.CALLER, content="Перезвоните завтра в 15:00"),
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Завтра в 15:00, верно?"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="Да, верно"),
    ]
    h._cp_callback_request_sequence = 0
    h._cp_callback_readback = cp.CallbackReadback(h._cp_callback_terms(CONFIRMED), None, 1, h.state.messages[1].content)
    h._cp_caller_turns = 2
    return h


def gate_the_commit(monkeypatch, parent: Call, status: CallStatusEnum) -> tuple[asyncio.Event, asyncio.Event]:
    original_commit = AsyncSession.commit
    writing, release = asyncio.Event(), asyncio.Event()

    async def gated_commit(db):
        if any(
            isinstance(row, Call) and row.parent_call_id == parent.id and row.status is status
            for row in (*db.new, *db.dirty)
        ):
            writing.set()
            await release.wait()
        await original_commit(db)

    monkeypatch.setattr(AsyncSession, "commit", gated_commit)
    return writing, release


def extractor(monkeypatch) -> AsyncMock:
    extract = AsyncMock(return_value=SimpleNamespace(output=CONFIRMED, usage=None))
    monkeypatch.setattr(cp.callback_extract_agent, "run", extract)
    return extract


async def callback_states(parent: Call) -> list[str]:
    async with db_context() as db:
        rows = list((await db.execute(select(Call).where(Call.parent_call_id == parent.id))).scalars())
    return sorted(row.status.value for row in rows)


async def test_booking_persists_the_read_back_date_when_confirmation_extraction_changes_it(
    committed_billing_assistant, monkeypatch
):
    h = await consenting_handler(committed_billing_assistant)
    promised = h._cp_callback_readback.terms.callback_dt
    extract = extractor(monkeypatch)
    extract.return_value.output = CONFIRMED.model_copy(update={"datetime_iso": "2099-01-01T15:15:00"})

    assert await h._cp_schedule_callback(cp.CallbackConsentEnum.EXTRACTED) is True

    async with db_context() as db:
        child = (await db.scalars(select(Call).where(Call.parent_call_id == h.call.id))).one()
        assert child.scheduled_at == promised
        assert child.called_number == h.call.called_number
        assert child.status is CallStatusEnum.SCHEDULED


def cancellations(h) -> list[str]:
    return [c.args[1] for c in h._cp_compensate.call_args_list if c.args[0] is CompensationEnum.CALLBACK_CANCELLED]


async def withdraw(h, extract: AsyncMock) -> None:
    h._cp_on_caller_speech()
    h.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=WITHDRAWAL))
    extract.return_value = SimpleNamespace(output=WITHDRAWN, usage=None)


async def test_a_withdrawal_spoken_while_the_booking_commits_is_honoured_at_hang_up(
    committed_billing_assistant,
    monkeypatch,
):
    h = await consenting_handler(committed_billing_assistant)
    extract = extractor(monkeypatch)
    writing, release = gate_the_commit(monkeypatch, h.call, CallStatusEnum.SCHEDULED)
    booking = asyncio.create_task(h._cp_schedule_callback(cp.CallbackConsentEnum.CLASSIFIED))
    h._cp_tail_task = booking
    await asyncio.wait_for(writing.wait(), 3)

    await withdraw(h, extract)
    assert h._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is None
    h.state.finalized = True
    await h._cp_close_provider()
    settlement = asyncio.create_task(h._cp_settle_consented_callback())
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(settlement, 3)
    await asyncio.gather(booking, return_exceptions=True)

    assert await callback_states(h.call) == [CallStatusEnum.CANCELLED.value]
    assert h._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is None
    assert cancellations(h) == [f"turn={h._cp_caller_turns}"]


async def test_a_withdrawal_spoken_while_the_booking_commits_is_honoured_on_the_line(
    committed_billing_assistant,
    monkeypatch,
):
    h = await consenting_handler(committed_billing_assistant)
    extract = extractor(monkeypatch)
    writing, release = gate_the_commit(monkeypatch, h.call, CallStatusEnum.SCHEDULED)
    booking = asyncio.create_task(h._cp_schedule_callback(cp.CallbackConsentEnum.CLASSIFIED))
    await asyncio.wait_for(writing.wait(), 3)

    await withdraw(h, extract)
    assert h._cp_callback_booking_in_flight() is True
    cancel = asyncio.create_task(h._cp_cancel_callback())
    await asyncio.sleep(0)
    assert not cancel.done()
    release.set()
    await asyncio.wait_for(booking, 3)
    assert await asyncio.wait_for(cancel, 3) is True

    assert await callback_states(h.call) == [CallStatusEnum.CANCELLED.value]
    assert h._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is None
    assert cancellations(h) == [f"turn={h._cp_caller_turns}"]


async def test_a_booking_that_completes_before_the_withdrawal_is_cancelled_the_same_way(
    committed_billing_assistant,
    monkeypatch,
):
    h = await consenting_handler(committed_billing_assistant)
    extract = extractor(monkeypatch)
    assert await h._cp_schedule_callback(cp.CallbackConsentEnum.CLASSIFIED) is True
    assert await callback_states(h.call) == [CallStatusEnum.SCHEDULED.value]

    await withdraw(h, extract)
    assert await h._cp_cancel_callback() is True

    assert await callback_states(h.call) == [CallStatusEnum.CANCELLED.value]


async def test_a_cancellation_dispatched_by_the_tail_and_the_reconnect_drain_is_confirmed_once(
    committed_billing_assistant,
    monkeypatch,
):
    h = await consenting_handler(committed_billing_assistant)
    extract = extractor(monkeypatch)
    assert await h._cp_schedule_callback(cp.CallbackConsentEnum.CLASSIFIED) is True
    await withdraw(h, extract)
    decided = asyncio.Event()

    async def decision() -> ControlOutcome:
        await decided.wait()
        return ControlOutcome(ControlAction.STAY, None, None, actions=[SideActionEnum.CANCEL_CALLBACK])

    h._control_task = asyncio.create_task(decision())
    writing, release = gate_the_commit(monkeypatch, h.call, CallStatusEnum.CANCELLED)
    tail = asyncio.create_task(h._cp_apply_control_tail(False, True, None, None, "", None))
    drain = asyncio.create_task(h._cp_drain_side_actions())
    await asyncio.sleep(0)
    decided.set()
    await asyncio.wait_for(writing.wait(), 3)
    while extract.await_count < 3:
        await asyncio.sleep(0)
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(asyncio.gather(tail, drain), 3)

    assert await callback_states(h.call) == [CallStatusEnum.CANCELLED.value]
    assert cancellations(h) == [f"turn={h._cp_caller_turns}"]
    said = [c.args[0] for c in h._cp_play_reengagement.await_args_list]
    assert said == [h._cp_spoken_line(SpokenLineEnum.CALLBACK_CANCELLED)]
    assert CALLBACK_CANCEL_FAILED_LINE not in said


async def test_a_withdrawal_older_than_the_booking_does_not_cancel_it_at_hang_up(
    committed_billing_assistant,
    monkeypatch,
):
    h = await consenting_handler(committed_billing_assistant)
    extract = extractor(monkeypatch)
    assert await h._cp_schedule_callback(cp.CallbackConsentEnum.CLASSIFIED) is True
    extract.return_value = SimpleNamespace(
        output=ExtractedCallback(
            request_turn=0,
            request_state=CallbackRequestEnum.WITHDRAWN,
            destination=CallbackDestinationEnum.UNCHANGED,
        ),
        usage=None,
    )
    h.state.finalized = True
    await h._cp_close_provider()

    await h._cp_settle_consented_callback()

    assert await callback_states(h.call) == [CallStatusEnum.SCHEDULED.value]
    assert cancellations(h) == []


async def test_speech_that_lands_during_the_hang_up_extraction_cannot_move_an_older_withdrawal(
    committed_billing_assistant,
    monkeypatch,
):
    h = await consenting_handler(committed_billing_assistant)
    chatter = [
        MessageInput(
            speaker=SpeakerEnum.CALLER if index % 2 == 0 else SpeakerEnum.ASSISTANT, content=f"Реплика {index}"
        )
        for index in range(14)
    ]
    h.state.messages = [
        *chatter,
        MessageInput(speaker=SpeakerEnum.CALLER, content="Перезвоните завтра в 15:00"),
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Завтра в 15:00, верно?"),
        MessageInput(speaker=SpeakerEnum.CALLER, content=WITHDRAWAL),
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Точно не перезванивать завтра в 15:00?"),
        MessageInput(speaker=SpeakerEnum.CALLER, content="Нет, всё-таки перезвоните"),
    ]
    h._cp_callback_request_sequence = 14
    h._cp_callback_readback = cp.CallbackReadback(
        h._cp_callback_terms(CONFIRMED), None, 17, h.state.messages[17].content
    )
    extract = extractor(monkeypatch)
    extract.return_value = SimpleNamespace(output=CONFIRMED.model_copy(update={"request_turn": 18}), usage=None)
    assert await h._cp_schedule_callback(cp.CallbackConsentEnum.CLASSIFIED) is True
    older_withdrawal = WITHDRAWN.model_copy(update={"request_turn": 16})
    late = ["Спасибо", "Всего доброго", "До свидания"]

    async def extract_while_the_last_words_land(prompt, **kwargs):
        captured = orjson.loads(prompt)
        assert captured[16]["content"] == WITHDRAWAL
        assert all(message["content"] not in late for message in captured)
        h.state.messages.extend(MessageInput(speaker=SpeakerEnum.CALLER, content=text) for text in late)
        return SimpleNamespace(output=older_withdrawal, usage=None)

    monkeypatch.setattr(cp.callback_extract_agent, "run", extract_while_the_last_words_land)
    h.state.finalized = True
    await h._cp_close_provider()

    await h._cp_settle_consented_callback()

    assert await callback_states(h.call) == [CallStatusEnum.SCHEDULED.value]
    assert cancellations(h) == []
