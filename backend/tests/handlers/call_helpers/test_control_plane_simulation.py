import asyncio

import orjson
import pytest

from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.caller_replay import CallerReplay
from src.handlers.call_helpers.control_plane import ControlPlaneMixin
from src.handlers.call_helpers.provider import withdraw_directive
from tests.handlers._simulation import (
    LEGS,
    OPEN_FINDINGS,
    EngineEnd,
    SimulatedLoop,
    SimulationStalled,
    World,
    simulate,
)

SEEDS_PER_BLOCK = 50
BLOCKS = 4
RECONNECT_SEEDS = [
    ("web", 3608),
    ("web", 6918),
]
TEARDOWN_WRITE_SEEDS = [("telephony", 740)]
GIVE_UP_SEEDS = [("telephony", 6657)]
CUT_LINE_SEEDS = [("telephony", 2684)]


@pytest.mark.parametrize("seed", [20387, 21778, 21873, 21896, 22063, 22695, 24026, 24683])
def test_delayed_and_overlapping_caller_words_reach_history(seed):
    outcome = simulate(seed, "telephony")

    assert [v for v in outcome.violations if v.kind not in OPEN_FINDINGS] == []


@pytest.mark.parametrize("leg", LEGS)
@pytest.mark.parametrize("block", range(BLOCKS))
def test_seeded_calls_keep_every_invariant(leg, block):
    seeds = range(block * SEEDS_PER_BLOCK, (block + 1) * SEEDS_PER_BLOCK)

    broken = {
        seed: violations
        for seed in seeds
        if (violations := [v for v in simulate(seed, leg).violations if v.kind not in OPEN_FINDINGS])
    }

    assert broken == {}


@pytest.mark.parametrize(("leg", "seed"), RECONNECT_SEEDS)
def test_a_reconnect_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), RECONNECT_SEEDS)
def test_a_reconnect_seed_still_loses_the_caller_without_the_replay(leg, seed, monkeypatch):
    monkeypatch.setattr(CallerReplay, "segments", lambda replay: [])

    broken = [v for v in simulate(seed, leg).violations if v.kind not in OPEN_FINDINGS]

    assert broken != []


@pytest.mark.parametrize(("leg", "seed"), TEARDOWN_WRITE_SEEDS)
def test_a_teardown_write_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), TEARDOWN_WRITE_SEEDS)
def test_a_teardown_write_seed_still_loses_the_row_when_rows_are_written_inline(leg, seed, monkeypatch):
    async def written_by_the_caller(handler, write):
        await write

    monkeypatch.setattr(ControlPlaneMixin, "_cp_owned_history_write", written_by_the_caller)

    broken = {v.kind for v in simulate(seed, leg).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"transcript_divergence"}


@pytest.mark.parametrize(("leg", "seed"), GIVE_UP_SEEDS)
def test_a_give_up_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), GIVE_UP_SEEDS)
def test_a_give_up_seed_still_abandons_the_call_when_the_replaced_session_stays_attached(leg, seed, monkeypatch):
    async def kept_attached(handler):
        return None

    monkeypatch.setattr(ControlPlaneMixin, "_cp_detach_replaced_session", kept_attached)

    broken = {v.kind for v in simulate(seed, leg).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"gave_up_during_reconnect"}


@pytest.mark.parametrize(("leg", "seed"), CUT_LINE_SEEDS)
def test_a_cut_line_seed_keeps_every_invariant(leg, seed):
    broken = [v for v in simulate(seed, leg).violations if v.kind not in OPEN_FINDINGS]

    assert broken == []


@pytest.mark.parametrize(("leg", "seed"), CUT_LINE_SEEDS)
def test_a_cut_line_seed_still_cuts_our_line_when_a_provider_drop_finalizes_at_once(leg, seed, monkeypatch):
    async def finalized_at_once(handler):
        await handler.finalize_call_once()

    monkeypatch.setattr(CallWebSocketHandler, "_cp_on_receive_fatal", finalized_at_once)

    broken = {v.kind for v in simulate(seed, leg).violations if v.kind not in OPEN_FINDINGS}

    assert broken == {"cut_own_line"}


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
        simulate(seed, leg)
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

    kinds = {violation.kind for seed in range(DRAW_SEEDS.stop) for violation in simulate(seed, "telephony").violations}

    assert "unknown_item_deleted" in kinds


def test_a_handler_that_raises_its_own_cancellation_is_reported_as_a_crash(monkeypatch):
    async def cancels_itself(handler):
        raise asyncio.CancelledError

    monkeypatch.setattr(CallWebSocketHandler, "handle_call", cancels_itself)

    outcome = simulate(0, "telephony")

    assert "crash" in {violation.kind for violation in outcome.violations}


@pytest.mark.parametrize("leg", LEGS)
def test_a_seed_replays_the_same_call(leg):
    first, second = simulate(7, leg), simulate(7, leg)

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
