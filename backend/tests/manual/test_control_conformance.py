import asyncio
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import RunUsage

from src.ai.models import MODEL_REGISTRY, Unit
from src.config import CONFIG
from src.enums.common import CurrencyEnum
from src.infrastructure import yandex
from src.infrastructure.timeweb import TIMEWEB_BASE_URL
from tests.manual import _agent_model
from tests.manual import check_control_conformance as conformance
from tests.manual._agent_model import BASELINE_AGENT_MODEL
from tests.manual._control_baseline import BaselineControlOutcome, ControlDecision, IntentOutcome, control_agent


def _isolated_conformance(monkeypatch):
    monkeypatch.setattr(conformance.control_module, "control_agent", control_agent)
    monkeypatch.delenv("AGENT_PROVIDER_OVERRIDE", raising=False)
    monkeypatch.delenv("AGENT_MODEL_OVERRIDE", raising=False)
    monkeypatch.setattr(
        yandex,
        "get_yandex_provider",
        lambda: OpenAIProvider(api_key="test", base_url=CONFIG.YANDEX_BASE_URL),
    )
    monkeypatch.setattr(
        _agent_model,
        "get_timeweb_provider",
        lambda: OpenAIProvider(api_key="test", base_url=TIMEWEB_BASE_URL),
    )
    monkeypatch.setattr(control_agent, "model", _agent_model.build_baseline_agent_model())
    monkeypatch.setattr(conformance, "TURN_SAMPLES", [])
    return conformance


def correct_outcome(scenario):
    target = next((teammate for teammate in scenario.teammates if teammate.name == scenario.target), None)
    return BaselineControlOutcome(
        action=scenario.expected or conformance.ControlAction.STAY,
        target=target,
        actions=list(scenario.expect_actions),
        pending_actions=list(scenario.expect_pending or ()),
        usage=RunUsage(input_tokens=100, cache_read_tokens=40, output_tokens=10),
        intent=scenario.expect_intent or conformance.CallerIntentEnum.UNKNOWN,
    )


def test_complete_banks_retain_every_repeat_and_reset_cost_samples(monkeypatch, capsys):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    assert harness.SCENARIOS
    repeats = 3
    invocations = len(harness.SCENARIOS) * repeats
    for drifted in (False, True):
        outcomes = [correct_outcome(scenario) for scenario in harness.SCENARIOS for _ in range(repeats)]
        if drifted:
            outcomes = [replace(outcome, action=harness.ControlAction.END, actions=[]) for outcome in outcomes]
        decide = AsyncMock(side_effect=outcomes)
        monkeypatch.setattr(harness, "_classify", decide)
        monkeypatch.setattr(sys, "argv", ["check_control_conformance", "--repeats", str(repeats)])
        if drifted:
            with pytest.raises(SystemExit) as error:
                asyncio.run(harness.main())
            assert error.value.code == 1
        else:
            asyncio.run(harness.main())
        output = capsys.readouterr().out
        assert decide.await_count == invocations
        assert output.count("outcomes=") == len(harness.SCENARIOS)
        assert len(harness.TURN_SAMPLES) == invocations
        assert f"n={invocations}" in output
        assert f"planned invocations={invocations}" in output


def test_intent_cases_reject_a_correct_action_with_the_wrong_intent(monkeypatch):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    for scenario in harness.SCENARIOS:
        if scenario.expect_intent is None:
            continue
        correct = correct_outcome(scenario)
        for wrong in harness.CallerIntentEnum:
            if wrong is scenario.expect_intent:
                continue
            monkeypatch.setattr(harness, "_classify", AsyncMock(return_value=replace(correct, intent=wrong)))
            result = asyncio.run(harness.run_scenario(scenario, 1))
            assert (result.hits, result.errors) == (0, 0), scenario.label


def test_one_unrequested_action_fails_even_when_all_category_floors_pass(monkeypatch):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    outcomes = [correct_outcome(scenario) for scenario in harness.SCENARIOS]
    index = next(i for i, scenario in enumerate(harness.SCENARIOS) if scenario.category == "end")
    outcomes[index] = replace(outcomes[index], actions=[harness.SideActionEnum.SCHEDULE_CALLBACK])
    monkeypatch.setattr(harness, "_classify", AsyncMock(side_effect=outcomes))
    monkeypatch.setattr(sys, "argv", ["check_control_conformance", "--repeats", "1"])

    with pytest.raises(SystemExit) as error:
        asyncio.run(harness.main())

    assert error.value.code == 1


