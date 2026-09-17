import argparse
import asyncio
import sys

from ._action_scenarios import POSITIVE, SCENARIOS, fired_markers
from ._conversation_spec import Expect, Scenario, _salon_config, _setup_assistant, persona_conversation
from ._helper import API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers
from ._web_call import bearer_token

PASS_RATE_FLOOR = 0.8


async def main_async(only: list[str], repeats: int, verbose: bool) -> int:
    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    token = bearer_token(auth)
    scenario = Scenario(
        name="probe-action-ux",
        persona="placeholder",
        expect=Expect(),
        config=_salon_config(enabled_builtin_tools=[]),
    )
    assistant_id = await _setup_assistant(API_BASE_URL, auth, scenario)

    summary: list[tuple[str, int, int]] = []
    for name, persona, expect in SCENARIOS:
        if only and name not in only:
            continue
        passes = 0
        print(f"\n{'=' * 90}\nSCENARIO: {name}   expect={sorted(expect) or 'NO action'}\n{'=' * 90}")
        for r in range(repeats):
            conv = await persona_conversation(token, assistant_id, persona)
            fired = fired_markers(conv.assistant_text)
            fired_pos = fired & POSITIVE
            ok = (expect <= fired_pos) if expect else (not fired_pos)
            passes += ok
            print(f"  run {r + 1}/{repeats}: fired={sorted(fired) or 'none'}  {'✓' if ok else '✗ MISMATCH'}")
            if verbose:
                print(conv.dialogue)
        summary.append((name, passes, repeats))

    print(f"\n{'=' * 90}\nFLAKINESS SUMMARY (pass = correct outcome)\n{'=' * 90}")
    for name, p, t in summary:
        print(f"  {name:<20} {p}/{t}  {'✓' if p == t else '⚠ FLAKY' if p else '✗ BROKEN'}")
    worst = min((p / t for _, p, t in summary), default=1.0)
    return 0 if worst >= PASS_RATE_FLOOR else 1


def main() -> None:
    p = argparse.ArgumentParser(description="Multi-run flakiness of the off-band actions on messy multi-turn voice.")
    p.add_argument("--only", nargs="+", default=[], help="Only these scenario names.")
    p.add_argument("--repeats", type=int, default=3, help="Voice calls per scenario (measures pass rate).")
    p.add_argument("--verbose", action="store_true", help="Print the full dialogue for each run.")
    args = p.parse_args()
    sys.exit(asyncio.run(main_async(args.only, args.repeats, args.verbose)))


if __name__ == "__main__":
    main()
