import argparse
import asyncio
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import _reception_scenarios as reception_scenarios
from . import _robustness_scenarios as robustness
from . import _role_scenarios as role_scenarios
from ._conversation_runner import (
    Scenario,
    configured_assistant,
    conversation_parser,
    report_runs,
    run_batch,
    select_scenarios,
)
from ._helper import API_BASE_URL, check_server, get_auth_headers
from ._team_scenarios import MEMBERS, SCENARIOS, assistant_config, setup_team
from .smart_turn import _holdout_diagnostics as caller_holdout


@dataclass(frozen=True)
class ScenarioSet:
    scenarios: list[Scenario]
    setup: Callable[[dict], tuple[str, dict]]
    source: Path


def setup_team_set(auth_headers: dict) -> tuple[str, dict]:
    return setup_team(auth_headers), {name: assistant_config(name) for name in MEMBERS}


SETS = {
    "team": ScenarioSet(SCENARIOS, setup_team_set, Path(__file__).with_name("_team_scenarios.py")),
    "reception": ScenarioSet(
        reception_scenarios.SCENARIOS,
        reception_scenarios.setup_reception,
        Path(reception_scenarios.__file__),
    ),
    "robustness": ScenarioSet(
        robustness.DEPTH + robustness.NOISE + robustness.ADVERSARIAL,
        setup_team_set,
        Path(robustness.__file__),
    ),
    "peer": ScenarioSet(robustness.PEER, robustness.setup_peer_team, Path(robustness.__file__)),
    **{
        key: ScenarioSet(cases, setup, Path(role_scenarios.__file__))
        for key, (cases, setup) in role_scenarios.ROLE_SETS.items()
    },
}


async def main(args: argparse.Namespace) -> int:
    if args.set == ["caller-holdout"]:
        bank_cases, fixture = caller_holdout.conversation_cases(args.caller_bank)
        scenarios = select_scenarios(bank_cases, args.only, None)
    else:
        groups = [SETS[key] for key in args.set]
        cases = [case for group in groups for case in group.scenarios]
        if len({case.key for case in cases}) != len(cases):
            raise ValueError("Selected sets contain duplicate scenario keys")
        scenarios = select_scenarios(cases, args.only, args.holdout)
    if args.list:
        for scenario in scenarios:
            print(f"{scenario.key}: {', '.join(scenario.scenario_ids)} — {scenario.expect}")
        return 0
    rows = []
    report_runs(rows, args.output, scenarios, args.runs)
    check_server(API_BASE_URL)
    auth_headers = get_auth_headers(API_BASE_URL, args.email, args.password)
    if args.set == ["caller-holdout"]:
        entry_id = configured_assistant(auth_headers, "EOU cached caller holdout", fixture)
        await run_batch(
            scenarios, entry_id, args, rows, fixture, scenarios, {Path(__file__), Path(caller_holdout.__file__)}
        )
    else:
        setups = {}
        for group in groups:
            setups.setdefault(group.setup, set()).update(case.key for case in group.scenarios)
        for setup, keys in setups.items():
            batch = [case for case in scenarios if case.key in keys]
            if batch:
                auth_headers.refresh_if_needed()
                entry_id, fixture = setup(auth_headers)
                await run_batch(
                    batch,
                    entry_id,
                    args,
                    rows,
                    fixture,
                    scenarios,
                    {
                        Path(__file__),
                        *(group.source for group in groups),
                        *(
                            {role_scenarios.TEMPLATE_SOURCE}
                            if any(key in role_scenarios.ROLE_SETS for key in args.set)
                            else set()
                        ),
                    },
                )
    print(f"Evidence: {args.output}")
    return 0 if report_runs(rows, args.output, scenarios, args.runs) else 1


def parse_args() -> argparse.Namespace:
    parser = conversation_parser(
        "Scripted voice conversations over the real /web-call, scored per turn by deterministic checks: "
        "every failed or incomplete run fails the local gate.",
        "conversations",
    )
    parser.add_argument(
        "--set",
        choices=sorted((*SETS, "roles", "caller-holdout")),
        nargs="+",
        default=["team"],
        help="select one or more conversation sets; cached caller holdout runs separately",
    )
    parser.add_argument("--caller-bank", type=Path)
    parser.add_argument("--list", action="store_true", help="list selected cases without connecting or spending")
    args = parser.parse_args()
    if "roles" in args.set:
        args.set = [key for group in args.set for key in (role_scenarios.ROLE_SETS if group == "roles" else [group])]
    if len(set(args.set)) != len(args.set):
        parser.error("Select each scenario set once")
    if "caller-holdout" in args.set:
        if args.set != ["caller-holdout"] or args.caller_bank is None or args.holdout:
            parser.error("Caller holdout requires --caller-bank, no other sets and no text replacements")
    elif args.caller_bank:
        parser.error("--caller-bank requires --set caller-holdout")
    return args


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
