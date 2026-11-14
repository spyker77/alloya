import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import orjson
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.ai.agents.callback_extract_agent import ExtractedCallback
from src.ai.control import ControlOutcome
from src.enums.telephony import (
    CallbackDestinationEnum,
    CallbackRequestEnum,
    CallerIntentEnum,
    CallStatusEnum,
    ControlAction,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
    SideActionEnum,
    SpeakerEnum,
)
from src.handlers.call_helpers import control_plane as cp
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.lines import CALLBACK_CANCEL_FAILED_LINE, SpokenLineEnum
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum
from src.handlers.call_helpers.response_output import ResponseOrigin, ResponsePurposeEnum
from src.handlers.call_helpers.speech_playback import SpeechPlayback
from src.infrastructure.db import db_context
from src.infrastructure.transcription import TranscriptUpdate
from src.models.call import Call
from src.models.message import Message
from src.models.phone_number import PhoneNumber
from tests.handlers._factories import DrivenClock, native_response_created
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
        phone = PhoneNumber(
            workspace_id=assistant.workspace_id,
            phone_number="+70000000002",
            source=PhoneNumberSourceEnum.PROVIDER_RENTED,
            status=PhoneNumberStatusEnum.ACTIVE,
        )
        db.add(phone)
        await db.flush()
        h.call = Call(
            phone_number_id=phone.id,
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
    playback = SpeechPlayback(h._cp_audio_rate, queued_until=h.clock.now() - 1.1)
    playback.sent(bytes(h._cp_audio_rate * 2), playback.queued_until)
    playback.stop(h.clock.now())
    h._cp_response_origins = {
        "resp_callback_readback": ResponseOrigin(
            h._cp_tool_generation(),
            h._cp_caller_turns,
            h._cp_tools,
            ResponsePurposeEnum.CONTROL,
            history=h.state.messages[1],
            history_sequence=1,
            playback=playback,
            audio_admitted=True,
        )
    }
    h._cp_conversation_context().remember_caller_start(2, h.clock.now(), False)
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


async def test_conflicting_confirmation_cannot_persist_an_old_callback_date(committed_billing_assistant, monkeypatch):
    h = await consenting_handler(committed_billing_assistant)
    extractor(monkeypatch)
    changed = CONFIRMED.model_copy(update={"datetime_iso": "2099-01-01T15:15:00"})

    assert (await h._cp_resolve_callback(SideActionEnum.SCHEDULE_CALLBACK, False, ControlAction.STAY, changed)) is False

    async with db_context() as db:
        assert (await db.scalars(select(Call).where(Call.parent_call_id == h.call.id))).one_or_none() is None


def cancellations(h) -> list[str]:
    return [c.args[1] for c in h._cp_compensate.call_args_list if c.args[0] is CompensationEnum.CALLBACK_CANCELLED]


async def withdraw(h, extract: AsyncMock) -> None:
    h._cp_on_caller_speech()
    h.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=WITHDRAWAL))
    extract.return_value = SimpleNamespace(output=WITHDRAWN, usage=None)


