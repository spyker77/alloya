import numpy as np
from tests.manual.smart_turn.tune import (
    POLICY_CAP_MS,
    POLICY_COMMIT_MS,
    POLICY_RUNG_LEADS_MS,
    all_policies,
    policy_latency_shape,
    policy_rates,
)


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
            [0.1, 0.1, 0.1],  # model misses; fixed cap closes it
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
    assert mean_eou == (POLICY_COMMIT_MS[0] + POLICY_CAP_MS) / 2


def test_policy_latency_includes_inference_and_exposes_the_bimodal_tail():
    labels = np.ones(10, dtype=bool)
    probabilities = np.array([[0.9], [0.9], [0.9], [0.9], [0.1], [0.1], [0.1], [0.1], [0.1], [0.1]])

    p50, p90, rung_rates = policy_latency_shape(labels, probabilities, (0.5,), None)

    assert POLICY_RUNG_LEADS_MS == (60, 360, 660)
    assert POLICY_COMMIT_MS == (146, 446, 746)
    assert p50 == POLICY_CAP_MS
    assert p90 == POLICY_CAP_MS
    assert rung_rates == (0.4,)


def test_policy_latency_never_interpolates_a_delay_that_no_turn_experienced():
    labels = np.ones(10, dtype=bool)
    probabilities = np.array([[0.9]] * 5 + [[0.1]] * 5)

    p50, _, _ = policy_latency_shape(labels, probabilities, (0.5,), None)

    assert p50 == POLICY_CAP_MS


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