def test_pending_request_loss_and_narrated_completion_fail_at_scenario_entry(monkeypatch):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    checked = set()
    for scenario in harness.SCENARIOS:
        if scenario.expect_pending is None:
            continue
        correct = correct_outcome(scenario)
        wrong = [] if scenario.expect_pending else [harness.CALLBACK]
        monkeypatch.setattr(harness, "_classify", AsyncMock(return_value=replace(correct, pending_actions=wrong)))
        result = asyncio.run(harness.run_scenario(scenario, 1))
        assert (result.hits, result.errors) == (0, 0), scenario.label
        assert harness._classify.await_args.args[-3] == dict(scenario.completed_actions)
        assert harness._classify.await_args.args[-2] is False
        checked.add(scenario.label)
    assert {
        "hold callback despite an unsupported refusal",
        "hold callback after an unverified completion claim",
        "hold appointment request with farewell",
        "hold confirmed appointment",
        "hold confirmed delivery",
    } <= checked


def test_inconclusive_banks_neither_retry_nor_hide_exhausted_attempts(monkeypatch, capsys):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    invocations = len(harness.SCENARIOS) * 3
    for recovers_after_bank in (True, False):
        failed = BaselineControlOutcome(harness.ControlAction.STAY, None, None, failed=True)
        later = [
            correct_outcome(scenario) if recovers_after_bank else failed
            for scenario in harness.SCENARIOS
            for _ in range(3)
        ]
        decide = AsyncMock(side_effect=[failed] * invocations + later * 2)
        monkeypatch.setattr(harness, "_classify", decide)
        monkeypatch.setattr(sys, "argv", ["check_control_conformance", "--repeats", "3"])
        with pytest.raises(SystemExit) as error:
            asyncio.run(harness.main())
        output = capsys.readouterr().out
        assert error.value.code == 2
        assert decide.await_count == invocations
        assert output.count("outcomes=") == len(harness.SCENARIOS)
        assert output.count("'ERROR'") == invocations
        assert "cost/turn: unknown" in output


def test_failed_invocations_remain_ordered_and_cannot_be_scored_as_stay(monkeypatch):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    scenario = next(case for case in harness.SCENARIOS if case.category == "stay")
    decide = AsyncMock(
        side_effect=[
            RuntimeError("offline failure"),
            BaselineControlOutcome(harness.ControlAction.STAY, None, None),
            replace(correct_outcome(scenario), failed=True),
            correct_outcome(scenario),
        ]
    )
    monkeypatch.setattr(harness, "_classify", decide)
    result = asyncio.run(harness.run_scenario(scenario, 4))
    assert result.outcomes == ("ERROR:RuntimeError", "ERROR", "ERROR", "stay pending=[]")
    assert (result.hits, result.errors) == (1, 3)
    assert decide.await_count == 4
    assert harness.score([result])["stay"].verdict == harness.INCONCLUSIVE


def test_invalid_repeat_counts_are_rejected_before_any_invocation(monkeypatch):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    decide = AsyncMock()
    monkeypatch.setattr(harness, "_classify", decide)
    for repeats in (0, -1):
        monkeypatch.setattr(sys, "argv", ["check_control_conformance", "--repeats", str(repeats)])
        with pytest.raises(SystemExit) as error:
            asyncio.run(harness.main())
        assert error.value.code == 2
        with pytest.raises(ValueError):
            asyncio.run(harness.run_scenario(harness.SCENARIOS[0], repeats))
    with pytest.raises(TypeError):
        harness.run_scenario(harness.SCENARIOS[0])
    for flags in (["--concurrency", "0"], ["--only", "no such scenario"]):
        monkeypatch.setattr(sys, "argv", ["check_control_conformance", "--repeats", "1", *flags])
        with pytest.raises(SystemExit) as error:
            asyncio.run(harness.main())
        assert error.value.code == 2
    decide.assert_not_awaited()


