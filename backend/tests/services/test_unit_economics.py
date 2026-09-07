from dataclasses import replace

import pytest
from tests.manual.sim_unit_economics import (
    CALL_SHAPES,
    active_plans,
    assert_rub_only,
    central_assumptions,
    compute_call_cost,
    compute_plan_month,
    main,
    telephony_rub,
    usage_breakpoints,
)

from src.ai.models import MODEL_REGISTRY, STREAMING_STT_MODEL, SYNTHESIS_MODEL
from src.enums.billing import BillingIntervalEnum
from src.enums.common import CurrencyEnum


def test_unknown_inbound_never_produces_a_margin():
    shape = replace(CALL_SHAPES[1], outbound_mobile=False)
    assume = central_assumptions()
    cost = compute_call_cost(shape, assume)
    assert cost.telephony is None and cost.total() is None
    assert cost.known_subtotal() > 0
    month = compute_plan_month(active_plans()[0], shape, assume, 1000, 50, 0)
    assert month.variable is None and month.contribution() is None and month.margin_pct() is None
    assert usage_breakpoints(active_plans()[0], shape, assume, 50) is None


@pytest.mark.parametrize("model", [STREAMING_STT_MODEL, SYNTHESIS_MODEL])
def test_speechkit_currency_is_not_silently_relabelled_rub(monkeypatch, model):
    monkeypatch.setitem(MODEL_REGISTRY, model, replace(MODEL_REGISTRY[model], currency=CurrencyEnum.KZT))
    with pytest.raises(RuntimeError, match="not RUB-priced"):
        assert_rub_only()


def test_explicit_free_inbound_is_a_hypothesis_that_can_be_evaluated():
    shape = replace(CALL_SHAPES[1], outbound_mobile=False)
    cost = compute_call_cost(shape, replace(central_assumptions(), inbound_rub_per_minute=0))
    assert cost.telephony == 0 and cost.total() == cost.known_subtotal()


def test_marking_scales_with_attempts_not_minutes():
    assume = central_assumptions()
    quarter = compute_call_cost(CALL_SHAPES[1], replace(assume, outbound_answer_rate=0.25))
    all_answered = compute_call_cost(CALL_SHAPES[1], replace(assume, outbound_answer_rate=1))
    assert quarter.markirovka == pytest.approx(1.20)
    assert all_answered.markirovka == pytest.approx(0.30)
    assert quarter.total() - all_answered.total() == pytest.approx(0.90)


@pytest.mark.parametrize("rate", [0, -0.1, 1.01])
def test_invalid_answer_rate_cannot_generate_fake_economics(rate):
    with pytest.raises(ValueError):
        compute_call_cost(CALL_SHAPES[1], replace(central_assumptions(), outbound_answer_rate=rate))


def test_transfer_prices_both_carrier_legs():
    assume = central_assumptions()
    shape = CALL_SHAPES[3]
    assert telephony_rub(shape, assume) == pytest.approx((5 + 3) * 1.76)
    inbound = replace(shape, outbound_mobile=False)
    assert telephony_rub(inbound, replace(assume, inbound_rub_per_minute=0)) == pytest.approx(3 * 1.76)


def test_native_search_and_managed_compensation_are_not_free():
    assume = central_assumptions()
    shape = CALL_SHAPES[1]
    cost = compute_call_cost(shape, assume)
    no_knowledge = compute_call_cost(
        shape, replace(assume, kb_searches_per_caller_turn=0, kb_compensations_per_caller_turn=0)
    )
    assert cost.knowledge > 0
    assert cost.total() - no_knowledge.total() == pytest.approx(cost.knowledge)


@pytest.mark.parametrize("plan", active_plans(), ids=lambda plan: plan.slug)
def test_annual_cash_converges_to_recognized_full_year_contribution(plan):
    assume = replace(
        central_assumptions(),
        billing_interval=BillingIntervalEnum.YEARLY,
        partner_pct=20,
        partner_bonus_pct=10,
    )
    months = [compute_plan_month(plan, CALL_SHAPES[1], assume, plan.included_minutes, 50, i) for i in range(12)]
    assert months[0].cash_received > months[0].recognized_revenue * 10
    assert months[1].cash_received == assume.number_revenue_monthly
    assert months[0].deferred_subscription_revenue == pytest.approx(plan.yearly_price / 100 * 11 / 12)
    assert months[-1].deferred_subscription_revenue == 0
    assert sum(month.cash_received for month in months) == pytest.approx(
        sum(month.recognized_revenue for month in months)
    )
    assert sum(month.cash_after_costs() for month in months) == pytest.approx(
        sum(month.contribution() for month in months)
    )
    assert months[0].cash_after_costs() > 0
    assert months[0].contribution() < 0


