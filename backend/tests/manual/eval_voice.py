import argparse
import asyncio
import sys
from dataclasses import dataclass

from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext

from ._conversation_spec import (
    SCENARIOS,
    CallEnded,
    ConvResult,
    Phrases,
    SpokeAloud,
    ToolArgs,
    ToolsFired,
    _all_passed,
    _print_rates,
    _setup_assistant,
    persona_conversation,
)
from ._helper import API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers
from ._judge import judge_goal
from ._web_call import bearer_token


@dataclass
class GoalMet(Evaluator):
    goal: str

    async def evaluate(self, ctx: EvaluatorContext) -> EvaluationReason:
        verdict = await judge_goal(self.goal, ctx.output.dialogue)
        return EvaluationReason(value=verdict.passed, reason=verdict.reason)


def _make_task(base_url: str, auth: dict):
    token = bearer_token(auth)

    async def run(scenario) -> ConvResult:
        assistant_id = await _setup_assistant(base_url, auth, scenario)
        result = await persona_conversation(token, assistant_id, scenario.persona, scenario.caller_may_hang_up)
        print(f"\n── {scenario.name} (VOICE) ──")
        for ln in result.dialogue.split("\n"):
            print(f"  {ln}")
        print(f"  tools: {result.tools or 'none'}")
        return result

    return run


def _build_dataset(only: list[str]) -> Dataset:
    cases = []
    for s in SCENARIOS:
        if only and s.name not in only:
            continue
        evaluators = (GoalMet(s.expect.goal),) if s.expect.goal else ()
        cases.append(Case(name=s.name, inputs=s, metadata=s.expect, evaluators=evaluators))
    return Dataset(
        name="alloya-voice",
        cases=cases,
        evaluators=[CallEnded(), ToolsFired(), Phrases(), ToolArgs(), SpokeAloud()],
    )


async def main_async(only: list[str], repeat: int) -> int:
    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    dataset = _build_dataset(only)
    if not dataset.cases:
        print(f"No scenarios match {only}. Available: {[s.name for s in SCENARIOS]}")
        return 2
    report = await dataset.evaluate(_make_task(API_BASE_URL, auth), max_concurrency=1, repeat=repeat)
    print()
    report.print(include_input=False, include_output=False, include_durations=True, include_reasons=True)
    _print_rates(report)
    print(
        "\nNote: voice mode spells digits ('тысяча пятьсот'), so digit must_say/_not_say may misfire — the judge is authoritative."
    )
    return 0 if _all_passed(report) else 1


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Audio web-call behavioral eval (persona → TTS → realtime voice → judge)."
    )
    parser.add_argument("--only", nargs="+", default=[], help="Run only these scenario names.")
    parser.add_argument("--repeat", type=int, default=1, help="Run each scenario N times (audio is non-deterministic).")
    args = parser.parse_args()
    sys.exit(asyncio.run(main_async(args.only, args.repeat)))


if __name__ == "__main__":
    main()
