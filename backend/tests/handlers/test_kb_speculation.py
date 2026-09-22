import asyncio
import base64
import logging
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import orjson
import pytest
from pydantic_ai.usage import RunUsage
from tests.handlers._factories import DrivenClock, make_web_handler

from src.ai.agents.kb_answer_agent import KbAnswerKindEnum, KbAnswerVerdict
from src.enums.telephony import SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.constants import CallTimeouts
from src.infrastructure.speechkit import SynthesizedSpeech
from src.services.knowledge_backends import KbAnswer


@pytest.fixture
def kb_web_handler():
    @contextmanager
    def _open(answer, store_id="vs-test", search="Балаяж — 6 000 ₽, занимает около трёх часов."):
        handler = make_web_handler(clock=DrivenClock())
        handler.dispatcher = SimpleNamespace(vector_store_id=store_id, generation=0)
        handler.provider_ws = AsyncMock()
        handler.provider_ws.state.name = "OPEN"
        handler._cp_synthesize_line = AsyncMock(return_value=SynthesizedSpeech(b"\x00\x00", ()))
        handler._cp_play_prepared_reengagement = AsyncMock(return_value=True)
        handler._cp_play_reengagement = AsyncMock(return_value=True)
        backend = AsyncMock()
        backend.search = AsyncMock(return_value=search)
        backend.answer = answer if callable(answer) else AsyncMock(return_value=KbAnswer(answer))
        with (
            patch("src.handlers.call_helpers.control_plane.get_knowledge_backend", return_value=backend),
            patch("src.handlers.call_helpers.control_plane.CostService.record_chat_completion", new_callable=AsyncMock),
        ):
            yield handler, backend

    return _open


COMPENSATION_LOGGER = "src.handlers.call_helpers.compensation"
QUERY = "сколько стоит сложное окрашивание балаяж"
ANSWER = "Балаяж стоит шесть тысяч рублей и занимает около трёх часов."


async def _drain(rounds: int = 30) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)


def _generation(text: str) -> control_plane_module.KbGeneration:
    async def allowed() -> bool:
        return True

    return control_plane_module.KbGeneration(KbAnswer(text), 100, asyncio.create_task(allowed()))


def _start_turn(handler) -> tuple[int, float]:
    handler.clock.advance(10.0)
    handler._cp_on_caller_turn()
    handler._cp_launch_kb_prefetch(QUERY)
    handler._cp_launch_kb_speculation(QUERY)
    return handler._cp_caller_turns, handler.debt.owed_since


def _spoken(handler) -> list[str]:
    return [call.args[0] for call in handler._cp_play_prepared_reengagement.await_args_list]


def _sent_types(handler) -> list[str]:
    return [orjson.loads(call.args[0]).get("type") for call in handler.provider_ws.send.call_args_list]


def _compensations(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if "COMPENSATION" in record.getMessage()]


def _outcomes(caplog) -> list[str]:
    return [m.split("outcome=", 1)[1].split()[0] for m in _compensations(caplog) if "kb_speculative_answer" in m]


def _sources(caplog) -> list[str]:
    return [
        m.split("source=", 1)[1].split()[0]
        for m in _compensations(caplog)
        if "kb_off_band_answer" in m and "source=" in m
    ]


async def test_a_knowledge_hit_prepares_a_grounded_answer_while_the_model_thinks(kb_web_handler):
    with kb_web_handler(answer=ANSWER) as (handler, backend):
        _start_turn(handler)
        await _drain()

        prepared = handler._cp_kb_speculation.result()

    backend.answer.assert_awaited_once()
    assert prepared is not None
    assert prepared[0].answer.text == ANSWER
    assert prepared[1].data == b"\x00\x00"
    assert _spoken(handler) == []


async def test_native_audio_arriving_first_abandons_the_speculation(kb_web_handler, caplog):
    with kb_web_handler(answer=ANSWER) as (handler, backend):

        async def native_wins(*_a, **_k):
            handler.turn.mark_audio_out()
            return KbAnswer(ANSWER)

        backend.answer = AsyncMock(side_effect=native_wins)
        _start_turn(handler)
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            await _drain()
            delivered = await handler._cp_deliver_speculation(handler.provider_ws, QUERY, "dead_air")

    assert handler._cp_kb_speculation.result() is None
    assert delivered is False
    handler._cp_synthesize_line.assert_not_awaited()
    assert _spoken(handler) == []
    assert _outcomes(caplog) == ["native_won"]


