import asyncio
from dataclasses import replace
from unittest.mock import Mock

import orjson
import pytest

from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers import control_plane
from src.handlers.call_helpers.caller_replay import CallerReplay, ReplaySettlement
from src.handlers.call_helpers.caller_turn_engine import CallerTurnEngine, CallerTurnState, ForwardCallerAudio
from src.handlers.call_helpers.compensation import CompensationEnum
from src.handlers.call_helpers.control_plane import ControlPlaneMixin
from src.handlers.call_helpers.provider import withdraw_directive
from src.handlers.call_helpers.state import ANSWER_SOURCES
from src.handlers.web_call import WebCallHandler
from src.infrastructure import transcription
from tests.handlers._simulation import (
    FRAME_SECONDS,
    LEGS,
    OPEN_FINDINGS,
    EngineEnd,
    ProviderLink,
    SimulatedLoop,
    SimulationStalled,
    World,
    make_scenario,
    simulate,
)

SEEDS_PER_BLOCK = 50
BLOCKS = 4
RECONNECT_SEEDS = [
    ("web", 3608),
    ("web", 4206),
]
TEARDOWN_WRITE_SEEDS = [("telephony", 10216)]
GIVE_UP_SEEDS = [("telephony", 1052)]
GIVE_UP_ON_A_LIVE_SESSION_SEEDS = [("web", 10216)]
CUT_LINE_SEEDS = [("telephony", 3314)]
WEB_END_SEEDS = [("web", 8671)]
REISSUE_SEEDS = [("telephony", 1601), ("telephony", 4849), ("telephony", 12673), ("web", 55723)]
NARRATION_SEEDS = [("web", 41), ("telephony", 41)]
OFF_BAND_CLAIM_SEEDS = [("web", 10), ("telephony", 10)]
YIELD_SEEDS = [("web", 32)]
CONTINUED_SPEECH_SEEDS = [("telephony", 4798)]


def _restore_idle_forwarding(monkeypatch):
    caller_audio = CallerTurnEngine.caller_audio

    def with_idle(self, pcm, rate):
        if self.state is CallerTurnState.LISTENING:
            return [ForwardCallerAudio((pcm,), rate, 0), *self.tick()]
        return caller_audio(self, pcm, rate)

    monkeypatch.setattr(CallerTurnEngine, "caller_audio", with_idle)


def test_a_native_second_pass_finishes_with_continuous_idle_microphone_input():
    outcome = simulate(320, "telephony", True)

    assert outcome.knowledge["narration_heard"] >= 1
    assert [v for v in outcome.violations if v.kind not in OPEN_FINDINGS] == []


@pytest.mark.parametrize("seed", [780, 9983])
def test_unconfirmed_carrier_continuation_cannot_release_the_previous_answer(seed):
    outcome = simulate(seed, "telephony", False)

    assert outcome.violations == []


def test_simulation_never_opens_live_interruption_recognition(monkeypatch):
    open_stream = Mock(side_effect=AssertionError("Simulation opened live recognition"))
    monkeypatch.setattr(control_plane, "transcribe_clip", transcription.transcribe_clip)
    monkeypatch.setattr(transcription, "get_speech_transcriber", open_stream)

    outcome = simulate(780, "telephony", False)

    open_stream.assert_not_called()
    assert outcome.violations == []


def test_a_cancelled_second_pass_leaves_only_the_lookup_if_partial_audio_counts_as_an_answer(monkeypatch):
    _restore_idle_forwarding(monkeypatch)
    assert [v for v in simulate(320, "telephony", True).violations if v.kind not in OPEN_FINDINGS] == []
    process = control_plane.process_response_output

    async def cancellation_ignored(*args, **kwargs):
        return replace(await process(*args, **kwargs), status_cancelled=False)

    monkeypatch.setattr(control_plane, "process_response_output", cancellation_ignored)
    outcome = simulate(320, "telephony", True)

    assert {v.kind for v in outcome.violations if v.kind not in OPEN_FINDINGS} == {"narration_unanswered"}