def test_cli_identity_and_cost_use_bound_model_provider_and_cached_usage(monkeypatch, capsys):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    variants = [
        ("yandex", BASELINE_AGENT_MODEL, "0.009000 RUB"),
        ("yandex", "yandexgpt-5.1", "0.088000 RUB"),
        ("timeweb", BASELINE_AGENT_MODEL, "unknown"),
        ("timeweb", "yandexgpt-5.1", "unknown"),
        ("timeweb", f"gpt://{CONFIG.YANDEX_FOLDER_ID}/{BASELINE_AGENT_MODEL}", "unknown"),
        ("yandex", f"{BASELINE_AGENT_MODEL}/latest", "unknown"),
        ("yandex", "unregistered-model", "unknown"),
    ]
    for provider, model_name, expected_cost in variants:
        monkeypatch.setenv("AGENT_PROVIDER_OVERRIDE", provider)
        monkeypatch.setenv("AGENT_MODEL_OVERRIDE", model_name)
        model = _agent_model.build_baseline_agent_model()
        monkeypatch.setattr(control_agent, "model", model)
        monkeypatch.setenv("AGENT_MODEL_OVERRIDE", "not-the-already-bound-model")
        outcomes = [correct_outcome(scenario) for scenario in harness.SCENARIOS]
        monkeypatch.setattr(harness, "_classify", AsyncMock(side_effect=outcomes))
        monkeypatch.setattr(sys, "argv", ["check_control_conformance", "--repeats", "1"])
        asyncio.run(harness.main())
        output = capsys.readouterr().out
        assert output.startswith(f"Historical classifier baseline | model={model.model_name} | base={model.base_url}")
        assert f"cost/turn: {expected_cost}" in output, (provider, model_name)
        assert f"n={len(harness.SCENARIOS)}" in output
    foreign_folder = "x" * len(CONFIG.YANDEX_FOLDER_ID)
    model = yandex.YandexChatModel(
        f"gpt://{foreign_folder}/{BASELINE_AGENT_MODEL}",
        provider=yandex.get_yandex_provider(),
    )
    assert harness.priced_model(model) is None


def test_missing_rates_are_unknown_and_explicit_zero_and_currency_are_preserved(monkeypatch, capsys):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    spec = MODEL_REGISTRY[BASELINE_AGENT_MODEL]
    units = (Unit.INPUT_TEXT_TOKEN, Unit.CACHED_INPUT_TEXT_TOKEN, Unit.OUTPUT_TEXT_TOKEN)
    variants = [
        ({Unit.INPUT_TEXT_TOKEN: 1.0}, CurrencyEnum.RUB, "unknown"),
        ({Unit.INPUT_TEXT_TOKEN: 1.0, Unit.OUTPUT_TEXT_TOKEN: 1.0}, CurrencyEnum.RUB, "unknown"),
        (dict.fromkeys(units, 0.0), CurrencyEnum.RUB, "0.000000 RUB"),
        (dict.fromkeys(units, 1.0), CurrencyEnum.USD, "110.000000 USD"),
    ]
    scenario = harness.SCENARIOS[0]
    monkeypatch.setattr(harness, "_classify", AsyncMock(return_value=correct_outcome(scenario)))
    asyncio.run(harness.run_scenario(scenario, 1))
    for rates, currency, expected in variants:
        monkeypatch.setitem(MODEL_REGISTRY, BASELINE_AGENT_MODEL, replace(spec, rates=rates, currency=currency))
        harness.print_turn_cost()
        assert f"cost/turn: {expected}" in capsys.readouterr().out, (rates, currency)


def test_unmapped_or_missing_usage_never_becomes_a_complete_cost_estimate(monkeypatch, capsys):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    usage = correct_outcome(harness.SCENARIOS[0]).usage
    variants = [
        [],
        [usage, None],
        [replace(usage, input_tokens=1)],
        [replace(usage, cache_write_tokens=1)],
        [replace(usage, input_audio_tokens=1)],
        [replace(usage, cache_audio_read_tokens=1)],
        [replace(usage, output_audio_tokens=1)],
        [replace(usage, tool_calls=1)],
        [replace(usage, details={"unpriced_provider_unit": 1})],
    ]
    for samples in variants:
        monkeypatch.setattr(harness, "TURN_SAMPLES", [(1.0, sample) for sample in samples])
        harness.print_turn_cost()
        assert "cost/turn: unknown" in capsys.readouterr().out, samples