async def test_the_dead_air_budget_speaks_the_prepared_answer_and_condemns_the_native_response(kb_web_handler, caplog):
    with kb_web_handler(answer=ANSWER) as (handler, _):
        turn, _ = _start_turn(handler)
        handler.turn.response_in_flight = True
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            await handler._cp_settle_response_debt()

    assert _spoken(handler) == [ANSWER]
    assert handler.turn.condemn_response is True
    assert handler.debt.answered_turn == turn
    assert handler.debt.owed_since == 0.0
    assert _sources(caplog) == ["speculative:dead_air"]
    assert "conversation.item.create" in _sent_types(handler)


async def test_a_speculation_that_is_still_preparing_is_spoken_as_soon_as_it_lands(kb_web_handler):
    release = asyncio.Event()

    async def slow_answer(*_a, **_k):
        await release.wait()
        return KbAnswer(ANSWER)

    with kb_web_handler(answer=AsyncMock(side_effect=slow_answer)) as (handler, _):
        turn, _ = _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        await handler._cp_settle_response_debt()
        handler._cp_play_reengagement.assert_not_awaited()

        release.set()
        await _drain()
        await handler._cp_settle_response_debt()

    assert _spoken(handler) == [ANSWER]
    assert handler.debt.answered_turn == turn


async def test_a_narrated_search_takes_the_prepared_answer_without_a_filler(kb_web_handler):
    with kb_web_handler(answer=ANSWER) as (handler, _):
        _start_turn(handler)
        await _drain()

        await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    assert _spoken(handler) == [ANSWER]
    handler._cp_play_reengagement.assert_not_awaited()
    assert "response.create" not in _sent_types(handler)


async def test_the_watchdog_takes_the_prepared_answer_instead_of_redriving_the_model(kb_web_handler):
    with kb_web_handler(answer=ANSWER) as (handler, _):
        _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.PROVIDER_QUIET_DEADLINE + 0.5)

        await handler._cp_settle_response_debt()

    assert _spoken(handler) == [ANSWER]
    assert "response.create" not in _sent_types(handler)
    assert handler.debt.owed_since == 0.0


async def test_two_consumers_of_one_prepared_answer_speak_it_once_and_never_redrive_the_model(kb_web_handler):
    with kb_web_handler(answer=ANSWER) as (handler, _):
        turn, _ = _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.PROVIDER_QUIET_DEADLINE + 0.5)

        await asyncio.gather(
            handler._cp_deliver_speculation(handler.provider_ws, QUERY, "narrated_search"),
            handler._cp_settle_response_debt(),
        )

    assert _spoken(handler) == [ANSWER]
    assert "response.create" not in _sent_types(handler)
    assert handler.debt.answered_turn == turn


async def test_a_new_caller_turn_drops_the_previous_speculation(kb_web_handler):
    with kb_web_handler(answer=ANSWER) as (handler, backend):
        _start_turn(handler)
        first = handler._cp_kb_speculation
        handler._cp_on_caller_turn()
        handler._cp_launch_kb_prefetch("а вы работаете по воскресеньям")
        handler._cp_launch_kb_speculation("а вы работаете по воскресеньям")
        await _drain()

    assert first.cancelled() or first.result() is None
    assert handler._cp_kb_speculation is not first
    assert backend.answer.await_count == 1


async def test_a_prepared_answer_is_never_spoken_after_the_caller_moved_on(kb_web_handler):
    with kb_web_handler(answer=ANSWER) as (handler, _):
        _start_turn(handler)
        await _drain()
        handler._cp_caller_turns += 1

        delivered = await handler._cp_deliver_speculation(handler.provider_ws, QUERY, "narrated_search")

    assert delivered is False
    assert _spoken(handler) == []


async def test_an_assistant_without_a_knowledge_base_never_speculates(kb_web_handler):
    with kb_web_handler(answer=ANSWER, store_id=None) as (handler, backend):
        handler.clock.advance(10.0)
        handler._cp_on_caller_turn()
        handler._cp_launch_kb_speculation(QUERY)
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        await handler._cp_settle_response_debt()

    assert handler._cp_kb_speculation is None
    backend.search.assert_not_awaited()
    handler._cp_play_reengagement.assert_not_awaited()


