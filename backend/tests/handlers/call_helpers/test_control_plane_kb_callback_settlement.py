from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.ai.agents.callback_extract_agent import ExtractedCallback
from src.enums.telephony import CallbackDestinationEnum, CallbackRequestEnum, SpeakerEnum
from src.handlers.call_helpers import control_plane
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.lines import CALLBACK_CANCELLED_LINE
from tests.handlers._factories import run_native_turn
from tests.handlers._parity import LEG_IDS, LEGS, ParityLeg, _assert_lifecycle_history, seed_callback

QUESTION = "Отмените обратный звонок и скажите, сколько стоит минута разговора?"
ANSWER = "Минута разговора стоит семь рублей."
WITHDRAWN_CALLBACK = ExtractedCallback(
    request_turn=0,
    request_state=CallbackRequestEnum.WITHDRAWN,
    destination=CallbackDestinationEnum.UNCHANGED,
).model_dump(mode="json")


async def _settlement_leg(make_leg, lifecycle_leg, native_vendor_seams, monkeypatch):
    lifecycle = await lifecycle_leg(make_leg)
    leg = ParityLeg(lifecycle.name, lifecycle.h)
    h = leg.h
    for name in ("_cp_spawn_control_tail", "_cp_commit_response_history", "_cp_persist_audio_history"):
        if name in vars(h):
            delattr(h, name)
    dispatcher = h.dispatcher if leg.name == "web" else h.tools_executor.dispatcher
    dispatcher.vector_store_id = "vs-parity"
    await leg.caller_says(QUESTION)
    seed_callback(h, "2099-01-02T15:00:00|")
    h._apply_end_decision = AsyncMock(return_value=False)
    native_vendor_seams.prime_prepared_lines(h)
    backend = SimpleNamespace(search=AsyncMock(return_value=ANSWER))
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(control_plane.CostService, "record_chat_completion", AsyncMock())

    async def cancel():
        native_vendor_seams.reply.update(speech=ANSWER, actions=[], callback=None)
        return True

    h._cp_drop_callback = AsyncMock(side_effect=cancel)
    return lifecycle, leg


async def _assert_settled(lifecycle, leg, db_session, lines):
    await leg.h._cp_drain_history()
    assert await leg.assistant_lines() == lines
    assert leg.audio_bytes()
    await _assert_lifecycle_history(
        lifecycle,
        db_session,
        [(m.content, m.audio_offset_ms, m.citations) for m in leg.h.state.messages],
    )
    assert [m.content for m in leg.h.state.messages if m.speaker is SpeakerEnum.CALLER] == [QUESTION]
    assert leg.h.debt.owed_since == 0.0
    leg.h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE * 2)
    leg.h._cp_send_provider = AsyncMock(
        side_effect=AssertionError("A settled native turn cannot request another answer")
    )
    await leg.h._cp_tick_response_debt()
    leg.h._cp_send_provider.assert_not_awaited()
    assert await leg.assistant_lines() == lines


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_callback_confirmation_does_not_consume_the_native_kb_answer(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
    native_vendor_seams,
    withdrawn_callback,
):
    lifecycle, leg = await _settlement_leg(make_leg, lifecycle_leg, native_vendor_seams, monkeypatch)
    native_vendor_seams.reply.update(
        speech="",
        intent="question",
        actions=["cancel_callback"],
        callback=WITHDRAWN_CALLBACK,
    )
    _, events = await run_native_turn(leg.h, b"", [])
    assert len(native_vendor_seams.requests) == 2
    assert sum(event["type"] == "response.done" for event in events) == 2
    assert native_vendor_seams.synthesized == [ANSWER]
    leg.h._cp_drop_callback.assert_awaited_once()
    withdrawn_callback.assert_not_awaited()
    await _assert_settled(lifecycle, leg, db_session, [CALLBACK_CANCELLED_LINE, ANSWER])


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_a_native_kb_answer_is_not_redriven_by_its_completion(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
    native_vendor_seams,
):
    lifecycle, leg = await _settlement_leg(make_leg, lifecycle_leg, native_vendor_seams, monkeypatch)
    native_vendor_seams.reply.update(speech=ANSWER, intent="question", actions=[])
    await run_native_turn(leg.h, b"", [])
    assert len(native_vendor_seams.requests) == 1
    assert native_vendor_seams.synthesized == [ANSWER]
    leg.h._cp_drop_callback.assert_not_awaited()
    await _assert_settled(lifecycle, leg, db_session, [ANSWER])


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_native_answer_and_callback_confirmation_do_not_recover_again(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
    native_vendor_seams,
    withdrawn_callback,
):
    lifecycle, leg = await _settlement_leg(make_leg, lifecycle_leg, native_vendor_seams, monkeypatch)
    native_vendor_seams.reply.update(speech=ANSWER, intent="question", actions=[])
    await run_native_turn(leg.h, b"", [])
    leg.h.debt.continuation_expected = True
    native_vendor_seams.reply.update(
        speech="",
        intent="question",
        actions=["cancel_callback"],
        callback=WITHDRAWN_CALLBACK,
    )
    await run_native_turn(leg.h, b"", [])
    assert len(native_vendor_seams.requests) == 2
    assert native_vendor_seams.synthesized == [ANSWER]
    leg.h._cp_drop_callback.assert_awaited_once()
    withdrawn_callback.assert_not_awaited()
    await _assert_settled(lifecycle, leg, db_session, [ANSWER, CALLBACK_CANCELLED_LINE])
