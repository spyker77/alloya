import math

from hypothesis import given
from hypothesis import strategies as st

from src.services.exolve_pricing import exolve_call_cost_rub

RU_MOBILE = "+79161234567"
RU_LANDLINE = "+74951234567"
TOLL_FREE = "+78001234567"
NUMBERS = st.sampled_from([RU_MOBILE, RU_LANDLINE, TOLL_FREE, "+375291234567", "+77011234567"])
DURATIONS = st.integers(min_value=0, max_value=60 * 60 * 6)


@given(number=NUMBERS, duration=DURATIONS)
def test_cost_is_never_negative_and_never_nan(number, duration):
    cost = exolve_call_cost_rub(number, duration)
    assert cost >= 0.0
    assert not math.isnan(cost) and not math.isinf(cost)


@given(number=NUMBERS, a=DURATIONS, b=DURATIONS)
def test_a_longer_call_never_costs_less(number, a, b):
    lo, hi = min(a, b), max(a, b)
    assert exolve_call_cost_rub(number, hi) >= exolve_call_cost_rub(number, lo)


@given(number=NUMBERS, duration=DURATIONS)
def test_cost_is_a_whole_number_of_kopecks(number, duration):
    cost = exolve_call_cost_rub(number, duration)
    assert round(cost, 2) == cost


@given(duration=DURATIONS)
def test_toll_free_is_always_free(duration):
    assert exolve_call_cost_rub(TOLL_FREE, duration) == 0.0


@given(number=NUMBERS, duration=st.integers(min_value=0, max_value=2))
def test_sessions_under_three_seconds_are_never_charged(number, duration):
    assert exolve_call_cost_rub(number, duration) == 0.0


@given(number=st.sampled_from([RU_MOBILE, RU_LANDLINE]), minutes=st.integers(min_value=1, max_value=180))
def test_billing_rounds_each_incomplete_minute_up_never_down(number, minutes):
    full = exolve_call_cost_rub(number, minutes * 60)
    one_second_over = exolve_call_cost_rub(number, minutes * 60 + 1)
    assert one_second_over > full or minutes * 60 + 1 < 3