@pytest.mark.parametrize("seed", [20387, 21778, 21873, 21896, 22063, 22695, 24026, 24683])
def test_delayed_and_overlapping_caller_words_reach_history(seed):
    outcome = simulate(seed, "telephony", False)

    assert [v for v in outcome.violations if v.kind not in OPEN_FINDINGS] == []


@pytest.mark.parametrize("leg", LEGS)
@pytest.mark.parametrize("block", range(BLOCKS))
def test_seeded_calls_keep_every_invariant(leg, block):
    seeds = range(block * SEEDS_PER_BLOCK, (block + 1) * SEEDS_PER_BLOCK)

    broken = {
        seed: violations
        for seed in seeds
        if (violations := [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS])
    }

    assert broken == {}


@pytest.mark.parametrize(("leg", "seed"), RECONNECT_SEEDS)
def test_a_reconnect_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), RECONNECT_SEEDS)
def test_a_reconnect_seed_still_loses_the_caller_without_the_replay(leg, seed, monkeypatch):
    monkeypatch.setattr(CallerReplay, "segments", lambda replay: [])

    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken != []


@pytest.mark.parametrize(("leg", "seed"), TEARDOWN_WRITE_SEEDS)
def test_a_teardown_write_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), TEARDOWN_WRITE_SEEDS)
def test_a_teardown_write_seed_still_loses_the_row_when_rows_are_written_inline(leg, seed, monkeypatch):
    async def written_by_the_caller(handler, write):
        await write

    monkeypatch.setattr(ControlPlaneMixin, "_cp_owned_history_write", written_by_the_caller)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"transcript_divergence"}


@pytest.mark.parametrize(("leg", "seed"), GIVE_UP_SEEDS)
def test_a_give_up_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), GIVE_UP_ON_A_LIVE_SESSION_SEEDS)
def test_a_session_given_up_after_its_reconnect_was_adopted_is_not_given_up_between_sessions(leg, seed):
    outcome = simulate(seed, leg, False)

    assert outcome.compensations[CompensationEnum.SESSION_ABANDONED] == 1
    assert [v for v in outcome.violations if v.kind not in OPEN_FINDINGS] == []


@pytest.mark.parametrize(("leg", "seed"), GIVE_UP_SEEDS)
def test_a_give_up_seed_still_abandons_the_call_when_the_replaced_session_stays_attached(leg, seed, monkeypatch):
    async def kept_attached(handler):
        return None

    monkeypatch.setattr(ControlPlaneMixin, "_cp_detach_replaced_session", kept_attached)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"gave_up_during_reconnect"}


@pytest.mark.parametrize(("leg", "seed"), CUT_LINE_SEEDS)
def test_a_cut_line_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), CUT_LINE_SEEDS)
def test_a_cut_line_seed_still_cuts_our_line_when_a_provider_drop_finalizes_at_once(leg, seed, monkeypatch):
    async def finalized_at_once(handler):
        await handler.finalize_call_once()

    monkeypatch.setattr(CallWebSocketHandler, "_cp_on_receive_fatal", finalized_at_once)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"cut_own_line"}


@pytest.mark.parametrize(("leg", "seed"), WEB_END_SEEDS)
def test_a_web_end_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), WEB_END_SEEDS)
def test_a_web_end_seed_still_loses_the_callers_words_when_a_provider_close_ends_the_call_silently(
    leg,
    seed,
    monkeypatch,
):
    monkeypatch.setattr(WebCallHandler, "_cp_on_receive_fatal", ControlPlaneMixin._cp_on_receive_fatal)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"caller_words_lost"}


@pytest.mark.parametrize(("leg", "seed"), REISSUE_SEEDS)
def test_a_reissue_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), REISSUE_SEEDS)
def test_a_reissue_seed_still_duplicates_the_callers_words_when_every_transcript_looks_committed(
    leg,
    seed,
    monkeypatch,
):
    _restore_idle_forwarding(monkeypatch)
    settled = CallerReplay.settled

    def always_committed(replay):
        settlement = settled(replay)
        if settlement.consumed_speech_seconds is None:
            return ReplaySettlement(0.0, settlement.available_speech_seconds, settlement.ambiguous)
        return settlement

    monkeypatch.setattr(CallerReplay, "settled", always_committed)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"caller_words_duplicated"}