@pytest.mark.parametrize("committing", [False, True], ids=["booking-completed", "booking-committing"])
@pytest.mark.parametrize("reply", ["later-withdrawal", "revised-withdrawal", "unchanged"])
async def test_a_withdrawal_spoken_while_the_booking_commits_is_honoured_at_hang_up(
    committed_billing_assistant,
    monkeypatch,
    committing,
    reply,
):
    h = await consenting_handler(committed_billing_assistant)
    messages, h.state.messages = h.state.messages, []
    del h.update_call_messages
    del h._persist_reserved_call_message
    monkeypatch.setattr(h, "_publish_live_transcript", AsyncMock())
    for message in messages:
        await h.update_call_messages(message)
    consent = h.state.messages[2]
    consent_text = consent.content
    item_id = "item_CallbackAdmissionConsent1"
    h._cp_caller_transcript.accept(consent_text, consent_text, (item_id, 0))
    h.clock.advance(1)
    extract = extractor(monkeypatch)
    writing, release = gate_the_commit(monkeypatch, h.call, CallStatusEnum.SCHEDULED)
    booking = asyncio.create_task(
        h._cp_resolve_callback(SideActionEnum.SCHEDULE_CALLBACK, False, ControlAction.STAY, CONFIRMED)
    )
    h._cp_tail_task = booking
    try:
        await asyncio.wait_for(writing.wait(), 3)
        if not committing:
            release.set()
            assert await asyncio.wait_for(booking, 3) is True
        extract.reset_mock()
        if reply == "later-withdrawal":
            await withdraw(h, extract)
        else:
            text = WITHDRAWAL if reply == "revised-withdrawal" else consent_text
            await h._cp_ingest_caller_transcript({"item_id": item_id, "content_index": 0, "transcript": text})
            assert len(h.state.messages) == 3
            assert h.state.messages[2] is consent
            assert consent.content == text
            async with db_context() as db:
                persisted = await db.get(Message, consent.id)
                assert persisted.sequence == 2 and persisted.content == text
            extract.return_value = SimpleNamespace(
                output=WITHDRAWN.model_copy(update={"request_turn": 2}) if reply == "revised-withdrawal" else CONFIRMED,
                usage=None,
            )
        if committing:
            assert h._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is None
        h.state.finalized = True
        await h._cp_close_provider()
        settlement = asyncio.create_task(h._cp_settle_consented_callback())
        await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(settlement, 3)
    finally:
        release.set()
        await asyncio.gather(booking, return_exceptions=True)

    withdrawn = reply != "unchanged"
    expected = CallStatusEnum.CANCELLED if withdrawn else CallStatusEnum.SCHEDULED
    assert await callback_states(h.call) == [expected.value]
    assert (h._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is None) is withdrawn
    assert cancellations(h) == ([f"turn={h._cp_caller_turns}"] if withdrawn else [])
    assert extract.await_count == int(withdrawn)
    await h._cp_settle_consented_callback()
    assert extract.await_count == int(withdrawn)
    assert await callback_states(h.call) == [expected.value]


@pytest.mark.parametrize("replacement", [None, "caller", "socket"])
async def test_a_withdrawal_spoken_while_the_booking_commits_is_honoured_on_the_line(
    committed_billing_assistant,
    monkeypatch,
    replacement,
):
    h = await consenting_handler(committed_billing_assistant)
    extract = extractor(monkeypatch)
    writing, release = gate_the_commit(monkeypatch, h.call, CallStatusEnum.SCHEDULED)
    booking = asyncio.create_task(
        h._cp_resolve_callback(SideActionEnum.SCHEDULE_CALLBACK, False, ControlAction.STAY, CONFIRMED)
    )
    await asyncio.wait_for(writing.wait(), 3)

    await withdraw(h, extract)
    del h._cp_callback_notice
    assert h._cp_callback_booking_in_flight() is True
    cancel = asyncio.create_task(
        h._cp_resolve_callback(
            SideActionEnum.CANCEL_CALLBACK,
            h._cp_caller_intent is CallerIntentEnum.QUESTION,
            ControlAction.STAY,
            WITHDRAWN,
        )
    )
    await asyncio.sleep(0)
    assert not cancel.done()
    extract.reset_mock()
    h._cp_play_reengagement.reset_mock()
    if replacement == "caller":
        h.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content="Нет, оставьте этот перезвон"))
        h._cp_on_accepted_caller_turn()
    elif replacement == "socket":
        h.provider_ws = AsyncMock()
        h.provider_ws.state.name = "OPEN"
    release.set()
    await asyncio.wait_for(booking, 3)
    assert await asyncio.wait_for(cancel, 3) is (replacement is None)

    expected = CallStatusEnum.CANCELLED if replacement is None else CallStatusEnum.SCHEDULED
    assert await callback_states(h.call) == [expected.value]
    assert (h._side_action_value(SideActionEnum.SCHEDULE_CALLBACK) is None) is (replacement is None)
    assert cancellations(h) == ([f"turn={h._cp_caller_turns}"] if replacement is None else [])
    extract.assert_not_awaited()
    assert h._cp_play_reengagement.await_count == int(replacement is None)


