from dataclasses import replace

import pytest

from src.ai.models import (
    CALLBACK_MODEL,
    DEDUP_MODEL,
    ENDING_MODEL,
    FRAUD_MODEL,
    MODEL_REGISTRY,
    POST_CALL_MODEL,
    REFLECTION_MODEL,
    STREAMING_STT_MODEL,
    SYNTHESIS_MODEL,
    TEAM_MODEL,
    VOICE_ANSWER_MODEL,
    Unit,
)
from src.enums.common import CurrencyEnum
from tests.manual.sim_unit_economics import (
    CALL_SHAPES,
    CALLBACK_AGENT,
    DEDUP_AGENT,
    END_AGENT,
    FRAUD_AGENT,
    POST_CALL_AGENT,
    REFLECTION_AGENT,
    TEAM_AGENT,
    active_plans,
    agent_call_rub,
    assert_rub_only,
    central_assumptions,
    compute_call_cost,
    compute_plan_month,
    generation_rub,
    main,
    telephony_rub,
    usage_breakpoints,
)


def test_primary_recognition_prices_each_submitted_utterance(monkeypatch):
    shape = CALL_SHAPES[1]
    assume = replace(central_assumptions(), tts_requests_per_call=0, interrupted_replies_per_call=0)
    before = compute_call_cost(shape, assume).known_subtotal()
    spec = MODEL_REGISTRY[STREAMING_STT_MODEL]
    monkeypatch.setitem(MODEL_REGISTRY, STREAMING_STT_MODEL, replace(spec, rates={Unit.INPUT_AUDIO_SECOND: 0}))
    after = compute_call_cost(shape, assume).known_subtotal()
    assert before - after == pytest.approx(shape.caller_turns * 0.1626)


@pytest.mark.parametrize("chars,units", [(180, 1), (250, 1), (251, 2)])
def test_primary_synthesis_is_billed_per_reply_not_only_platform_lines(monkeypatch, chars, units):
    shape = replace(CALL_SHAPES[1], assistant_chars_per_turn=chars)
    assume = replace(central_assumptions(), tts_requests_per_call=0, interrupted_replies_per_call=0)
    before = compute_call_cost(shape, assume).known_subtotal()
    spec = MODEL_REGISTRY[SYNTHESIS_MODEL]
    monkeypatch.setitem(MODEL_REGISTRY, SYNTHESIS_MODEL, replace(spec, rates={Unit.SYNTHESIS_REQUEST: 0}))
    after = compute_call_cost(shape, assume).known_subtotal()
    assert before - after == pytest.approx((shape.caller_turns + 1) * units * 0.25)


def test_generations_price_growing_context_and_only_cache_reusable_tokens(monkeypatch):
    shape = replace(CALL_SHAPES[0], caller_turns=2, caller_chars_per_turn=3, assistant_chars_per_turn=6)
    assume = replace(
        central_assumptions(),
        chars_per_token=1,
        system_prompt_chars=10,
        generation_extra_chars=0,
        generation_output_overhead_tokens=0,
        evidence_chars_per_caller_turn=2,
        extra_generations_per_caller_turn=0,
    )
    spec = MODEL_REGISTRY[VOICE_ANSWER_MODEL]
    monkeypatch.setitem(
        MODEL_REGISTRY,
        VOICE_ANSWER_MODEL,
        replace(spec, rates={Unit.INPUT_TEXT_TOKEN: 1, Unit.CACHED_INPUT_TEXT_TOKEN: 0.25, Unit.OUTPUT_TEXT_TOKEN: 2}),
    )
    assert generation_rub(shape, assume) == 97
    assert generation_rub(shape, replace(assume, prompt_cache_works=True)) == 66.25
    assert generation_rub(shape, replace(assume, extra_generations_per_caller_turn=1)) == 172


def test_conditional_agents_are_not_charged_on_every_solo_turn():
    shape, assume = CALL_SHAPES[1], central_assumptions()
    solo = compute_call_cost(shape, assume)
    assert solo.control_plane == agent_call_rub(END_AGENT, shape, assume)
    team = compute_call_cost(shape, replace(assume, team_routes_per_caller_turn=1, callback_extractions_per_call=3))
    assert team.control_plane - solo.control_plane == pytest.approx(
        shape.caller_turns * agent_call_rub(TEAM_AGENT, shape, assume)
        + 3 * agent_call_rub(CALLBACK_AGENT, shape, assume)
    )
    learning = compute_call_cost(shape, replace(assume, reflections_per_call=0.1))
    assert learning.post_call > solo.post_call
    assert (
        compute_call_cost(shape, replace(assume, reflections_per_call=0.1, dedup_checks_per_reflection=0)).post_call
        < learning.post_call
    )


