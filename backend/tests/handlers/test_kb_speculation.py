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
from src.ai.tool_call_parsing import FILE_SEARCH_TOOL_NAME
from src.enums.telephony import SpeakerEnum, TurnPlacementEnum
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.constants import CallTimeouts
from src.handlers.call_helpers.lines import TOOL_FILLER_LINES
from src.handlers.call_helpers.response_output import ResponsePurposeEnum, TurnVerdictEnum
from src.handlers.call_helpers.state import HeardSourceEnum
from src.infrastructure.speechkit import SpeechWord, SynthesizedSpeech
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
PROMISE = "Готово, я записала вас на пятницу в три."


async def _drain(rounds: int = 30) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)


def _generation(text: str) -> control_plane_module.KbGeneration:
    async def allowed() -> bool:
        return True

    return control_plane_module.KbGeneration(KbAnswer(text), 100, asyncio.create_task(allowed()), None)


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


def _injected(handler) -> list[str]:
    sent = [orjson.loads(call.args[0]) for call in handler.provider_ws.send.call_args_list]
    return [e["item"]["content"][0]["text"] for e in sent if e.get("type") == "conversation.item.create"]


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
    assert prepared.generated.answer.text == ANSWER
    assert prepared.first.data == b"\x00\x00"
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
                control_plane_module.PreparedAnswer(_generation(ANSWER), SynthesizedSpeech(b"\x00\x00", ()), None),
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
        assert prepared is not None and prepared.first.data == pcm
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
    assert handler._cp_kb_speculation.result().generated.answer.text == ANSWER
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
    with kb_web_handler(answer=PROMISE) as (handler, _):
        _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            await handler._cp_settle_response_debt()
        await _drain()

    assert _spoken(handler) == []
    handler._cp_synthesize_line.assert_awaited_once()
    assert [m for m in _compensations(caplog) if "recovery_rejected" in m]


@pytest.mark.parametrize(
    "claim",
    ["Вы уже в расписании на пятницу.", "Встреча назначена на завтра в десять.", "Менеджер наберёт вас через час."],
)
async def test_a_claim_without_action_words_is_still_judged_before_it_plays(kb_web_handler, monkeypatch, caplog, claim):
    review = AsyncMock(
        return_value=SimpleNamespace(
            output=KbAnswerVerdict(kind=KbAnswerKindEnum.UNCONFIRMED_ACTION),
            usage=RunUsage(),
        )
    )
    monkeypatch.setattr(control_plane_module.kb_answer_agent, "run", review)
    with kb_web_handler(answer=claim) as (handler, _):
        turn, _ = _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            await handler._cp_settle_response_debt()
            await _drain()

    assert _spoken(handler) == []
    review.assert_awaited_once()
    assert [m for m in _compensations(caplog) if "recovery_rejected" in m]
    assert handler.debt.answered_turn != turn


async def test_a_plain_answer_is_judged_once_and_then_spoken(kb_web_handler, monkeypatch, caplog):
    review = AsyncMock(
        return_value=SimpleNamespace(
            output=KbAnswerVerdict(kind=KbAnswerKindEnum.INFORMATION),
            usage=RunUsage(),
        )
    )
    monkeypatch.setattr(control_plane_module.kb_answer_agent, "run", review)
    with kb_web_handler(answer=ANSWER) as (handler, _):
        _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            await handler._cp_settle_response_debt()
            await _drain()

    assert _spoken(handler) == [ANSWER]
    review.assert_awaited_once()
    assert not [m for m in _compensations(caplog) if "kb_unconfirmed_action" in m]


async def test_a_failing_verdict_keeps_the_answer_unspoken(kb_web_handler, monkeypatch):
    review = AsyncMock(side_effect=RuntimeError("judge down"))
    monkeypatch.setattr(control_plane_module.kb_answer_agent, "run", review)
    with kb_web_handler(answer=ANSWER) as (handler, _):
        turn, _ = _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        await handler._cp_settle_response_debt()
        await _drain()

    assert _spoken(handler) == []
    review.assert_awaited_once()
    assert handler.debt.answered_turn != turn