@pytest.mark.parametrize("withdrawn", [True, False], ids=["final-withdrawal", "retracted-withdrawal"])
async def test_hang_up_settles_callback_after_final_handover_transcript(
    committed_billing_assistant,
    monkeypatch,
    withdrawn,
):
    h = await consenting_handler(committed_billing_assistant)
    messages, h.state.messages = h.state.messages, []
    del h.update_call_messages
    del h._persist_reserved_call_message
    monkeypatch.setattr(h, "_publish_live_transcript", AsyncMock())
    for message in messages:
        await h.update_call_messages(message)
    extract = extractor(monkeypatch)
    assert await h._cp_resolve_callback(SideActionEnum.SCHEDULE_CALLBACK, False, ControlAction.STAY, CONFIRMED) is True
    assert await callback_states(h.call) == [CallStatusEnum.SCHEDULED.value]

    retained = "Нет, не отменяйте. Всё-таки перезвоните завтра в 15:00."
    partial = retained if withdrawn else WITHDRAWAL
    final = WITHDRAWAL if withdrawn else retained
    await h._commit_handover_transcript(SpeakerEnum.CALLER, 1, TranscriptUpdate(partial, False))
    handover_row = h.state.messages[-1]
    assert handover_row.sequence == 3 and handover_row.content == partial
    assert SpeakerEnum.CALLER in h.handover_offsets

    async def finish_recognition():
        await h._commit_handover_transcript(SpeakerEnum.CALLER, 1, TranscriptUpdate(final, True))

    stream = SimpleNamespace(aclose=AsyncMock(side_effect=finish_recognition), billed_seconds=Mock(return_value=1.0))
    h.handover_transcriber = stream
    snapshots = []

    async def extract_current_transcript(prompt, **kwargs):
        snapshot = orjson.loads(prompt)
        snapshots.append(snapshot)
        assert [row["caller_turn"] for row in snapshot] == [0, 2, 3]
        text = snapshot[-1]["caller"]
        assert text in (WITHDRAWAL, retained)
        output = WITHDRAWN if text == WITHDRAWAL else CONFIRMED.model_copy(update={"request_turn": 3})
        return SimpleNamespace(output=output, usage=None)

    extract.reset_mock()
    extract.side_effect = extract_current_transcript
    h.state.finalized = True

    await asyncio.wait_for(h._drain_call_work(), 3)

    expected = CallStatusEnum.CANCELLED if withdrawn else CallStatusEnum.SCHEDULED
    assert await callback_states(h.call) == [expected.value]
    assert cancellations(h) == ([f"turn={h._cp_caller_turns}"] if withdrawn else [])
    stream.aclose.assert_awaited_once()
    assert h.handover_transcriber is None
    assert SpeakerEnum.CALLER not in h.handover_offsets
    assert len(h.state.messages) == 4 and h.state.messages[3] is handover_row
    assert handover_row.content == final
    async with db_context() as db:
        rows = list(await db.scalars(select(Message).where(Message.call_id == h.call.id).order_by(Message.sequence)))
        assert [row.content for row in rows] == [message.content for message in messages] + [final]
        assert rows[3].id == handover_row.id
    extract.assert_awaited_once()
    assert snapshots == [
        [
            {"assistant": [], "caller_turn": 0, "caller": rows[0].content},
            {"assistant": [rows[1].content], "caller_turn": 2, "caller": rows[2].content},
            {"assistant": [], "caller_turn": 3, "caller": rows[3].content},
        ]
    ]