def test_every_scenario_requires_exact_side_actions_at_the_scorer_entry(monkeypatch):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    assert harness.SCENARIOS
    for scenario in harness.SCENARIOS:
        good = correct_outcome(scenario)
        extra = next(
            action
            for action in harness.SideActionEnum
            if action not in scenario.expect_actions
            and not (scenario.absorbs_repeat_booking and action is harness.SideActionEnum.SCHEDULE_CALLBACK)
        )
        variants = [good, replace(good, actions=[*good.actions, extra])]
        if good.actions:
            variants.append(replace(good, actions=[]))
        for index, outcome in enumerate(variants):
            monkeypatch.setattr(harness, "_classify", AsyncMock(return_value=outcome))
            result = asyncio.run(harness.run_scenario(scenario, 1))
            assert (result.hits, result.errors) == (int(index == 0), 0), (scenario.label, outcome.actions)
            if index == 1:
                assert extra.value in result.outcomes[0], scenario.label


ABSORBING = {
    "end after a completed callback",
    "end while keeping a booked callback",
    "end with thanks after a timed callback report",
    "end while waiting after an ASAP callback report",
    "end with agreement after a moved callback report",
    "not-end assistant goodbye is not caller goodbye",
}


def test_only_scenarios_that_add_no_new_terms_to_a_completed_booking_absorb_its_repeat(monkeypatch):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    absorbing = [scenario for scenario in harness.SCENARIOS if scenario.absorbs_repeat_booking]
    assert {scenario.label for scenario in absorbing} == ABSORBING
    for scenario in absorbing:
        assert harness.SideActionEnum.SCHEDULE_CALLBACK in dict(scenario.completed_actions), scenario.label
        assert harness.SideActionEnum.SCHEDULE_CALLBACK not in scenario.expect_actions, scenario.label


def test_a_repeat_of_the_completed_booking_is_reported_and_absorbed_only_where_declared(monkeypatch):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    completed = [scenario for scenario in harness.SCENARIOS if scenario.completed_actions]
    assert {scenario.label for scenario in completed} > ABSORBING
    for scenario in completed:
        good = correct_outcome(scenario)
        repeat = replace(good, actions=[*good.actions, harness.SideActionEnum.SCHEDULE_CALLBACK])
        monkeypatch.setattr(harness, "_classify", AsyncMock(return_value=repeat))
        result = asyncio.run(harness.run_scenario(scenario, 1))
        absorbed = scenario.label in ABSORBING
        assert (result.hits, result.unexpected_actions, result.absorbed_repeats) == (
            (1, 0, 1) if absorbed else (0, 1, 0)
        ), scenario.label
        assert ("absorbed=schedule_callback" in result.outcomes[0]) is absorbed


def test_an_absorbed_repeat_booking_is_reported_without_failing_the_bank(monkeypatch, capsys):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    outcomes = []
    for scenario in harness.SCENARIOS:
        good = correct_outcome(scenario)
        if scenario.label in ABSORBING:
            good = replace(good, actions=[*good.actions, harness.SideActionEnum.SCHEDULE_CALLBACK])
        outcomes.append(good)
    monkeypatch.setattr(harness, "_classify", AsyncMock(side_effect=outcomes))
    monkeypatch.setattr(sys, "argv", ["check_control_conformance", "--repeats", "1"])

    asyncio.run(harness.main())

    output = capsys.readouterr().out
    assert "UNREQUESTED ACTIONS" not in output
    assert "repeat bookings absorbed by the committed terms [baseline]" in output
    assert all(f"{label} (1/1)" in output for label in ABSORBING)
    assert "control plane holds" in output


class ScriptedAgent:
    def __init__(self, action):
        self.decision = ControlDecision(action=action, target_index=0, confidence=0.9)

    async def run(self, prompt, instructions):
        await asyncio.sleep(0)
        return SimpleNamespace(output=self.decision, usage=RunUsage(input_tokens=10, output_tokens=5))