async def test_the_verdict_runs_alongside_synthesis_not_before_it(kb_web_handler, monkeypatch):
    synthesis_started = asyncio.Event()

    async def review(*args, **kwargs):
        await asyncio.wait_for(synthesis_started.wait(), 1.0)
        return SimpleNamespace(output=KbAnswerVerdict(kind=KbAnswerKindEnum.INFORMATION), usage=RunUsage())

    async def synthesize(text, config):
        synthesis_started.set()
        return SynthesizedSpeech(b"\x00\x00", ())

    monkeypatch.setattr(control_plane_module.kb_answer_agent, "run", review)
    with kb_web_handler(answer=PROMISE) as (handler, _):
        handler._cp_synthesize_line = synthesize
        _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        await handler._cp_settle_response_debt()

    assert _spoken(handler) == [PROMISE]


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
            control_plane_module.PreparedAnswer(_generation(ANSWER), SynthesizedSpeech(b"\x00\x00", ()), None),
            "recovered",
        )

    assert delivered is True
    assert _spoken(handler) == [ANSWER]


async def test_a_narrated_search_bridges_at_once_while_the_speculation_is_still_generating(kb_web_handler, caplog):
    release = asyncio.Event()

    async def slow_answer(*_a, **_k):
        await release.wait()
        return KbAnswer(ANSWER)

    with kb_web_handler(answer=AsyncMock(side_effect=slow_answer)) as (handler, backend):
        _start_turn(handler)
        await _drain()
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            recovery = asyncio.create_task(handler._cp_recover_narrated_search(handler.provider_ws, QUERY))
            async with asyncio.timeout(0.5):
                while not _spoken(handler):
                    await asyncio.sleep(0)
            assert not release.is_set()
            release.set()
            async with asyncio.timeout(1):
                await recovery

    assert _spoken(handler)[0] in TOOL_FILLER_LINES
    assert _spoken(handler)[1:] == [ANSWER]
    assert backend.answer.await_count == 1
    assert "not_ready" not in _outcomes(caplog)
    assert handler.debt.answered_turn == handler._cp_caller_turns


def _streaming_answer(first: str, rest: str, rest_released: asyncio.Event, synthesized: list[str]):
    async def answer(*args):
        progress = args[5]
        progress.note_delta(first + " ")
        await rest_released.wait()
        progress.note_delta(rest)
        progress.finish()
        return KbAnswer(f"{first} {rest}")

    async def synthesize(text, config):
        synthesized.append(text)
        return SynthesizedSpeech(text.encode() * 2, (SpeechWord(text, 0, 10),))

    return answer, synthesize


def _streaming_player(handler, rest_released: asyncio.Event, played: list, before_continuation):
    async def play(text, pcm, turns_before, source, purpose, continuation):
        played.append((text, pcm.data, turns_before, source, purpose))
        before_continuation()
        rest_released.set()
        played.append(await continuation)
        return True

    handler._cp_play_streaming_reengagement = AsyncMock(side_effect=play)


async def test_a_ready_first_part_is_spoken_before_generation_ends_and_the_rest_follows(kb_web_handler, caplog):
    first = "Балаяж стоит шесть тысяч рублей."
    rest = "Занимает около трёх часов."
    rest_released = asyncio.Event()
    synthesized: list[str] = []
    played: list = []
    answer, synthesize = _streaming_answer(first, rest, rest_released, synthesized)

    with kb_web_handler(answer=AsyncMock(side_effect=answer)) as (handler, _):
        handler._cp_synthesize_line = synthesize
        _streaming_player(handler, rest_released, played, lambda: None)
        turn, _ = _start_turn(handler)
        await _drain()
        assert synthesized == [first]
        assert handler._cp_kb_speculation_ready(handler.provider_ws, QUERY) is True
        assert not handler._cp_kb_speculation.done()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            await handler._cp_settle_response_debt()
            await _drain()

    assert played[0] == (first, first.encode() * 2, turn, HeardSourceEnum.OFF_BAND_ANSWER, ResponsePurposeEnum.ANSWER)
    continued = played[1]
    assert continued.text == f"{first} {rest}"
    assert continued.rest.data == rest.encode() * 2
    assert synthesized == [first, rest]
    assert _spoken(handler) == []
    assert handler.debt.answered_turn == turn
    assert [m for m in _compensations(caplog) if "kb_off_band_answer" in m and "streamed=True" in m]
    assert "first_part_playback" in [entry["stage"] for entry in handler.tape.stages()]