@pytest.mark.parametrize("queued", [False, True], ids=["replacement-completed", "replacement-committing"])
async def test_a_late_cancellation_cannot_cancel_a_recreated_booking_with_identical_terms(
    committed_billing_assistant,
    monkeypatch,
    queued,
):
    h = await consenting_handler(committed_billing_assistant)
    extractor(monkeypatch)
    assert await h._cp_resolve_callback(SideActionEnum.SCHEDULE_CALLBACK, False, ControlAction.STAY, CONFIRMED)
    original = h._cp_callback_result_notice
    assert await h._cp_drop_booked_callback(original, h._cp_caller_turns) is cp.CallbackCancelEnum.CANCELLED
    assert h._cp_composed_action_state()["callback_confirmation"] is None
    if queued:
        writing, release = gate_the_commit(monkeypatch, h.call, CallStatusEnum.SCHEDULED)
    booking = h._cp_admit_callback(original.terms, None, None)
    if queued:
        await asyncio.wait_for(writing.wait(), 3)
    else:
        assert await booking.task is cp.CallbackBookingEnum.BOOKED
    stale = asyncio.create_task(h._cp_drop_booked_callback(original, h._cp_caller_turns))
    if queued:
        await asyncio.sleep(0)
        assert not stale.done()
        release.set()
    try:
        assert await asyncio.wait_for(stale, 3) is cp.CallbackCancelEnum.SKIPPED
        assert await booking.task is cp.CallbackBookingEnum.BOOKED
        replacement = h._cp_callback_result_notice
        assert replacement is not original and replacement.terms == original.terms
        assert await callback_states(h.call) == [CallStatusEnum.CANCELLED.value, CallStatusEnum.SCHEDULED.value]
        assert h._completed_side_actions == {SideActionEnum.SCHEDULE_CALLBACK: original.receipt}
        assert cancellations(h) == [f"turn={h._cp_caller_turns}"]
    finally:
        if queued:
            release.set()
        await asyncio.gather(booking.task, stale, return_exceptions=True)


@pytest.mark.parametrize("duplicate_at", ["write", "settled"])
async def test_duplicate_native_completion_cancels_and_confirms_once(
    committed_billing_assistant,
    monkeypatch,
    duplicate_at,
):
    h = await consenting_handler(committed_billing_assistant)
    extract = extractor(monkeypatch)
    assert (
        await h._cp_resolve_callback(SideActionEnum.SCHEDULE_CALLBACK, False, ControlAction.STAY, CONFIRMED)
    ) is True
    await withdraw(h, extract)
    del h._cp_callback_notice
    extract.reset_mock()
    response_id = "resp_callback_withdrawal"
    await h._cp_on_response_created(native_response_created(h, response_id))
    origin = h._cp_response_origins[response_id]
    completion = {
        "response": {"id": response_id, "status": "completed", "output": []},
        "control": {
            "action": "stay",
            "target": None,
            "actions": ["cancel_callback"],
            "intent": "other",
            "callback": WITHDRAWN.model_dump(mode="json"),
        },
    }
    writing, release = gate_the_commit(monkeypatch, h.call, CallStatusEnum.CANCELLED)
    await h._cp_finish_response(completion)
    tail = h._cp_tail_task
    decision = origin.control
    assert decision is not None and decision.actions == [SideActionEnum.CANCEL_CALLBACK]
    assert origin.completion_status is CompletionStatusEnum.COMPLETED
    try:
        await asyncio.wait_for(writing.wait(), 3)
        if duplicate_at == "write":
            await h._cp_finish_response(completion)
        release.set()
        await asyncio.wait_for(h._cp_await_tail(), 3)
        if duplicate_at == "settled":
            await h._cp_finish_response(completion)
        assert h._cp_tail_task is tail
        assert origin.control is decision
    finally:
        release.set()
        await h._cp_await_tail()

    assert await callback_states(h.call) == [CallStatusEnum.CANCELLED.value]
    assert cancellations(h) == [f"turn={h._cp_caller_turns}"]
    extract.assert_not_awaited()
    said = [c.args[0] for c in h._cp_play_reengagement.await_args_list]
    assert said == [h._cp_spoken_line(SpokenLineEnum.CALLBACK_CANCELLED)]
    assert CALLBACK_CANCEL_FAILED_LINE not in said
    assert [whisper.text for whisper in h._cp_standing_whispers] == [
        cp.CALLBACK_CANCELLED_WHISPER + cp.CALLBACK_TOLD_SUFFIX
    ]