def test_interrupted_requests_and_operator_recognition_are_not_free():
    shape = CALL_SHAPES[3]
    assume = replace(central_assumptions(), interrupted_replies_per_call=2, interruption_audio_seconds=16)
    cost = compute_call_cost(shape, assume)
    uninterrupted = compute_call_cost(shape, replace(assume, interrupted_replies_per_call=0))
    assert cost.speechkit_tts - uninterrupted.speechkit_tts == pytest.approx(2 * 0.25)
    assert cost.interruption_stt == pytest.approx(2 * 2 * 0.1626)
    assert cost.transfer_stt == pytest.approx(2 * 12 * 0.1626)
    assert uninterrupted.interruption_stt == 0
    assert compute_call_cost(CALL_SHAPES[1], assume).transfer_stt == 0


@pytest.mark.parametrize("model", ["speech-realtime-max-tts-live", "aliceai-llm-flash"])
def test_historical_tariffs_cannot_affect_native_scenarios(monkeypatch, model):
    shape = CALL_SHAPES[1]
    assume = replace(
        central_assumptions(),
        team_routes_per_caller_turn=1,
        callback_extractions_per_call=3,
        reflections_per_call=1,
    )
    before = compute_call_cost(shape, assume)
    spec = MODEL_REGISTRY[model]
    monkeypatch.setitem(MODEL_REGISTRY, spec.id, replace(spec, rates=dict.fromkeys(spec.rates, 1000)))
    assert compute_call_cost(shape, assume) == before


@pytest.mark.parametrize(
    "field,value",
    [("chars_per_token", 0), ("extra_generations_per_caller_turn", -1), ("recognition_tail_seconds", float("nan"))],
)
def test_invalid_usage_assumptions_do_not_create_fake_savings(field, value):
    with pytest.raises(ValueError):
        compute_call_cost(CALL_SHAPES[1], replace(central_assumptions(), **{field: value}))


def test_unknown_inbound_never_produces_a_margin():
    shape = replace(CALL_SHAPES[1], outbound_mobile=False)
    assume = central_assumptions()
    cost = compute_call_cost(shape, assume)
    assert cost.telephony is None and cost.total() is None
    assert cost.known_subtotal() > 0
    month = compute_plan_month(active_plans()[0], shape, assume, 1000, 50, 0)
    assert month.variable is None and month.contribution() is None and month.margin_pct() is None
    assert usage_breakpoints(active_plans()[0], shape, assume, 50) is None


@pytest.mark.parametrize(
    "model",
    [STREAMING_STT_MODEL, SYNTHESIS_MODEL, VOICE_ANSWER_MODEL],
)
def test_a_priced_model_currency_is_not_silently_relabelled_rub(monkeypatch, model):
    monkeypatch.setitem(MODEL_REGISTRY, model, replace(MODEL_REGISTRY[model], currency=CurrencyEnum.KZT))
    with pytest.raises(RuntimeError, match="not RUB-priced"):
        assert_rub_only()


def test_generation_is_priced_at_the_shipped_answer_model_not_the_agent_model(monkeypatch):
    shape, assume = CALL_SHAPES[1], central_assumptions()
    answer_model = VOICE_ANSWER_MODEL
    before = compute_call_cost(shape, assume).generation
    for model in ("aliceai-llm-flash", answer_model):
        spec = MODEL_REGISTRY[model]
        monkeypatch.setitem(MODEL_REGISTRY, model, replace(spec, rates=dict.fromkeys(spec.rates, 0.0)))
        after = compute_call_cost(shape, assume).generation
        assert (after == before) is (model == "aliceai-llm-flash")
    assert after == 0
    assert before > 0


@pytest.mark.parametrize(
    "agent,model",
    [
        (TEAM_AGENT, TEAM_MODEL),
        (CALLBACK_AGENT, CALLBACK_MODEL),
        (END_AGENT, ENDING_MODEL),
        (POST_CALL_AGENT, POST_CALL_MODEL),
        (FRAUD_AGENT, FRAUD_MODEL),
        (REFLECTION_AGENT, REFLECTION_MODEL),
        (DEDUP_AGENT, DEDUP_MODEL),
    ],
    ids=["team", "callback", "ending", "post-call", "fraud", "reflection", "dedup"],
)
def test_agent_estimate_uses_its_qualified_role_model_not_the_historical_default(monkeypatch, agent, model):
    shape, assume = CALL_SHAPES[1], central_assumptions()
    assert agent.model == model
    before = agent_call_rub(agent, shape, assume)
    for priced_model in ("aliceai-llm-flash", model):
        spec = MODEL_REGISTRY[priced_model]
        monkeypatch.setitem(MODEL_REGISTRY, priced_model, replace(spec, rates=dict.fromkeys(spec.rates, 0.0)))
        after = agent_call_rub(agent, shape, assume)
        assert (after == before) is (priced_model == "aliceai-llm-flash")
    assert after == 0
    assert before > 0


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


