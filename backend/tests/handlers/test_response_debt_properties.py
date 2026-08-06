from time import monotonic
from unittest.mock import AsyncMock

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from tests.handlers.test_web_call import _make_handler

from src.handlers.call_helpers.constants import TIMEOUTS

SUPPRESSORS = ("caller_speaking", "ending", "swap_settling", "speech_in_flight")

settings.register_profile("debt", max_examples=200, suppress_health_check=[HealthCheck.function_scoped_fixture])
settings.load_profile("debt")


def _handler(*, acked: bool, audio_out: bool, suppressed: tuple[str, ...], aged: float):
    handler = _make_handler()
    handler.turn.audio_forwarded = False
    handler._cp_play_reengagement = AsyncMock(return_value=True)
    handler._cp_enable_caller_vad = AsyncMock()
    handler._cp_apply_end = AsyncMock()
    handler._cp_on_caller_turn()
    now = monotonic()
    handler._cp_owed_since = now - aged
    if acked:
        handler.turn.last_provider_event_monotonic = handler._cp_owed_since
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

    assert _drove(handler), f"acked then silent for {aged:.1f}s and the ladder stood down — an ack is not an answer"


@given(
    aged=st.floats(min_value=0.0, max_value=60.0, allow_nan=False),
    acked=st.booleans(),
    audio_out=st.booleans(),
)
async def test_a_suppressed_turn_is_never_acted_on(aged, acked, audio_out):
    handler = _handler(acked=acked, audio_out=audio_out, suppressed=("caller_speaking",), aged=aged)

    await handler._cp_tick_response_debt()

    assert not _drove(handler), "acted while the caller was speaking"
    handler._cp_play_reengagement.assert_not_awaited()


@given(aged=st.floats(min_value=0.0, max_value=60.0, allow_nan=False))
async def test_audio_reaching_the_caller_always_settles_the_debt(aged):
    handler = _handler(acked=False, audio_out=True, suppressed=(), aged=aged)

    await handler._cp_tick_response_debt()

    assert handler._cp_owed_since == 0.0, "the caller heard us; the debt is paid"
    assert not _drove(handler)


@given(
    aged=st.floats(min_value=0.0, max_value=60.0, allow_nan=False),
    acked=st.booleans(),
    audio_out=st.booleans(),
    suppressed=st.lists(st.sampled_from(SUPPRESSORS), unique=True).map(tuple),
)
async def test_the_ladder_never_skips_the_re_drive_rung(aged, acked, audio_out, suppressed):
    handler = _handler(acked=acked, audio_out=audio_out, suppressed=suppressed, aged=aged)
    handler._cp_remedy_attempted = False

    await handler._cp_tick_response_debt()

    if handler._reconnect_requested:
        pytest.fail(f"reconnected without ever re-driving (aged={aged}, acked={acked}, suppressed={suppressed})")


@given(
    aged=st.floats(min_value=TIMEOUTS.PROVIDER_QUIET_DEADLINE + 0.5, max_value=60.0, allow_nan=False),
    acked=st.booleans(),
)
async def test_a_turn_that_already_had_its_one_remedy_escalates_instead_of_re_driving(aged, acked):
    handler = _handler(acked=acked, audio_out=False, suppressed=(), aged=aged)
    handler._cp_remedy_attempted = True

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

    assert not _drove(handler), f"acted {aged:.2f}s in, while the provider was still emitting events"
    assert handler._reconnect_requested is False