@pytest.mark.parametrize("later_caller", [False, True], ids=["no-later-caller", "later-caller"])
async def test_a_withdrawal_older_than_the_booking_does_not_cancel_it_at_hang_up(
    committed_billing_assistant,
    monkeypatch,
    later_caller,
):
    h = await consenting_handler(committed_billing_assistant)
    extract = extractor(monkeypatch)
    assert (
        await h._cp_resolve_callback(SideActionEnum.SCHEDULE_CALLBACK, False, ControlAction.STAY, CONFIRMED)
    ) is True
    h.state.messages.append(MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Перезвоним завтра в 15:00"))
    if later_caller:
        h.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content="Спасибо"))
    extract.reset_mock()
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

    assert extract.await_count == int(later_caller)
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
    playback = SpeechPlayback(h._cp_audio_rate, queued_until=h.clock.now() - 1.1)
    playback.sent(bytes(h._cp_audio_rate * 2), playback.queued_until)
    playback.stop(h.clock.now())
    h._cp_response_origins = {
        "resp_callback_readback": ResponseOrigin(
            h._cp_tool_generation(),
            h._cp_caller_turns,
            h._cp_tools,
            ResponsePurposeEnum.CONTROL,
            history=h.state.messages[17],
            history_sequence=17,
            playback=playback,
            audio_admitted=True,
        )
    }
    h._cp_conversation_context().remember_caller_start(18, h.clock.now(), False)
    extract = extractor(monkeypatch)
    extract.return_value = SimpleNamespace(output=CONFIRMED.model_copy(update={"request_turn": 18}), usage=None)
    assert (
        await h._cp_resolve_callback(
            SideActionEnum.SCHEDULE_CALLBACK,
            False,
            ControlAction.STAY,
            extract.return_value.output,
        )
    ) is True
    h.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content="Хорошо"))
    older_withdrawal = WITHDRAWN.model_copy(update={"request_turn": 16})
    late = ["Спасибо", "Всего доброго", "До свидания"]

    async def extract_while_the_last_words_land(prompt, **kwargs):
        captured = orjson.loads(prompt)
        caller_texts = {row["caller_turn"]: row["caller"] for row in captured}
        assert caller_texts[16] == WITHDRAWAL
        assert not set(late).intersection(caller_texts.values())
        h.state.messages.extend(MessageInput(speaker=SpeakerEnum.CALLER, content=text) for text in late)
        return SimpleNamespace(output=older_withdrawal, usage=None)

    extract = AsyncMock(side_effect=extract_while_the_last_words_land)
    monkeypatch.setattr(cp.callback_extract_agent, "run", extract)
    h.state.finalized = True
    await h._cp_close_provider()

    await h._cp_settle_consented_callback()

    extract.assert_awaited_once()
    assert [message.content for message in h.state.messages[-3:]] == late
    assert await callback_states(h.call) == [CallStatusEnum.SCHEDULED.value]
    assert cancellations(h) == []


