import numpy as np
import pytest
from tests.manual.smart_turn import tune
from tests.manual.smart_turn.tune import (
    POLICY_CAP_MS,
    POLICY_COMMIT_MS,
    POLICY_RUNG_LEADS_MS,
    all_policies,
    policy_latency_shape,
    policy_rates,
)

from src.config import CONFIG
from src.handlers.call_helpers.caller_turn_engine import CallerTurnEngine, CallerTurnState
from src.handlers.call_helpers.constants import CALL_VAD_SILENCE_EXTENSION_MS


def test_policy_sweep_really_covers_the_documented_125k_schedules():
    policies = all_policies()

    assert policies.shape == (125_000, 3)
    assert tuple(policies[0]) == (0.5, 0.5, 0.5)
    assert tuple(policies[-1]) == (0.99, 0.99, 0.99)


def test_policy_rates_compound_false_cutoffs_and_price_missed_endpoints_at_the_cap():
    labels = np.array([True, True, False, False])
    probabilities = np.array(
        [
            [0.9, 0.1, 0.1],  # endpoint at the first rung
            [0.1, 0.1, 0.1],
            [0.1, 0.9, 0.1],  # partial cut by a late rung
            [0.1, 0.1, 0.1],  # partial survives every rung
        ]
    )

    false_cutoff, cap_rate, mean_eou = policy_rates(
        labels,
        probabilities,
        (0.5, 0.5, 0.5),
        None,
        (1.0, 1.0, 1.0),
    )

    assert false_cutoff == 0.5
    assert cap_rate == 0.5
    assert mean_eou == (POLICY_COMMIT_MS[0] + POLICY_CAP_MS + CALL_VAD_SILENCE_EXTENSION_MS) / 2


def test_policy_latency_includes_inference_and_exposes_the_bimodal_tail():
    labels = np.ones(10, dtype=bool)
    probabilities = np.array([[0.9], [0.9], [0.9], [0.9], [0.1], [0.1], [0.1], [0.1], [0.1], [0.1]])

    p50, p90, rung_rates = policy_latency_shape(labels, probabilities, (0.5,), None)

    assert POLICY_RUNG_LEADS_MS == (60, 360, 660)
    assert POLICY_COMMIT_MS == (146, 446, 746)
    assert p50 == POLICY_CAP_MS + CALL_VAD_SILENCE_EXTENSION_MS
    assert p90 == POLICY_CAP_MS + CALL_VAD_SILENCE_EXTENSION_MS
    assert rung_rates == (0.4,)


def test_policy_latency_never_interpolates_a_delay_that_no_turn_experienced():
    labels = np.ones(10, dtype=bool)
    probabilities = np.array([[0.9]] * 5 + [[0.1]] * 5)

    p50, _, _ = policy_latency_shape(labels, probabilities, (0.5,), None)

    assert p50 == POLICY_CAP_MS + CALL_VAD_SILENCE_EXTENSION_MS


def test_endpoint_simulation_matches_runtime_cap_at_the_threshold_boundary(monkeypatch):
    policy = (0.99, 0.96)
    monkeypatch.setattr(CONFIG, "EOU_RUNG_THRESHOLDS", policy)
    for probability in (0.0, 0.73, 0.959, 0.96):
        engine = CallerTurnEngine(lambda: 0.0, echo_free_input=True)
        engine.state = CallerTurnState.ENDPOINTING
        engine._cap_at = POLICY_CAP_MS / 1000
        engine._last_probability = probability
        p50, p90, rungs = policy_latency_shape(np.array([True]), np.array([[0.9, probability]]), policy, None)
        assert p50 == p90 == engine.cap_at * 1000
        assert rungs == (0.0, 0.0)


def test_vectorized_sweep_prices_the_same_endpoint_delays_as_individual_policies(monkeypatch):
    monkeypatch.setattr(tune, "POLICY_GRID", np.array([0.5, 0.9]))
    labels = np.array([True, True, True, False])
    probabilities = np.array([[0.6, 0.1, 0.1], [0.1, 0.8, 0.1], [0.1, 0.1, 0.1], [0.1, 0.1, 0.1]])
    survival = (1.0, 0.2, 0.05)
    rates = [
        (*policy_rates(labels, probabilities, policy, None, survival)[::2], tuple(policy)) for policy in all_policies()
    ]
    expected = min(rates, key=lambda row: (row[1], row[0], -sum(row[2])))

    best = tune.best_policies(labels, probabilities, np.ones(len(labels), dtype=bool), survival)

    assert all(result == (expected[1], expected[0], expected[2]) for result in best.values())


def test_policy_rates_discount_late_false_cutoffs_by_real_pause_survival():
    labels = np.array([True, False, False])
    probabilities = np.array(
        [
            [0.9, 0.1, 0.1],
            [0.1, 0.9, 0.1],  # only 20% of qualifying pauses are still silent at rung 1
            [0.1, 0.1, 0.9],  # only 5% survive to rung 2
        ]
    )

    false_cutoff, _, _ = policy_rates(
        labels,
        probabilities,
        (0.5, 0.5, 0.5),
        None,
        (1.0, 0.2, 0.05),
    )

    assert false_cutoff == 0.125


def test_candidate_schedules_parse_as_one_to_three_probabilities():
    assert tune.parse_schedule("0.97,0.96,0.65") == (0.97, 0.96, 0.65)
    assert tune.parse_schedule("0.94") == (0.94,)
    for bad in ("", "0.5,1.5", "0.9,0.9,0.9,0.9", "abc"):
        with pytest.raises(ValueError):
            tune.parse_schedule(bad)
