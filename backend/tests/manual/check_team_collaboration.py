import argparse
import asyncio
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import _reception_scenarios as reception_scenarios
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
    key: str
    scenarios: list[Scenario]
    setup: Callable[[dict], tuple[str, dict]]


def setup_team_set(auth_headers: dict) -> tuple[str, dict]:
    return setup_team(auth_headers), {name: assistant_config(name) for name in MEMBERS}


SETS = {
    "team": ScenarioSet("team", SCENARIOS, setup_team_set),
    "reception": ScenarioSet("reception", reception_scenarios.SCENARIOS, reception_scenarios.setup_reception),
}


async def main(args: argparse.Namespace) -> int:
    if args.set == "caller-holdout":
        if not args.caller_bank or args.holdout:
            raise ValueError("Caller holdout requires --caller-bank and does not accept text replacements")
        bank_cases, fixture = caller_holdout.conversation_cases(args.caller_bank)
        scenarios = select_scenarios(bank_cases, args.only, None)
    else:
        if args.caller_bank:
            raise ValueError("--caller-bank requires --set caller-holdout")
        scenario_set = SETS[args.set]
        scenarios = select_scenarios(scenario_set.scenarios, args.only, args.holdout)
    rows = []
    report_runs(rows, args.output, scenarios, args.runs)
    check_server(API_BASE_URL)
    auth_headers = get_auth_headers(API_BASE_URL, args.email, args.password)
    if args.set == "caller-holdout":
        entry_id = configured_assistant(auth_headers, "EOU cached caller holdout", fixture)
    else:
        entry_id, fixture = scenario_set.setup(auth_headers)
    await run_batch(scenarios, entry_id, args, rows, fixture, scenarios)
    print(f"Evidence: {args.output}")
    return 0 if report_runs(rows, args.output, scenarios, args.runs) else 1


def parse_args() -> argparse.Namespace:
    parser = conversation_parser(
        "Scripted voice conversations over the real /web-call, scored per turn by deterministic checks: "
        "every failed or incomplete run fails the local gate.",
        "team-collaboration",
    )
    parser.add_argument(
        "--set",
        choices=sorted((*SETS, "caller-holdout")),
        default="team",
        help="team, reception or cached caller journeys",
    )
    parser.add_argument("--caller-bank", type=Path)
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