@pytest.mark.parametrize("change", ["unchanged", "revised", "later", "authority"])
async def test_hangup_reuses_only_the_current_native_callback_interpretation(
    committed_billing_assistant,
    monkeypatch,
    change,
):
    h = await consenting_handler(committed_billing_assistant)
    extract = extractor(monkeypatch)
    assert await h._cp_resolve_callback(SideActionEnum.SCHEDULE_CALLBACK, False, ControlAction.STAY, CONFIRMED)
    h._cp_on_caller_speech()
    h.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content="Заказ отмените, а перезвон оставьте"))
    response_id = "resp_KeptCallbackCurrentInput1"
    await h._cp_on_response_created(native_response_created(h, response_id))
    assert await h._cp_admit_composed_reply(response_id, h._cp_turn_settled()) is not None
    await h._cp_finish_response(
        {
            "response": {"id": response_id, "status": "completed", "output": []},
            "control": {
                "action": "stay",
                "target": None,
                "actions": ["schedule_callback"],
                "intent": "other",
                "callback": CONFIRMED.model_copy(update={"request_turn": 3}).model_dump(mode="json"),
            },
        }
    )
    await h._cp_await_tail()
    assert await callback_states(h.call) == [CallStatusEnum.SCHEDULED.value]
    origin = h._cp_response_origins[response_id]
    assert origin.caller_source == (3, h.state.messages[3].content)
    assert origin.control.callback.request_state is CallbackRequestEnum.CONFIRMED
    extract.reset_mock()
    if change == "revised":
        h.state.messages[3] = replace(h.state.messages[3], content=WITHDRAWAL)
    elif change == "later":
        h.state.messages.append(MessageInput(speaker=SpeakerEnum.CALLER, content=WITHDRAWAL))
        h._cp_on_accepted_caller_turn()
    elif change == "authority":
        origin.generation -= 1
    extracted = CONFIRMED if change == "authority" else WITHDRAWN
    extract.return_value = SimpleNamespace(
        output=extracted.model_copy(update={"request_turn": len(h.state.messages) - 1}),
        usage=None,
    )
    h.state.finalized = True

    await h._cp_settle_consented_callback()

    cancelled = change in ("revised", "later")
    expected = CallStatusEnum.CANCELLED if cancelled else CallStatusEnum.SCHEDULED
    assert await callback_states(h.call) == [expected.value]
    assert extract.await_count == int(change != "unchanged")


@pytest.mark.parametrize(
    "latest", ["current", "tts-failed", "failed-without-control", "cancelled", "actionless", "invalid-source"]
)
async def test_hangup_reuses_withdrawal_but_never_an_older_native_decision(
    committed_billing_assistant,
    monkeypatch,
    latest,
):
    h = await consenting_handler(committed_billing_assistant)
    extract = extractor(monkeypatch)
    assert await h._cp_resolve_callback(SideActionEnum.SCHEDULE_CALLBACK, False, ControlAction.STAY, CONFIRMED)
    await withdraw(h, extract)
    original_commit = AsyncSession.commit

    async def failed_cancel_commit(db):
        if any(isinstance(row, Call) and row.status is CallStatusEnum.CANCELLED for row in db.dirty):
            raise ConnectionError("Synthetic cancellation persistence failure")
        await original_commit(db)

    monkeypatch.setattr(AsyncSession, "commit", failed_cancel_commit)
    response_id = "resp_WithdrawCallbackCurrentInput1"
    await h._cp_on_response_created(native_response_created(h, response_id))
    assert await h._cp_admit_composed_reply(response_id, h._cp_turn_settled()) is not None
    await h._cp_finish_response(
        {
            "response": {"id": response_id, "status": "completed", "output": []},
            "control": {
                "action": "stay",
                "target": None,
                "actions": ["cancel_callback"],
                "intent": "other",
                "callback": WITHDRAWN.model_dump(mode="json"),
            },
        }
    )
    await h._cp_await_tail()
    assert await callback_states(h.call) == [CallStatusEnum.SCHEDULED.value]
    origin = h._cp_response_origins[response_id]
    assert origin.control.callback == WITHDRAWN
    monkeypatch.setattr(AsyncSession, "commit", original_commit)
    if latest == "tts-failed":
        origin.completion_status = CompletionStatusEnum.FAILED
    elif latest != "current":
        newest = replace(origin)
        h._cp_response_origins["resp_WithdrawCallbackNewestInput2"] = newest
        if latest == "cancelled":
            newest.completion_status = CompletionStatusEnum.CANCELLED
        elif latest == "failed-without-control":
            newest.completion_status = CompletionStatusEnum.FAILED
            newest.control = None
        elif latest == "actionless":
            newest.control = ControlOutcome(ControlAction.STAY, None, None)
        else:
            newest.control = replace(origin.control, callback=WITHDRAWN.model_copy(update={"request_turn": 1}))
    extract.reset_mock()
    h.state.finalized = True

    await h._cp_settle_consented_callback()

    assert await callback_states(h.call) == [CallStatusEnum.CANCELLED.value]
    assert extract.await_count == int(latest not in ("current", "tts-failed"))