async def test_the_speculation_finishes_the_answer_while_its_first_part_plays(kb_web_handler, caplog):
    first = "Балаяж стоит шесть тысяч рублей."
    rest = "Занимает около трёх часов."
    rest_released = asyncio.Event()
    synthesized: list[str] = []
    played: list = []
    answer, synthesize = _streaming_answer(first, rest, rest_released, synthesized)

    with kb_web_handler(answer=AsyncMock(side_effect=answer)) as (handler, _):
        handler._cp_synthesize_line = synthesize
        _streaming_player(handler, rest_released, played, handler.turn.mark_audio_out)
        _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            await handler._cp_settle_response_debt()
            await _drain()

    assert played[1] is not None
    assert played[1].rest.data == rest.encode() * 2
    assert _outcomes(caplog) == []


async def test_a_flagged_remainder_is_not_appended_to_a_spoken_first_part(kb_web_handler, caplog):
    first = "Балаяж стоит шесть тысяч рублей."
    rest = "Я записала вас на пятницу."
    rest_released = asyncio.Event()
    synthesized: list[str] = []
    played: list = []
    answer, synthesize = _streaming_answer(first, rest, rest_released, synthesized)

    with kb_web_handler(answer=AsyncMock(side_effect=answer)) as (handler, _):
        handler._cp_synthesize_line = synthesize
        handler._cp_kb_answer_verdict = AsyncMock(side_effect=lambda query, text: text == first)
        _streaming_player(handler, rest_released, played, lambda: None)
        turn, _ = _start_turn(handler)
        await _drain()
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            await handler._cp_settle_response_debt()
            await _drain()

    assert played[0][0] == first
    assert played[1] is None
    assert [m for m in _compensations(caplog) if "kb_answer_cut" in m and "first_part_only" in m]
    assert handler.debt.answered_turn != turn
    assert handler._cp_off_band_turn == -1
    assert any(first in text and "услышал только начало ответа" in text for text in _injected(handler))


async def test_a_narrated_search_speaks_a_ready_first_part_instead_of_the_filler(kb_web_handler):
    first = "Балаяж стоит шесть тысяч рублей."
    rest = "Занимает около трёх часов."
    rest_released = asyncio.Event()
    synthesized: list[str] = []
    played: list = []
    answer, synthesize = _streaming_answer(first, rest, rest_released, synthesized)

    with kb_web_handler(answer=AsyncMock(side_effect=answer)) as (handler, backend):
        handler._cp_synthesize_line = synthesize
        _streaming_player(handler, rest_released, played, lambda: None)
        _start_turn(handler)
        await _drain()
        async with asyncio.timeout(1):
            await handler._cp_recover_narrated_search(handler.provider_ws, QUERY)

    assert played[0][0] == first
    assert played[1].text == f"{first} {rest}"
    assert _spoken(handler) == []
    assert backend.answer.await_count == 1


async def test_a_handoff_destination_answer_is_synthesized_in_one_request(kb_web_handler):
    first = "Балаяж стоит шесть тысяч рублей."
    rest = "Занимает около трёх часов."
    rest_released = asyncio.Event()
    rest_released.set()
    synthesized: list[str] = []
    answer, synthesize = _streaming_answer(first, rest, rest_released, synthesized)

    with kb_web_handler(answer=AsyncMock(side_effect=answer)) as (handler, _):
        handler._cp_synthesize_line = synthesize
        context = control_plane_module.KbAnswerContext(handler.assistant_config, "vs-test", "", QUERY)
        prepared = await handler._cp_prepare_route_answer(context)

    assert synthesized == [f"{first} {rest}"]
    assert prepared is not None
    assert prepared.rest is None
    assert prepared.text == f"{first} {rest}"