def test_search_is_priced_once_without_an_additional_answer_pipeline():
    assume = central_assumptions()
    shape = CALL_SHAPES[1]
    cost = compute_call_cost(shape, assume)
    no_knowledge = compute_call_cost(shape, replace(assume, kb_searches_per_caller_turn=0))
    assert cost.knowledge > 0
    assert cost.knowledge == pytest.approx(shape.caller_turns * assume.kb_searches_per_caller_turn * 0.3)
    assert cost.generation == no_knowledge.generation
    assert cost.total() - no_knowledge.total() == pytest.approx(cost.knowledge)


def test_monthly_bonus_expires_without_repricing_earlier_months():
    plan = active_plans()[0]
    assume = replace(central_assumptions(), partner_pct=10, partner_bonus_pct=10, number_revenue_monthly=0)
    first = compute_plan_month(plan, CALL_SHAPES[1], assume, 1000, 50, 0)
    later = compute_plan_month(plan, CALL_SHAPES[1], assume, 1000, 50, 3)
    revenue = (plan.monthly_price + max(0, 1000 - plan.included_minutes) * plan.price_per_extra_minute) / 100
    assert first.partner == revenue * 0.20
    assert later.partner == revenue * 0.10


@pytest.mark.parametrize("currency,fx", [(CurrencyEnum.BYN, 0.04), (CurrencyEnum.KZT, 5)])
def test_regional_revenue_is_not_multiplied_by_provider_fx(currency, fx):
    plan = replace(active_plans()[0], currency=currency, monthly_price=100_000)
    assume = replace(central_assumptions(), rub_to_currency=fx, number_revenue_monthly=0)
    month = compute_plan_month(plan, CALL_SHAPES[1], assume, plan.included_minutes, 50, 0)
    rub = compute_plan_month(
        replace(plan, currency=CurrencyEnum.RUB),
        CALL_SHAPES[1],
        replace(assume, rub_to_currency=1),
        plan.included_minutes,
        50,
        0,
    )
    assert month.recognized_revenue == 1000
    assert month.variable == pytest.approx(rub.variable * fx)
    assert month.fixed == pytest.approx(rub.fixed * fx)
    assert month.currency is currency


@pytest.mark.parametrize("overage_rate", [1000, 2500])
def test_breakpoints_reproduce_zero_contribution_not_a_mean_margin_guess(overage_rate):
    plan = replace(active_plans()[0], price_per_extra_minute=overage_rate)
    assume = replace(central_assumptions(), partner_pct=20, storage_rub_per_call_minute=4)
    boundaries = usage_breakpoints(plan, CALL_SHAPES[1], assume, 50)
    assert 0 < boundaries.first_loss_minutes < plan.included_minutes
    at_loss = compute_plan_month(plan, CALL_SHAPES[1], assume, boundaries.first_loss_minutes, 50, 0)
    assert at_loss.contribution() == pytest.approx(0, abs=1e-9)
    if overage_rate == 1000:
        assert boundaries.marginal_contribution_per_minute < 0
        assert boundaries.recovery_minutes is None
    else:
        assert boundaries.marginal_contribution_per_minute > 0
        assert boundaries.recovery_minutes > plan.included_minutes
        recovered = compute_plan_month(plan, CALL_SHAPES[1], assume, boundaries.recovery_minutes, 50, 0)
        assert recovered.contribution() == pytest.approx(0, abs=1e-9)


@pytest.mark.parametrize(
    "argv",
    [
        ["--currency", "BYN"],
        ["--currency", "KZT", "--rub-to-currency", "5"],
        ["--rub-to-currency", "5"],
        ["--answer-rate", "0"],
        ["--inbound-rub-per-minute", "nan"],
        ["--partner-pct", "101"],
        ["--learning-share", "1.01"],
        ["--extra-generations-per-turn", "-1"],
        ["--interruptions-per-call", "nan"],
        ["--callback-extractions", "-1"],
    ],
)
def test_invalid_or_implicitly_regional_inputs_are_rejected(argv):
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2


def test_cli_prints_unknown_inbound_costs_and_names_its_sources(capsys):
    assert main(["--inbound", "--partner-pct", "20"]) == 0
    output = capsys.readouterr().out
    assert "full margin suppressed" in output
    assert "UNKNOWN: carrier tariff missing" in output
    assert "NOT net profit" in output
    assert "2026-10-05" in output
    assert "speechkit-stt-streaming → deepseek-v4.1-flash-1017 → speechkit-livetts-v3" in output
    assert "Native generation" in output
    assert "Realtime audio" not in output