class SuspendingTimeout:
    def __init__(self, _seconds):
        pass

    async def __aenter__(self):
        await asyncio.sleep(0)

    async def __aexit__(self, *_args):
        return False


def test_concurrent_arms_each_answer_with_their_own_agent(monkeypatch):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    monkeypatch.setattr(
        harness,
        "decide_intent",
        AsyncMock(return_value=IntentOutcome(harness.CallerIntentEnum.OTHER, 1.0, None, False)),
    )
    monkeypatch.setattr(harness.control_module.asyncio, "timeout", SuspendingTimeout)
    scenario = next(scenario for scenario in harness.SCENARIOS if scenario.label == "end clear goodbye")
    arms = {
        harness.BASELINE_ARM: ScriptedAgent(harness.ControlAction.END),
        harness.CANDIDATE_ARM: ScriptedAgent(harness.ControlAction.STAY),
    }

    results = asyncio.run(harness._evaluate(4, arms, 8, [scenario]))

    assert results[harness.BASELINE_ARM][0].outcomes == ("end pending=[]",) * 4
    assert results[harness.CANDIDATE_ARM][0].outcomes == ("stay pending=[]",) * 4


def test_conformance_uses_the_same_intent_owner_without_reviving_a_blocked_end(monkeypatch):
    harness = _isolated_conformance(monkeypatch)
    broad = BaselineControlOutcome(
        harness.ControlAction.STAY,
        None,
        RunUsage(input_tokens=10),
        intent=harness.CallerIntentEnum.QUESTION,
    )
    monkeypatch.setattr(harness, "decide_action", AsyncMock(return_value=broad))
    narrow = IntentOutcome(harness.CallerIntentEnum.OTHER, 1.0, RunUsage(input_tokens=5), False)
    monkeypatch.setattr(harness, "decide_intent", AsyncMock(return_value=narrow))
    outcome = asyncio.run(harness._classify([], [], "Ассистент", None, False, {}, False, True))
    assert outcome.action is harness.ControlAction.STAY
    assert outcome.intent is harness.CallerIntentEnum.OTHER
    assert outcome.usage is broad.usage
    assert harness.decide_action.await_count == harness.decide_intent.await_count == 1


def test_a_failed_intent_call_is_inconclusive_only_where_intent_is_scored(monkeypatch):
    harness = _isolated_conformance(monkeypatch)
    broad = BaselineControlOutcome(
        harness.ControlAction.STAY,
        None,
        RunUsage(input_tokens=10),
        intent=harness.CallerIntentEnum.QUESTION,
    )
    monkeypatch.setattr(harness, "decide_action", AsyncMock(return_value=broad))
    failed = IntentOutcome(harness.CallerIntentEnum.UNKNOWN, 0.0, None, True)
    monkeypatch.setattr(harness, "decide_intent", AsyncMock(return_value=failed))
    scored = asyncio.run(harness._classify([], [], "Ассистент", None, False, {}, False, True))
    routing = asyncio.run(harness._classify([], [], "Ассистент", None, False, {}, False, False))
    assert scored.failed
    assert not routing.failed
    assert routing.intent is harness.CallerIntentEnum.QUESTION
    scenario = next(scenario for scenario in harness.SCENARIOS if scenario.expect_intent is not None)
    result = asyncio.run(harness.run_scenario(scenario, 2))
    assert (result.errors, result.hits) == (2, 0)


def test_only_runs_the_named_scenarios_in_suite_order(monkeypatch, capsys):
    isolated_conformance = _isolated_conformance(monkeypatch)
    harness = isolated_conformance
    first, second = harness.SCENARIOS[1], harness.SCENARIOS[3]
    outcomes = [correct_outcome(scenario) for scenario in (first, second) for _ in range(2)]
    monkeypatch.setattr(harness, "_classify", AsyncMock(side_effect=outcomes))
    monkeypatch.setattr(
        sys,
        "argv",
        ["check_control_conformance", "--repeats", "2", "--only", second.label, first.label],
    )

    asyncio.run(harness.main())

    output = capsys.readouterr().out
    assert harness._classify.await_count == 4
    assert output.count("outcomes=") == 2
    assert output.index(first.label) < output.index(second.label)
    assert "scenarios=2" in output