NARRATED_CALL = ' \n[TOOL_CALL_START]file_search{"query":"балаяж"}'


async def test_a_narrated_search_in_the_stream_starts_the_rescue_before_the_response_completes(kb_web_handler, caplog):
    release = asyncio.Event()

    async def slow_answer(*_a, **_k):
        await release.wait()
        return KbAnswer(ANSWER)

    with kb_web_handler(answer=AsyncMock(side_effect=slow_answer)) as (handler, backend):
        _start_turn(handler)
        handler._cp_pending_caller_text = lambda: QUERY
        await _drain()
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            handler._cp_on_text_delta(NARRATED_CALL, frozenset({FILE_SEARCH_TOOL_NAME}))
            handler._cp_on_text_delta("\n[TOOL_CALL_END]", frozenset({FILE_SEARCH_TOOL_NAME}))
            await asyncio.sleep(0)
            assert handler._cp_kb_recovery_in_flight() is True
            async with asyncio.timeout(0.5):
                while not _spoken(handler):
                    await asyncio.sleep(0)
            assert not release.is_set()
            await handler._maybe_recover_dead_turn(False, False, False, QUERY, TurnVerdictEnum.NARRATED_SEARCH, "")
            release.set()
            async with asyncio.timeout(1):
                await handler._cp_await_tail()

    assert _spoken(handler)[0] in TOOL_FILLER_LINES
    assert _spoken(handler)[1:] == [ANSWER]
    assert backend.answer.await_count == 1
    dead_turns = [m for m in _compensations(caplog) if "kb_dead_turn" in m]
    assert len(dead_turns) == 1
    assert "trigger=stream" in dead_turns[0]
    assert handler.debt.answered_turn == handler._cp_caller_turns
    assert handler.debt.remedy_attempted is True
    assert handler._cp_kb_recovery_in_flight() is False


async def test_a_narrated_search_streamed_while_the_caller_still_speaks_waits_for_completion(kb_web_handler, caplog):
    with (
        kb_web_handler(answer=ANSWER) as (handler, _),
        patch.object(type(handler), "_cp_caller_speaking", property(lambda self: True)),
    ):
        _start_turn(handler)
        handler._cp_pending_caller_text = lambda: QUERY
        await _drain()
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            handler._cp_on_text_delta(NARRATED_CALL, frozenset({FILE_SEARCH_TOOL_NAME}))
            await _drain()

    assert handler._cp_kb_recovery_task is None
    assert handler._cp_kb_recovery_key is None
    assert _spoken(handler) == []
    assert [m for m in _compensations(caplog) if "kb_dead_turn" in m] == []


async def test_a_first_part_plays_only_after_its_own_verdict_admits_it(kb_web_handler, monkeypatch):
    first = "Балаяж стоит шесть тысяч рублей."
    rest = "Занимает около трёх часов."
    rest_released, admit = asyncio.Event(), asyncio.Event()
    synthesized: list[str] = []
    played: list = []
    answer, synthesize = _streaming_answer(first, rest, rest_released, synthesized)

    async def review(*args, **kwargs):
        await admit.wait()
        return SimpleNamespace(output=KbAnswerVerdict(kind=KbAnswerKindEnum.INFORMATION), usage=RunUsage())

    monkeypatch.setattr(control_plane_module.kb_answer_agent, "run", review)
    with kb_web_handler(answer=AsyncMock(side_effect=answer)) as (handler, _):
        handler._cp_synthesize_line = synthesize
        _streaming_player(handler, rest_released, played, lambda: None)
        turn, _ = _start_turn(handler)
        await _drain()
        assert synthesized == [first]
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        settling = asyncio.create_task(handler._cp_settle_response_debt())
        await _drain()
        assert played == []
        assert "first_part_ready" in [entry["stage"] for entry in handler.tape.stages()]
        admit.set()
        async with asyncio.timeout(1):
            await settling
        await _drain()

    assert played[0][0] == first
    assert played[1].text == f"{first} {rest}"
    assert handler.debt.answered_turn == turn
    stages = [entry["stage"] for entry in handler.tape.stages()]
    assert stages.index("first_part_verdict") < stages.index("first_part_playback")


