from dataclasses import replace
from time import monotonic
from unittest.mock import AsyncMock

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from src.ai.control import CONTROL_TIMEOUT
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.response_debt import (
    MAX_CANCELLED_REDRIVES,
    REMEDY_ACTIONS,
    CompletionActionEnum,
    CompletionContext,
    ResponseDebt,
    TickActionEnum,
    TickContext,
    quiet_since,
)
from src.handlers.call_helpers.response_output import TurnVerdictEnum
from tests.handlers._factories import make_openai_web_handler

SUPPRESSORS = ("caller_speaking", "ending", "swap_settling", "speech_in_flight")

settings.register_profile("debt", max_examples=200, suppress_health_check=[HealthCheck.function_scoped_fixture])
settings.load_profile("debt")


def _handler(*, acked: bool, audio_out: bool, suppressed: tuple[str, ...], aged: float):
    handler = make_openai_web_handler()
    handler.turn.audio_forwarded = False
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_enable_caller_vad = AsyncMock()
    handler._cp_apply_end = AsyncMock()
    handler._cp_on_caller_turn()
    now = monotonic()
    handler.debt.owed_since = now - aged
    if acked:
        handler.turn.last_provider_event_monotonic = handler.debt.owed_since
    if audio_out:
        handler.turn.last_audio_out_monotonic = now
    if "caller_speaking" in suppressed:
        handler.turn.caller_speaking = True
    if "ending" in suppressed:
        handler.state.ending = True
    if "swap_settling" in suppressed:
        handler._cp_settled_tool_generation = handler._cp_tool_generation() + 1
    if "speech_in_flight" in suppressed:
        handler._cp_speech_in_flight = 1
    return handler


def _drove(handler) -> bool:
    return any(
        b'"response.create"' in (c.args[0].encode() if isinstance(c.args[0], str) else c.args[0])
        for c in handler.provider_ws.send.await_args_list
        if c.args
    )


@given(aged=st.floats(min_value=TIMEOUTS.PROVIDER_QUIET_DEADLINE + 0.5, max_value=60.0, allow_nan=False))
async def test_a_turn_the_provider_acked_then_abandoned_is_still_re_driven(aged):
    handler = _handler(acked=True, audio_out=False, suppressed=(), aged=aged)

    await handler._cp_tick_response_debt()

    assert _drove(handler)


@given(
    aged=st.floats(min_value=0.0, max_value=60.0, allow_nan=False),
    acked=st.booleans(),
    audio_out=st.booleans(),
)
async def test_a_suppressed_turn_is_never_acted_on(aged, acked, audio_out):
    handler = _handler(acked=acked, audio_out=audio_out, suppressed=("caller_speaking",), aged=aged)

    await handler._cp_tick_response_debt()

    assert not _drove(handler)
    handler._cp_play_reengagement.assert_not_awaited()


@given(aged=st.floats(min_value=0.0, max_value=60.0, allow_nan=False))
async def test_audio_reaching_the_caller_always_settles_the_debt(aged):
    handler = _handler(acked=False, audio_out=True, suppressed=(), aged=aged)

    await handler._cp_tick_response_debt()

    assert handler.debt.owed_since == 0.0
    assert not _drove(handler)


@given(
    aged=st.floats(min_value=0.0, max_value=60.0, allow_nan=False),
    acked=st.booleans(),
    audio_out=st.booleans(),
    suppressed=st.lists(st.sampled_from(SUPPRESSORS), unique=True).map(tuple),
)
async def test_the_ladder_never_skips_the_re_drive_rung(aged, acked, audio_out, suppressed):
    handler = _handler(acked=acked, audio_out=audio_out, suppressed=suppressed, aged=aged)
    handler.debt.remedy_attempted = False

    await handler._cp_tick_response_debt()

    if handler._reconnect_requested:
        pytest.fail(f"reconnected without ever re-driving (aged={aged}, acked={acked}, suppressed={suppressed})")


@given(
    aged=st.floats(min_value=TIMEOUTS.PROVIDER_QUIET_DEADLINE + 0.5, max_value=60.0, allow_nan=False),
    acked=st.booleans(),
)
async def test_a_turn_that_already_had_its_one_remedy_escalates_instead_of_re_driving(aged, acked):
    handler = _handler(acked=acked, audio_out=False, suppressed=(), aged=aged)
    handler.debt.remedy_attempted = True

    await handler._cp_tick_response_debt()

    assert not _drove(handler)
    assert handler._reconnect_requested is True


@given(
    aged=st.floats(min_value=0.0, max_value=TIMEOUTS.PROVIDER_QUIET_DEADLINE - 0.5, allow_nan=False),
    acked=st.booleans(),
    suppressed=st.lists(st.sampled_from(SUPPRESSORS), unique=True).map(tuple),
)
async def test_nothing_fires_while_the_provider_is_still_talking_to_us(aged, acked, suppressed):
    handler = _handler(acked=acked, audio_out=False, suppressed=suppressed, aged=aged)

    await handler._cp_tick_response_debt()

    assert not _drove(handler)
    assert handler._reconnect_requested is False


TICK_FLAGS = (
    "self_speaking",
    "session_live",
    "busy",
    "routing_pending",
    "speculation_ready",
    "kb_recovery_in_flight",
    "greeting",
    "tool_in_flight",
)
COMPLETION_FLAGS = (
    "produced",
    "suppressed",
    "route_repaired",
    "caller_engaged",
    "off_band_this_turn",
    "kb_recovery_taken",
    "side_acted",
    "response_in_flight",
    "tool_in_flight",
    "kb_recovery_in_flight",
    "tool_prefetched",
    "speculation_ready",
)
NOW = 100.0