def test_the_speculation_wait_is_shorter_than_the_quiet_deadline():
    assert CallTimeouts().KB_SPECULATION_WAIT < CallTimeouts().PROVIDER_QUIET_DEADLINE


async def test_only_one_off_band_answer_reaches_the_caller_per_turn(kb_web_handler, caplog):
    with kb_web_handler(answer=ANSWER) as (handler, _):
        turn, _ = _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        await handler._cp_settle_response_debt()
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            second = await handler._cp_deliver_off_band_answer(
                handler.provider_ws,
                (handler._cp_tool_generation(), turn),
                QUERY,
                _generation(ANSWER),
                b"\x00\x00",
                "recovered",
            )

    assert _spoken(handler) == [ANSWER]
    assert second is True
    assert [m for m in _compensations(caplog) if "already_answered" in m]


@pytest.mark.parametrize("outcome", ["zero", "partial", "complete", "caller"])
async def test_speculative_answer_settlement_tracks_audio_delivery(kb_web_handler, outcome):
    with kb_web_handler(answer=ANSWER) as (handler, backend):
        del handler._cp_play_prepared_reengagement
        del handler.send_to_browser
        chunk = int(handler._cp_audio_rate * 2 * handler._cp_chunk_seconds)
        pcm = b"\x01\x00" * (chunk * 3 // 2)
        handler._cp_synthesize_line.return_value = SynthesizedSpeech(pcm, ())
        attempts = 0
        sent = []
        next_owed = None
        follow_up = "А по воскресеньям вы работаете?"

        async def send_json(frame):
            nonlocal attempts
            if frame.get("type") != "audio":
                return
            attempts += 1
            if outcome == "zero" or (outcome == "partial" and attempts == 2):
                raise ConnectionError("audio socket failed")
            sent.append(base64.b64decode(frame["audio"]))

        async def advance_caller(seconds):
            nonlocal next_owed
            if outcome == "caller" and next_owed is None:
                assert seconds > 0
                assert sent == [pcm[:chunk]]
                handler._cp_on_caller_turn()
                next_owed = handler.debt.owed_since
                await handler._cp_commit_caller_turn(follow_up, TurnPlacementEnum.NEW_TURN)

        handler.websocket.send_json.side_effect = send_json
        turn, owed = _start_turn(handler)
        answered_before = handler.debt.answered_turn
        await handler._cp_commit_caller_turn(QUERY, TurnPlacementEnum.NEW_TURN)
        await _drain()
        prepared = handler._cp_kb_speculation.result()
        assert prepared is not None and prepared[1].data == pcm
        backend.answer.assert_awaited_once()
        handler._cp_synthesize_line.assert_awaited_once_with(ANSWER, handler.assistant_config)
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        handler.clock.on_wait = advance_caller

        try:
            result = await handler._cp_deliver_speculation(handler.provider_ws, QUERY, "dead_air")
        finally:
            handler.clock.on_wait = None
            await handler._cp_drain_history()
            await handler._cp_drain_costs()

    assert result is (outcome in {"complete", "caller"})
    expected_sends = {"zero": 0, "partial": 1, "complete": 3, "caller": 1}[outcome]
    assert attempts == {"zero": 1, "partial": 2, "complete": 3, "caller": 1}[outcome]
    assert sent == [pcm[index * chunk : (index + 1) * chunk] for index in range(expected_sends)]
    assert handler.debt.answered_turn == (turn if outcome == "complete" else answered_before)
    if outcome == "caller":
        assert handler._cp_caller_turns == turn + 1
        assert next_owed is not None and next_owed > owed
        assert handler.debt.owed_since == next_owed
    else:
        assert handler._cp_caller_turns == turn
        assert handler.debt.owed_since == (0.0 if outcome == "complete" else owed)

    events = [orjson.loads(call.args[0]) for call in handler.provider_ws.send.await_args_list]
    contexts = [
        event["item"]["content"][0]["text"] for event in events if event.get("type") == "conversation.item.create"
    ]
    assert contexts == (
        [f"{control_plane_module.CONTEXT_PREFIX} собеседник уже услышал этот ответ: {ANSWER}"]
        if outcome == "complete"
        else []
    )
    expected_history = [(SpeakerEnum.CALLER, QUERY, None)]
    if sent:
        expected_history.append((SpeakerEnum.ASSISTANT, ANSWER if outcome == "complete" else "", None))
        assert handler.state.messages[1].interrupted is (outcome != "complete")
    if outcome == "caller":
        expected_history.append((SpeakerEnum.CALLER, follow_up, None))
    assert [(message.speaker, message.content, message.audio_offset_ms) for message in handler.state.messages] == (
        expected_history
    )
    restored = handler._build_reconnect_summary()
    assert QUERY in restored
    assert ("шесть тысяч" in restored) is (outcome == "complete")
    assert ("около трёх часов" in restored) is (outcome == "complete")
    if outcome == "caller":
        assert restored.index("[Реплика прервана, текст не распознан]") < restored.index(follow_up)


async def test_a_bounded_wait_does_not_discard_preparation_that_recovery_can_adopt(kb_web_handler):
    release = asyncio.Event()

    async def slow_answer(*_a, **_k):
        await release.wait()
        return KbAnswer(ANSWER)

    with kb_web_handler(answer=AsyncMock(side_effect=slow_answer)) as (handler, _):
        _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.KB_SPECULATION_WAIT + 0.1)

        delivered = await handler._cp_deliver_speculation(handler.provider_ws, QUERY, "narrated_search")
        release.set()
        await _drain()

    assert delivered is False
    assert handler._cp_kb_speculation.result()[0].answer.text == ANSWER
    assert _spoken(handler) == []


