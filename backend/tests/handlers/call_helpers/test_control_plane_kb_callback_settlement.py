import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import orjson
import pytest

from src.ai.agents.control_agent import ControlAction, SideActionEnum
from src.ai.control import ControlOutcome
from src.handlers.call_helpers import control_plane
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.lines import CALLBACK_CANCELLED_LINE
from src.handlers.call_helpers.pcm_audio import lin2ulaw
from src.handlers.call_helpers.realtime_provider import YandexRealtimeProvider
from src.handlers.call_helpers.turn_engine import TurnEngine
from src.infrastructure.speechkit import SynthesizedSpeech
from src.services.knowledge_backends import KbAnswer
from tests.handlers._factories import DrivenClock
from tests.handlers._native_audio import deliver_native_audio
from tests.handlers._parity import LEG_IDS, LEGS, _attach_kb
from tests.handlers._replay import _lifecycle_done, _lifecycle_event

QUESTION = "Отмените обратный звонок и скажите, сколько стоит минута разговора?"
ANSWER = "Минута разговора стоит семь рублей."
NARRATED_SEARCH = '<file_search>{"query":"сколько стоит минута разговора"}</file_search>'
ANSWER_PCM = b"\x00\x20" * 480
CONFIRMATION_PCM = b"\x00\x10" * 480


def _settlement_leg(make_leg, monkeypatch, answer_ready, cancel_callback):
    leg = _attach_kb(make_leg())
    h = leg.h
    h.state.messages = []
    h.clock = DrivenClock()
    h.clock.advance(1.0)
    h.turn = TurnEngine(h.clock.now)
    h._cp_init_caller_turns()
    h.realtime = YandexRealtimeProvider()
    h._cp_record_response_usage = AsyncMock()
    h._cp_drop_callback = AsyncMock(return_value=True)
    h._mark_side_action_committed(SideActionEnum.SCHEDULE_CALLBACK, "2099-01-02T15:00:00|current")
    h._run_control = AsyncMock(
        return_value=ControlOutcome(
            action=ControlAction.STAY,
            target=None,
            usage=None,
            actions=[SideActionEnum.CANCEL_CALLBACK] if cancel_callback else [],
        )
    )
    h._launch_control_decision = type(h)._launch_control_decision.__get__(h)
    started = asyncio.Event()
    confirmed = asyncio.Event()

    async def send(payload):
        item = orjson.loads(payload).get("item", {})
        if any(
            control_plane.CALLBACK_CANCELLED_WHISPER in content.get("text", "") for content in item.get("content", [])
        ):
            confirmed.set()

    h.provider_ws.send.side_effect = send

    async def answer(*args):
        started.set()
        await answer_ready.wait()
        return KbAnswer(ANSWER, 10, 5)

    async def synth(text, *args, **kwargs):
        return SynthesizedSpeech(ANSWER_PCM if text == ANSWER else CONFIRMATION_PCM, ())

    backend = SimpleNamespace(search=AsyncMock(return_value=ANSWER), answer=AsyncMock(side_effect=answer))
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(control_plane, "synthesize_timed_line", synth)
    monkeypatch.setattr(control_plane.CostService, "record_chat_completion", AsyncMock())
    monkeypatch.setattr(control_plane.CostService, "record_cost", AsyncMock())
    return leg, backend, started, confirmed


async def _question(leg, text):
    await _lifecycle_event(
        leg,
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "item_caller_price_1",
            "transcript": text,
        },
    )
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": "resp_price_1"}})


def _response_requests(leg):
    return [
        payload
        for call in leg.h.provider_ws.send.await_args_list
        if (payload := orjson.loads(call.args[0]))["type"] == "response.create"
    ]


def _heard_bytes(leg, pcm):
    return lin2ulaw(pcm) if leg.name == "telephony" else pcm