def test_annual_bonus_applies_to_original_prepaid_subscription_not_just_three_service_months():
    plan = active_plans()[0]
    assume = replace(
        central_assumptions(),
        billing_interval=BillingIntervalEnum.YEARLY,
        partner_pct=10,
        partner_bonus_pct=10,
        number_revenue_monthly=0,
    )
    months = [compute_plan_month(plan, CALL_SHAPES[1], assume, 1000, 50, i) for i in range(12)]
    assert sum(month.partner for month in months) == pytest.approx(plan.yearly_price / 100 * 0.20)
    assert months[0].partner_cash == pytest.approx(plan.yearly_price / 100 * 0.20)
    assert months[1].partner_cash == 0


def test_monthly_bonus_expires_without_repricing_earlier_months():
    plan = active_plans()[0]
    assume = replace(central_assumptions(), partner_pct=10, partner_bonus_pct=10, number_revenue_monthly=0)
    first = compute_plan_month(plan, CALL_SHAPES[1], assume, 1000, 50, 0)
    later = compute_plan_month(plan, CALL_SHAPES[1], assume, 1000, 50, 3)
    assert first.partner == plan.monthly_price / 100 * 0.20
    assert later.partner == plan.monthly_price / 100 * 0.10


@pytest.mark.parametrize("currency,fx", [(CurrencyEnum.BYN, 0.04), (CurrencyEnum.KZT, 5)])
def test_regional_revenue_is_not_multiplied_by_provider_fx(currency, fx):
    plan = replace(active_plans()[0], currency=currency, monthly_price=100_000)
    assume = replace(central_assumptions(), rub_to_currency=fx, number_revenue_monthly=0)
    month = compute_plan_month(plan, CALL_SHAPES[1], assume, 1000, 50, 0)
    rub = compute_plan_month(
        replace(plan, currency=CurrencyEnum.RUB),
        CALL_SHAPES[1],
        replace(assume, rub_to_currency=1),
        1000,
        50,
        0,
    )
    assert month.recognized_revenue == 1000
    assert month.variable == pytest.approx(rub.variable * fx)
    assert month.fixed == pytest.approx(rub.fixed * fx)
    assert month.currency is currency


def test_breakpoints_reproduce_zero_contribution_not_a_mean_margin_guess():
    plan = active_plans()[0]
    assume = replace(central_assumptions(), billing_interval=BillingIntervalEnum.YEARLY, partner_pct=20)
    boundaries = usage_breakpoints(plan, CALL_SHAPES[1], assume, 50)
    assert 0 < boundaries.first_loss_minutes < plan.included_minutes
    at_loss = compute_plan_month(plan, CALL_SHAPES[1], assume, boundaries.first_loss_minutes, 50, 0)
    assert at_loss.contribution() == pytest.approx(0, abs=1e-9)
    assert boundaries.marginal_contribution_per_minute < 0


@pytest.mark.parametrize(
    "argv",
    [
        ["--currency", "BYN"],
        ["--currency", "KZT", "--rub-to-currency", "5"],
        ["--rub-to-currency", "5"],
        ["--answer-rate", "0"],
        ["--inbound-rub-per-minute", "nan"],
        ["--partner-pct", "101"],
    ],
)
def test_invalid_or_implicitly_regional_inputs_are_rejected(argv):
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2


def test_cli_prints_unknown_inbound_and_cash_recognition(capsys):
    assert main(["--inbound", "--partner-pct", "20", "--interval", "yearly"]) == 0
    output = capsys.readouterr().out
    assert "full margin suppressed" in output
    assert "UNKNOWN: carrier tariff missing" in output
    assert "NOT net profit" in output
    assert "2026-09-06" in output