async def test_a_rejected_verdict_stops_the_prepared_answer_at_delivery(kb_web_handler, monkeypatch, caplog):
    monkeypatch.setattr(
        control_plane_module.kb_answer_agent,
        "run",
        AsyncMock(
            return_value=SimpleNamespace(
                output=KbAnswerVerdict(kind=KbAnswerKindEnum.UNCONFIRMED_ACTION),
                usage=RunUsage(),
            )
        ),
    )
    with kb_web_handler(answer=ANSWER) as (handler, _):
        _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            await handler._cp_settle_response_debt()
        await _drain()

    assert _spoken(handler) == []
    handler._cp_synthesize_line.assert_awaited_once()
    assert [m for m in _compensations(caplog) if "recovery_rejected" in m]


async def test_the_verdict_runs_alongside_synthesis_not_before_it(kb_web_handler, monkeypatch):
    synthesis_started = asyncio.Event()

    async def review(*args, **kwargs):
        await asyncio.wait_for(synthesis_started.wait(), 1.0)
        return SimpleNamespace(output=KbAnswerVerdict(kind=KbAnswerKindEnum.INFORMATION), usage=RunUsage())

    async def synthesize(text, config):
        synthesis_started.set()
        return SynthesizedSpeech(b"\x00\x00", ())

    monkeypatch.setattr(control_plane_module.kb_answer_agent, "run", review)
    with kb_web_handler(answer=ANSWER) as (handler, _):
        handler._cp_synthesize_line = synthesize
        _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        await handler._cp_settle_response_debt()

    assert _spoken(handler) == [ANSWER]


async def test_a_delivered_speculation_leaves_its_stages_on_the_tape(kb_web_handler):
    with kb_web_handler(answer=ANSWER) as (handler, _):
        _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        await handler._cp_settle_response_debt()

    stages = [entry["stage"] for entry in handler.tape.stages()]
    assert stages[:3] == ["search_started", "search_done", "generation_done"]
    assert sorted(stages[3:5]) == ["synthesis_done", "verdict_done"]
    assert stages[5:] == ["rescue_playback"]
    assert _spoken(handler) == [ANSWER]


def test_the_rescue_ladder_runs_fastest_remedy_first():
    timeouts = CallTimeouts()

    assert timeouts.DEAD_AIR_BUDGET < timeouts.PROVIDER_QUIET_DEADLINE
    assert timeouts.KB_SPECULATION_WAIT < timeouts.PROVIDER_QUIET_DEADLINE


async def test_a_correction_may_still_speak_after_the_model_answered_the_turn_itself(kb_web_handler, caplog):
    with kb_web_handler(answer=ANSWER) as (handler, _):
        turn, _ = _start_turn(handler)
        await _drain()
        handler._cp_mark_turn_answered(turn)

        delivered = await handler._cp_deliver_off_band_answer(
            handler.provider_ws,
            (handler._cp_tool_generation(), turn),
            QUERY,
            _generation(ANSWER),
            b"\x00\x00",
            "recovered",
        )

    assert delivered is True
    assert _spoken(handler) == [ANSWER]