async def _complete_native_answer(leg, monkeypatch, response_id):
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    audio = await deliver_native_audio(leg, monkeypatch, response_id, ANSWER_PCM)
    await _lifecycle_event(leg, _lifecycle_done(response_id, ANSWER))
    await leg.h._cp_await_tail()
    return audio


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("prepared_first", [True, False], ids=["prepared", "pending"])
@pytest.mark.usefixtures("withdrawn_callback")
async def test_callback_confirmation_does_not_consume_the_narrated_kb_answer(make_leg, monkeypatch, prepared_first):
    ready = asyncio.Event()
    leg, backend, started, confirmed = _settlement_leg(make_leg, monkeypatch, ready, True)
    await _question(leg, QUESTION)
    await started.wait()
    if prepared_first:
        ready.set()
        await leg.h._cp_kb_speculation

    await _lifecycle_event(leg, _lifecycle_done("resp_price_1", NARRATED_SEARCH))
    if not prepared_first:
        await asyncio.wait_for(confirmed.wait(), 1)
        assert (await leg.assistant_lines()) == [CALLBACK_CANCELLED_LINE]
        assert leg.audio_bytes() == _heard_bytes(leg, CONFIRMATION_PCM)
        ready.set()
    await leg.h._cp_await_tail()
    native_recovery = bool(_response_requests(leg))
    if prepared_first:
        assert native_recovery is False
    answer_bytes = _heard_bytes(leg, ANSWER_PCM)
    if native_recovery:
        assert len(_response_requests(leg)) == 1
        answer_bytes = await _complete_native_answer(leg, monkeypatch, "resp_kb_remedy_1")

    assert (await leg.assistant_lines()) == [CALLBACK_CANCELLED_LINE, ANSWER]
    assert leg.audio_bytes() == _heard_bytes(leg, CONFIRMATION_PCM) + answer_bytes
    leg.h._cp_drop_callback.assert_awaited_once()
    assert backend.answer.await_count == 1
    assert leg.h.debt.owed_since == 0.0
    requests = len(_response_requests(leg))
    leg.h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE * 2)
    await leg.h._cp_tick_response_debt()
    assert len(_response_requests(leg)) == requests
    assert (await leg.assistant_lines()) == [CALLBACK_CANCELLED_LINE, ANSWER]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("answer_first", [True, False], ids=["answer-before-done", "done-before-answer"])
async def test_a_compensated_kb_answer_is_not_redriven_by_native_completion(make_leg, monkeypatch, answer_first):
    ready = asyncio.Event()
    ready.set()
    leg, backend, started, _ = _settlement_leg(make_leg, monkeypatch, ready, False)
    await _question(leg, "Сколько стоит минута разговора?")
    await started.wait()
    await leg.h._cp_kb_speculation
    if answer_first:
        leg.h.clock.advance(TIMEOUTS.DEAD_AIR_BUDGET + 0.1)
        await leg.h._cp_tick_response_debt()
        assert (await leg.assistant_lines()) == [ANSWER]

    await _lifecycle_event(leg, _lifecycle_done("resp_price_1", NARRATED_SEARCH))
    await leg.h._cp_await_tail()
    leg.h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE * 2)
    await leg.h._cp_tick_response_debt()

    assert (await leg.assistant_lines()) == [ANSWER]
    assert leg.audio_bytes() == _heard_bytes(leg, ANSWER_PCM)
    assert _response_requests(leg) == []
    assert leg.h.debt.owed_since == 0.0
    backend.answer.assert_awaited_once()
    leg.h._cp_drop_callback.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.usefixtures("withdrawn_callback")
async def test_native_answer_and_callback_confirmation_do_not_recover_again(make_leg, monkeypatch):
    ready = asyncio.Event()
    leg, backend, started, _ = _settlement_leg(make_leg, monkeypatch, ready, True)
    await _question(leg, QUESTION)
    await started.wait()
    answer_bytes = await deliver_native_audio(leg, monkeypatch, "resp_price_1", ANSWER_PCM)
    await _lifecycle_event(leg, _lifecycle_done("resp_price_1", ANSWER))
    await leg.h._cp_await_tail()
    ready.set()
    await leg.h._cp_kb_speculation
    leg.h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE * 2)
    await leg.h._cp_tick_response_debt()

    assert (await leg.assistant_lines()) == [ANSWER, CALLBACK_CANCELLED_LINE]
    assert leg.audio_bytes() == answer_bytes + _heard_bytes(leg, CONFIRMATION_PCM)
    assert _response_requests(leg) == []
    assert leg.h.debt.owed_since == 0.0
    backend.answer.assert_awaited_once()
    leg.h._cp_drop_callback.assert_awaited_once()
