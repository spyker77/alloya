import asyncio
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from src.ai.models import KNOWLEDGE_SEARCH_MODEL
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers import control_plane
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.lines import TOOL_FILLER_LINES
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.pcm_audio import lin2ulaw
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.response_output import (
    ResponseOrigin,
    ResponsePurposeEnum,
    TurnVerdictEnum,
    dead_turn_recovery_command,
)
from src.handlers.call_helpers.state import HeardSourceEnum
from src.infrastructure.speechkit import SpeechWord, StreamingSynthesisUsage, SynthesizedSpeech
from src.integrations.base import IntegrationOutcome
from src.models.cost_event import CostEvent
from tests._transcript import clip_recognizer
from tests.handlers._factories import DrivenClock
from tests.handlers._native_audio import deliver_native_audio
from tests.handlers._parity import TEAM_LEG_IDS as LEG_IDS
from tests.handlers._parity import TEAM_LEGS as LEGS
from tests.handlers._parity import ParityLeg, _assert_lifecycle_history
from tests.handlers._replay import _lifecycle_done, _lifecycle_event
from tests.handlers._turn_replay import spoken_turn

CONTROL_PLANE = "src.handlers.call_helpers.control_plane"
COMPENSATION_LOGGER = "src.handlers.call_helpers.compensation"
STORE_ID = "vs-test"
QUERY = "хорошо а сколько это стоит"
SPECULATED_QUERY = "а сколько минут в тарифе"
FACTS = "Росток — 9 900 ₽ в месяц, 1 000 минут включено."
PROMISED = "Росток — 9 900 ₽ в месяц. Оформлю подключение и пришлю договор."
RECOVERY_PCM = b"\x00\x20" * 480
AUDIBLE_REPLY_PCM = RECOVERY_PCM * 20


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_handoff_announcement_is_history_not_specialist_answer_progress(make_leg, lifecycle_leg, db_session):
    lifecycle = await lifecycle_leg(make_leg)
    leg = ParityLeg(lifecycle.name, lifecycle.h)
    h = leg.h
    await leg.caller_says(QUERY)
    caller = h.state.messages[-1]
    announcement = "С вами продолжит Мария из продаж."
    assert await h._cp_play_prepared_reengagement(
        announcement,
        SynthesizedSpeech(RECOVERY_PCM, ()),
        h._cp_caller_turns,
        HeardSourceEnum.ROUTE_ANNOUNCEMENT,
        ResponsePurposeEnum.CONTROL,
    )
    await h._cp_drain_history()
    spoken = h.state.messages[-1]
    await _assert_lifecycle_history(
        lifecycle, db_session, [(QUERY, caller.audio_offset_ms, None), (announcement, spoken.audio_offset_ms, None)]
    )
    assert leg.audio_bytes()
    assert h._cp_spoken_this_turn() == ""
    assert h.debt.answered_turn != h._cp_caller_turns
    assert h.state.messages[-1].content == announcement


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_answer_progress_uses_owned_history_not_the_last_assistant_row(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    lifecycle = await lifecycle_leg(make_leg)
    leg = ParityLeg(lifecycle.name, lifecycle.h)
    h = leg.h
    await leg.caller_says(QUERY)
    response_id = "resp_owned_price_01"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await deliver_native_audio(leg, monkeypatch, response_id, RECOVERY_PCM)
    await _lifecycle_event(leg, _lifecycle_done(response_id, FACTS))
    await h._cp_drain_history()
    first = h._cp_answer_origin
    assert first is not None and first.history is not None
    assert h._cp_spoken_this_turn() == FACTS
    assert leg.audio_bytes()
    h.clock.advance(1)
    next_session = AsyncMock(reply=None)
    next_session.state.name = "OPEN"
    monkeypatch.setattr(CascadeProvider, "open_session", AsyncMock(return_value=next_session))
    monkeypatch.setattr(h, "_cp_push_session", AsyncMock())
    await h._cp_reconnect_session()
    assert h.provider_ws is next_session
    assert h._cp_spoken_this_turn() == FACTS
    assert await h._cp_play_prepared_reengagement(
        "Секунду, уточняю.",
        SynthesizedSpeech(RECOVERY_PCM, ()),
        h._cp_caller_turns,
        HeardSourceEnum.FILLER,
        ResponsePurposeEnum.CONTROL,
    )
    assert h._cp_spoken_this_turn() == FACTS
    h.debt.continuation_expected = True
    response_id = "resp_owned_continuation_02"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await deliver_native_audio(leg, monkeypatch, response_id, RECOVERY_PCM)
    await _lifecycle_event(leg, _lifecycle_done(response_id, "Включена тысяча минут."))
    await h._cp_drain_history()
    await h._cp_record_response_history(replace(first.history, content="Росток — 9 900 рублей."), first)
    assert h._cp_spoken_this_turn() == "Включена тысяча минут."
    await _assert_lifecycle_history(
        lifecycle, db_session, [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
    )
    generation = h._cp_tool_generation()
    with monkeypatch.context() as scope:
        scope.setattr(h, "_cp_tool_generation", lambda: generation + 1)
        assert h._cp_spoken_this_turn() == ""
    h._cp_on_caller_turn()
    assert h._cp_spoken_this_turn() == ""
    response_id = "resp_owned_next_03"
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await deliver_native_audio(leg, monkeypatch, response_id, RECOVERY_PCM)
    await _lifecycle_event(leg, _lifecycle_done(response_id, "Ответ на следующий вопрос."))
    await h._cp_drain_history()
    delayed = ResponseOrigin(first.generation, first.caller_turn, first.tools, ResponsePurposeEnum.ANSWER)
    await h._cp_record_response_history(
        MessageInput(speaker=SpeakerEnum.ASSISTANT, content="Поздно сохранённая услышанная речь."),
        delayed,
    )
    assert h._cp_spoken_this_turn() == "Ответ на следующий вопрос."
    await _assert_lifecycle_history(
        lifecycle, db_session, [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("stale", ["query", "turn", "store", "generation", "session"])
async def test_a_stale_prefetch_from_another_turn_is_never_reused(make_leg, stale, monkeypatch):
    h = make_leg().h
    h._cp_tool_dispatcher.vector_store_id = STORE_ID
    backend = SimpleNamespace(search=AsyncMock(return_value=FACTS))
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(control_plane.CostService, "record_chat_completion", AsyncMock())
    h._cp_launch_kb_prefetch(QUERY)
    prepared = h._cp_kb_prefetch
    await prepared.task
    backend.search.reset_mock()
    h._cp_kb_prefetch = replace(
        prepared,
        query="совсем другой вопрос" if stale == "query" else QUERY,
        origin=replace(
            prepared.origin,
            caller_turn=prepared.origin.caller_turn - (stale == "turn"),
            generation=prepared.origin.generation - (stale == "generation"),
        ),
        store_id="vs_other_account" if stale == "store" else STORE_ID,
        session=object() if stale == "session" else h.provider_ws,
        task=asyncio.create_task(asyncio.sleep(0, result="нерелевантные куски")),
    )
    try:
        await h._cp_kb_prefetch.task
        assert await h._cp_kb_snippets(QUERY) == FACTS
        backend.search.assert_awaited_once_with(STORE_ID, QUERY)
    finally:
        await h._cp_drain_costs()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_running_retrieval_cannot_return_facts_after_its_destination_changes(make_leg, monkeypatch, subtests):
    monkeypatch.setattr(control_plane.CostService, "record_chat_completion", AsyncMock())

    for change in ("store", "session", "turn", "generation"):
        with subtests.test(change=change):
            h = make_leg().h
            h._cp_tool_dispatcher.vector_store_id = STORE_ID
            entered, release = asyncio.Event(), asyncio.Event()

            async def search(entered, release, store, query):
                assert (store, query) == (STORE_ID, QUERY)
                entered.set()
                await release.wait()
                return FACTS

            monkeypatch.setattr(
                control_plane,
                "get_knowledge_backend",
                partial(SimpleNamespace, search=partial(search, entered, release)),
            )
            lookup = asyncio.create_task(h._cp_kb_snippets_lookup(QUERY))
            try:
                await asyncio.wait_for(entered.wait(), 1)
                if change == "store":
                    h._cp_tool_dispatcher.vector_store_id = "vs_other_account"
                elif change == "session":
                    h.provider_ws = object()
                elif change == "turn":
                    h._cp_on_caller_turn()
                else:
                    h._cp_tool_dispatcher.generation += 1
                release.set()
                assert await lookup == ""
            finally:
                release.set()
                await asyncio.gather(lookup, return_exceptions=True)
                await h._cp_drain_costs()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_retrieved_facts_do_not_wait_for_drained_cost_persistence(make_leg, monkeypatch):
    handler = make_leg().h
    entered, release = asyncio.Event(), asyncio.Event()
    recorded = []

    async def record(*args, **kwargs):
        entered.set()
        await release.wait()
        recorded.append((args, kwargs))

    backend = SimpleNamespace(search=AsyncMock(return_value=FACTS))
    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(control_plane.CostService, "record_chat_completion", record)
    try:
        async with asyncio.timeout(2):
            assert await handler._cp_search_with_cost(STORE_ID, QUERY) == FACTS
            await entered.wait()
            assert not recorded
            drain = asyncio.create_task(handler._cp_drain_costs())
            await asyncio.sleep(0)
            assert not drain.done()
            release.set()
            await drain
        backend.search.assert_awaited_once_with(STORE_ID, QUERY)
        assert recorded == [
            (
                (
                    handler.assistant_config.workspace_id,
                    handler._cp_cost_call_id,
                    CostCategoryEnum.KB_RETRIEVAL,
                    KNOWLEDGE_SEARCH_MODEL,
                    0,
                    0,
                ),
                {"file_search_requests": 1},
            )
        ]
    finally:
        release.set()
        await handler._cp_drain_costs()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_cancelled_dispatched_retrieval_preserves_unknown_cost_but_unstarted_work_does_not(
    make_leg,
    monkeypatch,
    create_call,
    db_session,
):
    call = await create_call()
    handler = make_leg().h
    handler.assistant_config = handler.assistant_config.model_copy(update={"workspace_id": call.workspace_id})
    if hasattr(handler, "call"):
        handler.call = call
    entered = asyncio.Event()

    async def search(store, query):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(control_plane, "get_knowledge_backend", lambda: SimpleNamespace(search=search))
    task = asyncio.create_task(handler._cp_search_with_cost(STORE_ID, QUERY))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await handler._cp_drain_costs()
        rows = (await db_session.scalars(select(CostEvent).where(CostEvent.workspace_id == call.workspace_id))).all()
        assert len(rows) == 1
        assert rows[0].category == CostCategoryEnum.KB_RETRIEVAL
        assert rows[0].source == KNOWLEDGE_SEARCH_MODEL
        assert rows[0].detail["store_id"] == STORE_ID and not rows[0].detail["completed"]
        assert not rows[0].detail["cost_known"] and not rows[0].detail["reconciled_zero"]
        assert rows[0].detail["provider_amount"] is None
        entered.clear()
        unstarted = asyncio.create_task(handler._cp_search_with_cost(STORE_ID, QUERY))
        unstarted.cancel()
        await asyncio.gather(unstarted, return_exceptions=True)
        await handler._cp_drain_costs()
        assert not entered.is_set()
        assert (
            len((await db_session.scalars(select(CostEvent).where(CostEvent.workspace_id == call.workspace_id))).all())
            == 1
        )
        monkeypatch.setattr(
            control_plane,
            "get_knowledge_backend",
            lambda: SimpleNamespace(search=AsyncMock(return_value=FACTS)),
        )
        assert await handler._cp_search_with_cost(STORE_ID, QUERY) == FACTS
        await handler._cp_drain_costs()
        rows = (await db_session.scalars(select(CostEvent).where(CostEvent.workspace_id == call.workspace_id))).all()
        assert len(rows) == 2 and all(row.source == KNOWLEDGE_SEARCH_MODEL for row in rows)
        priced = [row for row in rows if row.detail["cost_known"]]
        assert len(priced) == 1 and priced[0].amount_minor == 30
        assert priced[0].detail["provider_currency"] == "RUB"

    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await handler._cp_drain_costs()


CUT_OFF = "У нас три тарифа. «Росток» — 9 900 рублей в месяц. Второй — «Дерево» за двадцать девять тысяч. Третий — «"


DENIAL = "Точно не подскажу. Могу помочь с чем-то ещё?"


OVERHEARD = "слушай а ты бы сама"
CLARIFICATION = "Я не совсем поняла ваш вопрос. Расскажите чуть подробнее?"


KB_MISS_SPOKEN = "Точно не подскажу. Могу помочь с чем-то ещё?"


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("revoked", [False, True])
async def test_optional_filler_cannot_adopt_speech_prepared_before_revocation(
    make_leg,
    revoked,
    lifecycle_leg,
    db_session,
):
    lifecycle = await lifecycle_leg(make_leg)
    h = lifecycle.h
    leg = ParityLeg(lifecycle.name, h)

    async def synthesize(text, config):
        if revoked:
            asyncio.get_running_loop().call_soon(h._cp_stop_self_speech)
            await asyncio.sleep(0)
        return SynthesizedSpeech(RECOVERY_PCM, ())

    h._cp_synthesize_line = synthesize
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    assert await h._cp_play_filler(TOOL_FILLER_LINES[0]) is (not revoked)
    assert leg.audio_emitted() is (not revoked)
    assert await leg.assistant_lines() == ([] if revoked else [TOOL_FILLER_LINES[0]])
    await _assert_lifecycle_history(
        lifecycle,
        db_session,
        [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("phase", ["synthesis", "playback"])
async def test_optional_filler_never_replaces_existing_speech(make_leg, phase, lifecycle_leg, db_session, monkeypatch):
    team_leg = await lifecycle_leg(make_leg)
    h = team_leg.h
    leg = ParityLeg(team_leg.name, h)
    h._cp_play_reengagement = type(h)._cp_play_reengagement.__get__(h)
    entered, release = asyncio.Event(), asyncio.Event()
    send_audio = h._cp_send_audio_chunk

    async def synth(text, voice, role, sample_rate, timeout, usage):
        attempt = StreamingSynthesisUsage(submitted_characters=len(text))
        usage.attempts.append(attempt)
        if text == FACTS and phase == "synthesis":
            entered.set()
            await release.wait()
        attempt.received_bytes = len(RECOVERY_PCM)
        attempt.completed = True
        return SynthesizedSpeech(RECOVERY_PCM, ())

    async def send(pcm, rate, item_id):
        if phase == "playback" and not entered.is_set():
            entered.set()
            await release.wait()
        return await send_audio(pcm, rate, item_id)

    monkeypatch.setattr(control_plane, "synthesize_timed_line", synth)
    monkeypatch.setattr(control_plane.CostService, "record_cost", AsyncMock())
    monkeypatch.setattr(control_plane.CostService, "record_estimate", AsyncMock())
    h._cp_send_audio_chunk = send
    speech = asyncio.create_task(
        h._cp_play_reengagement(
            FACTS,
            HeardSourceEnum.OFF_BAND_ANSWER,
            ResponsePurposeEnum.ANSWER,
        )
    )
    bridge = None
    try:
        async with asyncio.timeout(2):
            await entered.wait()
            bridge = asyncio.create_task(h._cp_play_filler(TOOL_FILLER_LINES[0]))
            for _ in range(10):
                await asyncio.sleep(0)
            release.set()
            assert await bridge is False
            assert await speech is True
        assert await leg.assistant_lines() == [FACTS]
        assert leg.audio_bytes() == (RECOVERY_PCM if leg.name == "web" else lin2ulaw(RECOVERY_PCM))
        await _assert_lifecycle_history(
            team_leg,
            db_session,
            [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
        )
    finally:
        release.set()
        await asyncio.gather(*(task for task in (speech, bridge) if task is not None), return_exceptions=True)
        await h._cp_drain_history()
        await h._cp_drain_costs()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("answers", [False, True], ids=["silent-retry", "useful-retry"])
async def test_response_retry_has_its_own_quiet_deadline_without_resetting_caller_wait(
    make_leg,
    answers,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    team_leg = await lifecycle_leg(make_leg)
    h = team_leg.h
    leg = ParityLeg(team_leg.name, h)
    h.clock.advance(10)
    h.state.waiting_for_initial_greeting = False
    h._cp_on_caller_turn()
    await h._cp_commit_caller_turn(QUERY, TurnPlacementEnum.NEW_TURN, None, False)
    owed_since = h.debt.owed_since
    h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + 0.1)

    await h._maybe_recover_dead_turn(False, False, TurnVerdictEnum.EMPTY, False)
    assert any(provider_event(call.args[0])["type"] == "response.create" for call in h.provider_ws.send.await_args_list)
    await h._cp_tick_response_debt()
    assert not h._reconnect_requested
    assert h.debt.owed_since == owed_since
    h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE - 0.1)
    await h._cp_tick_response_debt()
    assert not h._reconnect_requested

    if answers:
        response_id = "resp_fresh_retry_01"
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
        await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": FACTS})
        heard = await deliver_native_audio(leg, monkeypatch, response_id, RECOVERY_PCM)
        await _lifecycle_event(leg, _lifecycle_done(response_id, FACTS))
        await h._cp_await_tail()
        assert leg.audio_bytes() == heard
        assert await leg.assistant_lines() == [FACTS]
        await _assert_lifecycle_history(
            team_leg,
            db_session,
            [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages],
        )
    h.clock.advance(0.2)
    await h._cp_tick_response_debt()
    assert h._reconnect_requested is (not answers)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("boundary", ["unchanged", "caller", "assistant", "socket", "failed"])
async def test_reply_ownership_and_attempt_clock_are_registered_before_send_yields(make_leg, boundary):
    leg = make_leg(clock=DrivenClock())
    h = leg.h
    ws = h.provider_ws
    entered, release = asyncio.Event(), asyncio.Event()
    h.clock.advance(10)

    async def send(payload):
        entered.set()
        await release.wait()
        if boundary == "failed":
            raise ConnectionError("response request was not accepted")

    ws.send.side_effect = send
    task = asyncio.create_task(h._cp_redrive_answer(ws, dead_turn_recovery_command()))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert h.turn.last_response_request_monotonic == 10.0
        captured_ws, captured_origin = h._cp_sent_reply
        assert captured_ws is ws
        assert captured_origin.caller_turn == h._cp_caller_turns
        assert captured_origin.generation == h._cp_tool_generation()
        if boundary == "caller":
            h._cp_on_caller_turn()
        elif boundary == "assistant":
            leg.dispatcher.retarget(leg.dispatcher.ctx)
        elif boundary == "socket":
            h.provider_ws = AsyncMock(reply=None)
        h.clock.advance(1)
        release.set()
        await asyncio.wait_for(task, 2)
        assert h.turn.last_response_request_monotonic == 10.0
        assert h._cp_sent_reply is None or h._cp_sent_reply[1] is captured_origin
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("new_total", [True, False], ids=["split-prefix-new-total", "exact-repeat-new-turn"])
async def test_valid_repeated_words_reach_audio_and_history_without_recovery(
    make_leg,
    new_total,
    lifecycle_leg,
    db_session,
    monkeypatch,
):
    team_leg = await lifecycle_leg(make_leg)
    h = team_leg.h
    leg = ParityLeg(team_leg.name, h)
    del h._cp_spawn_control_tail
    h._cp_record_response_usage = AsyncMock()
    unit_price = "Одна лицензия при заказе от десяти штук стоит три тысячи двести рублей."
    correction = "Поправка: нужно четырнадцать лицензий, посчитайте итоговую стоимость."
    question = correction if new_total else "А для четырнадцати какая цена одной лицензии?"
    chunks = ["Одна лицензия при заказе от десяти штук ", "стоит три тысячи двести рублей."]
    if new_total:
        chunks.append(" Общая стоимость четырнадцати лицензий — сорок четыре тысячи восемьсот рублей.")
    expected = []
    heard = b""
    for index, (caller, deltas) in enumerate(
        [("Сколько стоит одна лицензия при покупке тринадцати?", [unit_price]), (question, chunks)]
    ):
        h.clock.advance(5)
        await _lifecycle_event(
            leg,
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "item_id": f"item_caller_repeat_{index}",
                "transcript": caller,
            },
        )
        assert h.state.messages[-1].content == caller
        expected.append((caller, h.state.messages[-1].audio_offset_ms, None))
        response_id = f"resp_repeat_{index}"
        await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
        for part, text in enumerate(deltas):
            await _lifecycle_event(
                leg,
                {
                    "type": "response.output_text.delta",
                    "response_id": response_id,
                    "item_id": f"item_{response_id}",
                    "delta": text,
                },
            )
            pcm = bytes([part + 1, 16]) * 480
            heard += await deliver_native_audio(leg, monkeypatch, response_id, pcm)
            assert leg.audio_bytes() == heard
        done = _lifecycle_done(response_id, "".join(deltas))
        done["response"]["output"][0]["content"][0]["annotations"] = []
        await _lifecycle_event(leg, done)
        await h._cp_await_tail()
        assert h.state.messages[-1].content == "".join(deltas)
        expected.append(("".join(deltas), h.state.messages[-1].audio_offset_ms, None))
        await _assert_lifecycle_history(team_leg, db_session, expected)
        await _lifecycle_event(leg, done)
        await h._cp_await_tail()
        h.clock.advance(TIMEOUTS.PROVIDER_QUIET_DEADLINE + TIMEOUTS.DEAD_AIR_BUDGET + 1)
        await h._cp_tick_response_debt()
        assert leg.audio_bytes() == heard
        await _assert_lifecycle_history(team_leg, db_session, expected)
        assert not leg.recovery_fired()
        assert not leg.truncate_sent()
        assert not h._reconnect_requested
        assert h.debt.owed_since == 0.0


async def _manual_turn(team_leg) -> ParityLeg:
    h = team_leg.h
    h._cp_launch_kb_prefetch = Mock()
    leg = ParityLeg(team_leg.name, h)
    await spoken_turn(h, 2.0, 0.99)
    await leg.caller_says(QUERY)
    return leg


async def _native_reply(leg, monkeypatch, response_id: str, text: str) -> bytes:
    leg.h.clock.advance(0.5)
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": text})
    heard = await deliver_native_audio(leg, monkeypatch, response_id, AUDIBLE_REPLY_PCM)
    await _lifecycle_event(leg, _lifecycle_done(response_id, text))
    return heard


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("delivery", ["delivered", "held", "releasing"])
@pytest.mark.parametrize("narrated", [False, True], ids=["answer", "lookup"])
async def test_cancelled_native_speech_keeps_history_and_usage_without_settling_the_answer(
    make_leg,
    lifecycle_leg,
    db_session,
    monkeypatch,
    delivery,
    narrated,
):
    lifecycle = await lifecycle_leg(make_leg)
    leg = await _manual_turn(lifecycle)
    h = leg.h
    caller_history = [(m.content, m.audio_offset_ms, m.citations) for m in h.state.messages]
    assert [row[0] for row in caller_history] == [QUERY]
    response_id = "resp_cancelled_partial_answer"
    leg.offer_kb_tool()
    text = "Первый тариф стоит 9900 рублей."
    pcm = AUDIBLE_REPLY_PCM * 4
    recognize = clip_recognizer((SpeechWord("Первый", 0, 300), SpeechWord("тариф", 300, 550)))
    monkeypatch.setattr(control_plane, "transcribe_clip", recognize)
    usage = AsyncMock(wraps=h._cp_record_response_usage)
    monkeypatch.setattr(h, "_cp_record_response_usage", usage)
    entered, release = asyncio.Event(), asyncio.Event()
    send = h._cp_send_response_audio

    async def delayed_send(delta):
        entered.set()
        await release.wait()
        return await send(delta)

    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})
    await _lifecycle_event(leg, {"type": "response.output_text.delta", "response_id": response_id, "delta": text})
    h.turn.awaiting_words = delivery != "delivered"
    expected_audio = await deliver_native_audio(leg, monkeypatch, response_id, pcm)
    releasing = None
    if delivery == "releasing":
        monkeypatch.setattr(h, "_cp_send_response_audio", delayed_send)
        h.turn.awaiting_words = False
        releasing = asyncio.create_task(h._cp_release_patience_now())
        await asyncio.wait_for(entered.wait(), 2)
    done = _lifecycle_done(response_id, text)
    if narrated:
        done = _lifecycle_done(response_id, text + '\n<file_search>{"query":"цены"}</file_search>')
    done["response"].update(status="cancelled", status_details={"reason": "turn_detected"})
    try:
        await _lifecycle_event(leg, done)
        release.set()
        if releasing is not None:
            await asyncio.wait_for(releasing, 2)
        elif delivery == "held":
            h.turn.awaiting_words = False
            await h._cp_release_patience_now()
        await h._cp_drain_history()

        assert leg.audio_bytes() == expected_audio
        assert h.debt.answered_turn != h._cp_caller_turns
        assert h._cp_spawn_control_tail.call_args.args[0] is False
        verdict = TurnVerdictEnum.CANCELLED
        assert h._cp_spawn_control_tail.call_args.args[1] is verdict
        usage.assert_awaited_once()
        recognize.assert_called_once()
        origin = h._cp_response_origins[response_id]
        assert origin.history.interrupted
        assert origin.playback.stopped_ms is None
        await _assert_lifecycle_history(
            lifecycle,
            db_session,
            [*caller_history, ("Первый тариф", origin.history.audio_offset_ms, None)],
        )
        await _lifecycle_event(leg, done)
        usage.assert_awaited_once()
        recognize.assert_called_once()
    finally:
        release.set()
        if releasing is not None:
            await releasing


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_a_reply_we_request_for_a_turn_already_answered_stays_silent(make_leg, lifecycle_leg, monkeypatch):
    leg = await _manual_turn(await lifecycle_leg(make_leg))
    h = leg.h

    heard = await _native_reply(leg, monkeypatch, "resp_answer_01", FACTS)
    await h._cp_send_provider(h.provider_ws, {"type": "response.create"})
    await _native_reply(leg, monkeypatch, "resp_requested_again_01", FACTS)
    await h._cp_await_tail()

    assert leg.audio_bytes() == heard


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
@pytest.mark.parametrize("tool_result", [False, True])
async def test_response_creation_during_request_send_cannot_become_an_unsolicited_continuation(
    make_leg,
    lifecycle_leg,
    monkeypatch,
    tool_result,
):
    leg = await _manual_turn(await lifecycle_leg(make_leg))
    h = leg.h
    heard = await _native_reply(leg, monkeypatch, "resp_answer_before_send", FACTS)

    async def provider_responds(payload):
        if provider_event(payload)["type"] == "response.create":
            await _native_reply(leg, monkeypatch, "resp_answer_during_send", FACTS)

    h.provider_ws.send.side_effect = provider_responds
    if tool_result:
        await h._cp_send_tool_response("call_tool_read", "lookup", IntegrationOutcome.read(FACTS), lambda: True)
    else:
        await h._cp_send_provider(h.provider_ws, {"type": "response.create"})
    await h._cp_await_tail()

    assert h.debt.answered_turn == h._cp_caller_turns
    assert leg.audio_bytes() == heard