def _never_continues(handler: ControlPlaneMixin) -> bool:
    handler.turn.take_reply_request()
    return False


def _a_lookup_is_an_answer(world: World, label: str) -> bool:
    return world.clips[label] in ANSWER_SOURCES if label in world.clips else True


@pytest.mark.parametrize(("leg", "seed"), NARRATION_SEEDS)
def test_a_narration_seed_keeps_every_invariant(leg, seed):
    outcome = simulate(seed, leg, False)

    assert outcome.knowledge["narration_heard"] >= 1
    assert outcome.compensations[CompensationEnum.PROVIDER_CONTINUED_TURN] >= 1
    assert [v for v in outcome.violations if v.kind not in OPEN_FINDINGS] == []


@pytest.mark.parametrize(("leg", "seed"), NARRATION_SEEDS)
def test_a_narration_seed_leaves_the_caller_with_only_the_lookup_when_max_answer_is_condemned(
    leg,
    seed,
    monkeypatch,
):
    monkeypatch.setattr(ControlPlaneMixin, "_cp_provider_continues_its_turn", _never_continues)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"narration_unanswered"}


@pytest.mark.parametrize(("leg", "seed"), NARRATION_SEEDS)
def test_a_narration_seed_would_read_as_a_double_answer_if_the_lookup_counted_as_one(leg, seed, monkeypatch):
    monkeypatch.setattr(World, "is_answer", _a_lookup_is_an_answer)

    kinds = {v.kind for v in simulate(seed, leg, False).violations}

    assert "double_answer" in kinds


@pytest.mark.parametrize(("leg", "seed"), OFF_BAND_CLAIM_SEEDS)
def test_an_off_band_claim_seed_keeps_every_invariant(leg, seed):
    outcome = simulate(seed, leg, False)

    assert outcome.knowledge["our_answer_heard"] >= 1
    assert [v for v in outcome.violations if v.kind not in OPEN_FINDINGS] == []


@pytest.mark.parametrize(("leg", "seed"), OFF_BAND_CLAIM_SEEDS)
def test_an_off_band_claim_seed_lets_max_speak_after_our_answer_when_ours_claims_nothing(leg, seed, monkeypatch):
    monkeypatch.setattr(
        ControlPlaneMixin,
        "_cp_off_band_turn",
        property(lambda handler: -1, lambda handler, turn: None),
    )

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert "answer_over_ours" in broken


@pytest.mark.parametrize(("leg", "seed"), YIELD_SEEDS)
def test_a_yield_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), YIELD_SEEDS)
def test_a_yield_seed_plays_our_answer_after_max_answer_when_ours_does_not_yield(leg, seed, monkeypatch):
    monkeypatch.setattr(ControlPlaneMixin, "_cp_provider_spoke_since", lambda handler, moment: False)

    broken = {v.kind for v in simulate(seed, leg, False).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"ours_over_an_answer"}


@pytest.mark.parametrize(("leg", "seed"), CONTINUED_SPEECH_SEEDS)
def test_continued_carrier_speech_keeps_the_callers_next_words(leg, seed):
    outcome = simulate(seed, leg, False)

    assert outcome.violations == []


def test_a_fresh_simulated_provider_hears_replayed_words_independently():
    loop = SimulatedLoop()
    try:
        world = World(make_scenario(4798, "telephony"), loop)
        world.frame_starts = [index * FRAME_SECONDS for index in range(50)]
        world.spoken = [(0.0, 0.5, "девять"), (0.5, 1.0, "десять")]
        first, fresh = ProviderLink(world), ProviderLink(world)
        first.buffered.update(range(1, 26))
        assert world.take_heard_words(first) == "девять"
        fresh.buffered.update(range(1, 51))
        assert world.take_heard_words(fresh) == "девять десять"
        first.buffered.update(range(26, 51))
        assert world.take_heard_words(first) == "десять"
        fresh.buffered.update(range(1, 51))
        assert world.take_heard_words(fresh) == ""
    finally:
        loop.close()