async def test_a_first_part_rejected_by_its_verdict_never_plays(kb_web_handler, monkeypatch, caplog):
    first = "Балаяж стоит шесть тысяч рублей."
    rest = "Занимает около трёх часов."
    rest_released = asyncio.Event()
    synthesized: list[str] = []
    played: list = []
    answer, synthesize = _streaming_answer(first, rest, rest_released, synthesized)

    async def review(prompt, *args, **kwargs):
        checked = orjson.loads(prompt)["Проверяемая реплика"]
        kind = KbAnswerKindEnum.UNCONFIRMED_ACTION if checked == first else KbAnswerKindEnum.INFORMATION
        return SimpleNamespace(output=KbAnswerVerdict(kind=kind), usage=RunUsage())

    monkeypatch.setattr(control_plane_module.kb_answer_agent, "run", review)
    with kb_web_handler(answer=AsyncMock(side_effect=answer)) as (handler, _):
        handler._cp_synthesize_line = synthesize
        _streaming_player(handler, rest_released, played, lambda: None)
        turn, _ = _start_turn(handler)
        await _drain()
        assert synthesized == [first]
        handler.clock.advance(control_plane_module.TIMEOUTS.DEAD_AIR_BUDGET + 0.05)
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            delivered = await handler._cp_deliver_speculation(handler.provider_ws, QUERY, "dead_air")
            await _drain()

    assert delivered is False
    assert played == []
    assert _spoken(handler) == []
    assert handler.debt.answered_turn != turn
    assert [m for m in _compensations(caplog) if "recovery_rejected" in m]
    assert not [m for m in _compensations(caplog) if "kb_answer_cut" in m]
    assert "first_part_playback" not in [entry["stage"] for entry in handler.tape.stages()]


async def test_a_failed_continuation_leaves_the_question_open(kb_web_handler, caplog):
    first = "Давайте разберёмся."
    played: list = []

    async def allowed() -> bool:
        return True

    async def failed() -> None:
        return None

    async def play(text, pcm, turns_before, source, purpose, continuation):
        played.append(text)
        played.append(await continuation)
        return True

    with kb_web_handler(answer=ANSWER) as (handler, _):
        handler.clock.advance(10.0)
        handler._cp_on_caller_turn()
        turn = handler._cp_caller_turns
        handler.debt.owe_remedy(handler.clock.now())
        handler._cp_play_streaming_reengagement = AsyncMock(side_effect=play)
        speech = SynthesizedSpeech(first.encode() * 2, (SpeechWord(first, 0, 10),))
        start = control_plane_module.AnswerStart(
            control_plane_module.FirstPart(first, speech, asyncio.create_task(allowed())),
            asyncio.create_task(failed()),
        )
        with caplog.at_level(logging.WARNING, logger=COMPENSATION_LOGGER):
            delivered = await handler._cp_deliver_off_band_answer(
                handler.provider_ws, (handler._cp_tool_generation(), turn), QUERY, start, "recovered"
            )
        await _drain()

    assert delivered is False
    assert played == [first, None]
    assert handler.debt.answered_turn != turn
    assert handler._cp_off_band_turn == -1
    assert [m for m in _compensations(caplog) if "kb_answer_cut" in m and "generation_failed" in m]
    assert [m for m in _compensations(caplog) if "kb_off_band_answer" in m and "answered=False" in m]
    assert any(first in text and "услышал только начало ответа" in text for text in _injected(handler))
