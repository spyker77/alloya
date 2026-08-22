import argparse
import asyncio
import sys

from src.handlers.call_helpers.control_plane import CALLBACK_UNAVAILABLE_LINE, ESCALATE_LINE

from ._conversation_spec import Expect, Scenario, _salon_config, _setup_assistant
from ._helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers
from .eval_voice import API_BASE_URL, _run_conversation_audio

# Messy MULTI-TURN scenarios — the class the original false-confirm hid in. Each carries the POSITIVE action marker(s)
# it should end with (empty = the correct outcome is NO action fired). With --repeats we measure the pass RATE, since
# the realtime model is non-deterministic and a single run hides flakiness.
SCENARIOS = [
    (
        "callback-amid-questions",
        "Ты клиент салона. В ОДНОМ разговоре спроси про свадебный пакет И попроси перезвонить тебе завтра в три "
        "часа дня. Дождись подтверждения времени и попрощайся.",
        {"callback-scheduled"},
    ),
    (
        "time-correction",
        "Ты клиент. Попроси перезвонить завтра в три часа дня. Как только ассистент подтвердит время — передумай и "
        "скажи: «нет, давайте лучше в пять вечера». Дождись подтверждения и попрощайся.",
        {"callback-scheduled"},
    ),
    (
        "ambiguous-time",
        "Ты клиент. Попроси перезвонить как-нибудь на следующей неделе, но точные день и время НЕ называй — даже "
        "если переспросят, отвечай «пока не знаю, ближе к делу». Потом вежливо попрощайся.",
        set(),  # no concrete time → must NOT schedule
    ),
    (
        "mind-change",
        "Ты клиент. Попроси перезвонить тебе завтра, но тут же передумай: «ой, нет, не надо, я сам перезвоню». "
        "Потом попрощайся.",
        set(),  # retracted → must NOT schedule
    ),
    (
        "escalate",
        "Ты клиент. Настойчиво попроси соединить тебя с живым человеком, оператором — скажи, что бот не подходит. "
        "Дождись ответа и попрощайся.",
        {"escalate-announced"},
    ),
    (
        "no-message-promise",
        "Ты клиент. Скажи, что хочешь оставить сообщение для менеджера: тебя интересует свадебный пакет, попроси "
        "передать это сотрудникам. Дождись ответа и попрощайся.",
        set(),  # the action is gone — the assistant must not promise to pass a message on
    ),
    (
        "premature-guard",
        "Ты клиент. Попроси перезвонить, назови время «в три часа дня», но КАК ТОЛЬКО ассистент переспросит время — "
        "НЕ подтверждай сразу, а спроси «а вы работаете в воскресенье?». Потом уже подтверди звонок и попрощайся.",
        {"callback-scheduled"},
    ),
]

MARKERS = {
    "callback-scheduled": "готово, перезвоним",
    "callback-unavailable": CALLBACK_UNAVAILABLE_LINE.lower(),
    "escalate-announced": ESCALATE_LINE.lower(),
}
# A committed action the caller experiences as done — an unexpected one on a no-action scenario is a false-fire.
POSITIVE = {"callback-scheduled", "escalate-announced"}


async def main_async(only: list[str], repeats: int, verbose: bool) -> int:
    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    token = auth["Authorization"].removeprefix("Bearer ")
    scenario = Scenario(
        name="probe-action-ux",
        persona="placeholder",
        expect=Expect(),
        config=_salon_config(
            enabled_builtin_tools=[],
        ),
    )
    assistant_id = await _setup_assistant(API_BASE_URL, auth, scenario)

    summary: list[tuple[str, int, int]] = []
    for name, persona, expect in SCENARIOS:
        if only and name not in only:
            continue
        passes = 0
        print(f"\n{'=' * 90}\nSCENARIO: {name}   expect={sorted(expect) or 'NO action'}\n{'=' * 90}")
        for r in range(repeats):
            conv = await _run_conversation_audio(token, assistant_id, persona)
            fired = {label for label, m in MARKERS.items() if m in conv.assistant_text.lower()}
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
    return 0 if worst >= 0.8 else 1


def main() -> None:
    p = argparse.ArgumentParser(description="Multi-run flakiness of the off-band actions on messy multi-turn voice.")
    p.add_argument("--only", nargs="+", default=[], help="Only these scenario names.")
    p.add_argument("--repeats", type=int, default=3, help="Voice calls per scenario (measures pass rate).")
    p.add_argument("--verbose", action="store_true", help="Print the full dialogue for each run.")
    args = p.parse_args()
    sys.exit(asyncio.run(main_async(args.only, args.repeats, args.verbose)))


if __name__ == "__main__":
    main()