NOOP = '{"type":"simulation.noop"}'
DRAW_SEEDS = range(8)


def _content_draws(seed: int, leg: str, monkeypatch, noop: bool) -> tuple[list, list]:
    faults, lengths = [], []
    draw_fault, reply_ms, send = World.draw_fault, World.reply_ms, EngineEnd.send

    def recorded_fault(world):
        faults.append(draw_fault(world))
        return faults[-1]

    def recorded_length(world):
        lengths.append(reply_ms(world))
        return lengths[-1]

    async def send_after_a_noop(end, message):
        await send(end, NOOP)
        await send(end, message)

    with monkeypatch.context() as patched:
        patched.setattr(World, "draw_fault", recorded_fault)
        patched.setattr(World, "reply_ms", recorded_length)
        if noop:
            patched.setattr(EngineEnd, "send", send_after_a_noop)
        simulate(seed, leg, False)
    return faults, lengths


@pytest.mark.parametrize("leg", LEGS)
def test_an_added_provider_message_leaves_faults_and_reply_lengths_where_they_were(leg, monkeypatch):
    compared = 0
    for seed in DRAW_SEEDS:
        plain = _content_draws(seed, leg, monkeypatch, False)
        padded = _content_draws(seed, leg, monkeypatch, True)
        for before, after in zip(plain, padded, strict=True):
            shared = min(len(before), len(after))
            assert before[:shared] == after[:shared]
            compared += shared
    assert compared >= len(DRAW_SEEDS)


def test_deleting_an_item_the_provider_never_created_is_reported(monkeypatch):
    withdraw = ControlPlaneMixin._cp_withdraw_directives

    async def withdraw_twice(handler, ws):
        open_directives = list(handler._cp_open_directives or [])
        await withdraw(handler, ws)
        for sent_on, item_id in open_directives:
            if sent_on is ws:
                await ws.send(orjson.dumps(withdraw_directive(item_id)).decode())

    monkeypatch.setattr(ControlPlaneMixin, "_cp_withdraw_directives", withdraw_twice)

    kinds = {
        violation.kind for seed in range(DRAW_SEEDS.stop) for violation in simulate(seed, "telephony", False).violations
    }

    assert "unknown_item_deleted" in kinds


def test_a_handler_that_raises_its_own_cancellation_is_reported_as_a_crash(monkeypatch):
    async def cancels_itself(handler):
        raise asyncio.CancelledError

    monkeypatch.setattr(CallWebSocketHandler, "handle_call", cancels_itself)

    outcome = simulate(0, "telephony", False)

    assert "crash" in {violation.kind for violation in outcome.violations}


@pytest.mark.parametrize("leg", LEGS)
@pytest.mark.parametrize("cancel_on_audio", [False, True])
def test_a_seed_replays_the_same_call(leg, cancel_on_audio):
    first, second = simulate(7, leg, cancel_on_audio), simulate(7, leg, cancel_on_audio)

    assert first.scenario.shape.cancel_on_uncommitted_audio is cancel_on_audio
    assert orjson.dumps(first.tape) == orjson.dumps(second.tape)
    assert first.violations == second.violations
    assert first.virtual_seconds == second.virtual_seconds > 0


def test_a_call_that_can_never_progress_is_reported_as_a_stall():
    loop = SimulatedLoop()
    try:
        with pytest.raises(SimulationStalled):
            loop.run_until_complete(loop.create_future())
    finally:
        loop.close()


def test_simulated_time_jumps_instead_of_sleeping():
    loop = SimulatedLoop()
    try:
        loop.run_until_complete(asyncio.sleep(3600))
        assert loop.time() == 3600
    finally:
        loop.close()