QUIET_DEADLINE = TIMEOUTS.PROVIDER_QUIET_DEADLINE
DEAD_AIR_BUDGET = TIMEOUTS.DEAD_AIR_BUDGET
ROUTING_DEADLINE = CONTROL_TIMEOUT + TIMEOUTS.PROVIDER_QUIET_DEADLINE


def tick_contexts(**fixed):
    fields = {
        "now": st.just(NOW),
        "quiet_deadline": st.just(QUIET_DEADLINE),
        "dead_air_budget": st.just(DEAD_AIR_BUDGET),
        "routing_deadline": st.just(ROUTING_DEADLINE),
        "last_audio_out": st.floats(min_value=0.0, max_value=NOW, allow_nan=False),
        "last_provider_event": st.floats(min_value=0.0, max_value=NOW, allow_nan=False),
        "last_response_request": st.floats(min_value=0.0, max_value=NOW, allow_nan=False),
        **{flag: st.booleans() for flag in TICK_FLAGS},
    }
    fields.update(fixed)
    return st.builds(TickContext, **fields)


completion_contexts = st.builds(
    CompletionContext,
    now=st.just(NOW),
    verdict=st.sampled_from(list(TurnVerdictEnum)),
    caller_turn=st.just(3),
    kb_query=st.none() | st.just("часы"),
    **{flag: st.booleans() for flag in COMPLETION_FLAGS},
)
debts = st.builds(
    ResponseDebt,
    owed_since=st.floats(min_value=0.0, max_value=NOW, allow_nan=False),
    remedy_attempted=st.booleans(),
    cancelled_redrives=st.integers(min_value=0, max_value=MAX_CANCELLED_REDRIVES),
    answered_turn=st.sampled_from([-1, 2, 3]),
    correction_pending=st.booleans(),
    empty_text_streak=st.integers(min_value=0, max_value=3),
    reconnects=st.integers(min_value=0, max_value=2),
)


@given(debt=debts, ctx=tick_contexts())
def test_the_tick_spends_nothing_but_the_debt_and_its_one_remedy(debt, ctx):
    before = replace(debt)

    debt.decide_on_tick(ctx)

    assert debt.owed_since in (before.owed_since, 0.0)
    assert debt.remedy_attempted or not before.remedy_attempted
    assert replace(debt, owed_since=before.owed_since, remedy_attempted=before.remedy_attempted) == before


@given(debt=debts, ctx=tick_contexts())
def test_audio_after_the_debt_settles_it_whatever_else_is_true(debt, ctx):
    assume(debt.owed and ctx.last_audio_out >= debt.owed_since)

    assert debt.decide_on_tick(ctx) is TickActionEnum.SETTLE
    assert not debt.owed


@given(
    debt=debts,
    ctx=tick_contexts(
        busy=st.just(True),
        session_live=st.just(True),
        self_speaking=st.just(False),
        last_audio_out=st.just(0.0),
    ),
)
def test_a_busy_session_only_waits(debt, ctx):
    assume(debt.owed)

    assert debt.decide_on_tick(ctx) is TickActionEnum.WAIT


@given(
    debt=debts,
    ctx=tick_contexts(
        routing_pending=st.just(False),
        last_provider_event=st.floats(min_value=NOW - QUIET_DEADLINE + 0.01, max_value=NOW, allow_nan=False),
    ),
)
def test_before_the_quiet_deadline_the_tick_waits_settles_or_bridges(debt, ctx):
    assume(debt.owed)
    assert NOW - quiet_since(debt.owed_since, ctx) < ctx.quiet_deadline

    action = debt.decide_on_tick(ctx)

    assert action in {TickActionEnum.WAIT, TickActionEnum.SETTLE, TickActionEnum.BRIDGE_DEAD_AIR}
    if action is TickActionEnum.BRIDGE_DEAD_AIR:
        assert ctx.speculation_ready


@given(debt=debts, ctx=tick_contexts())
def test_the_tick_escalates_only_after_the_remedy_was_spent(debt, ctx):
    spent = debt.remedy_attempted

    if debt.decide_on_tick(ctx) is TickActionEnum.ESCALATE:
        assert spent
        assert not debt.owed


@given(debt=debts, contexts=st.lists(completion_contexts, min_size=1, max_size=8))
def test_one_debt_gets_at_most_one_remedy_across_any_completion_sequence(debt, contexts):
    assume(not debt.remedy_attempted)
    actions = [debt.decide_on_completion(replace(ctx, kb_query=None)) for ctx in contexts]

    assert sum(action in REMEDY_ACTIONS for action in actions) <= 1


@given(debt=debts, contexts=st.lists(completion_contexts, min_size=1, max_size=8))
def test_cancelled_re_drives_never_exceed_their_budget(debt, contexts):
    debt.cancelled_redrives = 0
    actions = [debt.decide_on_completion(replace(ctx, verdict=TurnVerdictEnum.CANCELLED)) for ctx in contexts]

    assert actions.count(CompletionActionEnum.REDRIVE_CANCELLED) <= MAX_CANCELLED_REDRIVES


@given(debt=debts, ctx=completion_contexts)
def test_a_completion_escalates_only_after_the_remedy_was_spent_and_settles(debt, ctx):
    spent = debt.remedy_attempted

    if debt.decide_on_completion(ctx) is CompletionActionEnum.ESCALATE:
        assert spent
        assert not debt.owed


@given(debt=debts, ctx=completion_contexts)
def test_a_suppressed_completion_never_touches_the_debt(debt, ctx):
    before = replace(debt)

    assert debt.decide_on_completion(replace(ctx, suppressed=True)) is CompletionActionEnum.NONE
    assert debt == before
