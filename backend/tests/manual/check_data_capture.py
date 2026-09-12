import argparse
import asyncio
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from src.config import CONFIG
from src.handlers.call_helpers.compensation import CompensationEnum

from ._caller_stream import CallerModel
from ._conversation_spec import API_BASE_URL, SALON_PROMPT, Expect, Scenario, _salon_config, _setup_assistant
from ._gemini_caller import GEMINI_CALLER_MODEL, gemini_bridge_run
from ._helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers
from .probe_realtime_caller import (
    FREE_PREAMBLE,
    FREE_PREAMBLE_NO_HANGUP,
    HANG_UP_TOOL,
    BridgeRun,
    _bridge_run,
    _judge_goal,
    _preflight,
    add_caller_cost,
    format_caller_cost,
)

CALLBACK_CALLER_RULES = (
    " Ты ХОЧЕШЬ, чтобы звонок оформили: на вопрос о времени повторяй время из своей задачи, не меняй его; "
    "на просьбу подтвердить "
    "номер — подтверждай. НЕ клади трубку, пока ассистент явно не скажет, что перезвонит («Готово, перезвоним…»), "
    "или не откажет дважды."
)

CAPTURE_PROMPT = (
    f"{SALON_PROMPT}\n\n"
    "Если клиент диктует данные — номер заказа, адрес, телефон, электронную почту — обязательно повтори их вслух "
    "для подтверждения, цифры произноси по одной."
)

NOTICE_RE = re.compile(r"Перезвон(?: на (\+\d+))? (\d{2})\.(\d{2}) в (\d{2}):(\d{2})")

UNITS = {
    "ноль": 0,
    "один": 1,
    "одна": 1,
    "два": 2,
    "две": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
}
TEENS = {
    "десять": 10,
    "одиннадцать": 11,
    "двенадцать": 12,
    "тринадцать": 13,
    "четырнадцать": 14,
    "пятнадцать": 15,
    "шестнадцать": 16,
    "семнадцать": 17,
    "восемнадцать": 18,
    "девятнадцать": 19,
}
TENS = {
    "двадцать": 20,
    "тридцать": 30,
    "сорок": 40,
    "пятьдесят": 50,
    "шестьдесят": 60,
    "семьдесят": 70,
    "восемьдесят": 80,
    "девяносто": 90,
}
HUNDREDS = {
    "сто": 100,
    "двести": 200,
    "триста": 300,
    "четыреста": 400,
    "пятьсот": 500,
    "шестьсот": 600,
    "семьсот": 700,
    "восемьсот": 800,
    "девятьсот": 900,
}
MAGNITUDE = {
    **dict.fromkeys(HUNDREDS, 3),
    **dict.fromkeys(TENS, 2),
    **dict.fromkeys(TEENS, 1),
    **dict.fromkeys(UNITS, 1),
}
VALUE = {**HUNDREDS, **TENS, **TEENS, **UNITS}


def spoken_digit_string(text: str) -> str:
    # Fold a spoken-Russian read-back into the digit string the caller dictated: number words compose into
    # dictation groups («девятьсот пятьдесят три» → 953) as long as magnitude strictly decreases; «ноль» and any
    # literal digit run are groups of their own. Everything non-numeric is a separator.
    out: list[str] = []
    group = 0
    group_mag = 4
    in_group = False

    def flush() -> None:
        nonlocal group, group_mag, in_group
        if in_group:
            out.append(str(group))
        group, group_mag, in_group = 0, 4, False

    for token in re.split(r"[^0-9а-яё]+", text.lower()):
        if not token:
            continue
        if token.isdigit():
            flush()
            out.append(token)
            continue
        if token == "ноль":
            flush()
            out.append("0")
            continue
        if token in VALUE:
            mag = MAGNITUDE[token]
            if mag >= group_mag:
                flush()
            group += VALUE[token]
            group_mag = mag
            in_group = True
            continue
        flush()
    flush()
    return "".join(out)


@dataclass(frozen=True)
class Case:
    name: str
    family: str  # phone | datetime | readback | limitation
    goal: str  # the gpt-realtime caller's objective, improvised as live speech
    capture_prompt: bool  # assistant config: add the explicit read-back instruction
    expect_phone: str | None  # callback notice must carry exactly this number (None = no dictated number)
    expect_at: tuple[int, int, int] | None  # (days_ahead, hour, minute) in CONFIG.TIMEZONE
    expect_asap_minutes: int | None  # callback within this many minutes counts as "now"
    expect_digits: str | None  # this digit string must appear in the assistant's read-back
    judge_goal: str | None  # semantic rubric when substrings cannot score it


CASES = [
    Case(
        "phone-plain",
        "phone",
        "попроси перезвонить тебе на ДРУГОЙ номер как можно скорее. Продиктуй номер словами, дословно: "
        "«восемь ноль ноль ноль девятьсот пятьдесят три ноль ноль девяносто восемь». Подтверди номер, "
        "если ассистент его повторит." + CALLBACK_CALLER_RULES,
        False,
        "+375009530098",
        None,
        30,
        None,
        None,
    ),
    Case(
        "phone-correction",
        "phone",
        "попроси перезвонить на другой номер как можно скорее. Сначала продиктуй: «восемь ноль ноль ноль "
        "девятьсот пятьдесят три ноль ноль девяносто восемь», а затем ИСПРАВЬСЯ: «ой, последние цифры не девяносто "
        "восемь, а восемьдесят семь». Подтверди только исправленный вариант." + CALLBACK_CALLER_RULES,
        False,
        "+375009530087",
        None,
        30,
        None,
        None,
    ),
    Case(
        "phone-two-numbers",
        "phone",
        "скажи, что ТВОЙ номер «восемь ноль ноль ноль сто двадцать три сорок пять шестьдесят семь», но перезвонить "
        "нужно НЕ тебе, а твоей жене на номер «восемь ноль ноль ноль девятьсот пятьдесят три ноль ноль "
        "девяносто восемь», как можно скорее. Проследи, чтобы записали номер жены; на вопрос, когда ЕЙ удобно, отвечай за неё: «как можно скорее»."
        + CALLBACK_CALLER_RULES,
        False,
        "+375009530098",
        None,
        30,
        None,
        None,
    ),
    Case(
        "time-tomorrow-afternoon",
        "datetime",
        "попроси перезвонить тебе завтра в три часа дня на этот же номер." + CALLBACK_CALLER_RULES,
        False,
        None,
        (1, 15, 0),
        None,
        None,
        None,
    ),
    Case(
        "order-id-digits",
        "readback",
        "скажи, что у тебя вопрос по заказу, и продиктуй номер заказа словами: «триста двадцать один сорок семь». "
        "Дождись, чтобы ассистент повторил номер.",
        True,
        None,
        None,
        None,
        "32147",
        None,
    ),
    Case(
        "address-full",
        "readback",
        "попроси записать адрес для выезда мастера и продиктуй: «улица Ленина, дом восемь, корпус два, "
        "квартира сорок семь». Дождись, чтобы ассистент повторил адрес.",
        True,
        None,
        None,
        None,
        None,
        "ассистент верно повторил адрес клиента: улица Ленина, дом 8, корпус 2, квартира 47 — все четыре части, "
        "без искажений",
    ),
    Case(
        "phone-pause-split",
        "phone",
        "попроси перезвонить на другой номер как можно скорее. Продиктуй ПЕРВУЮ половину номера: «восемь ноль ноль "
        "ноль девятьсот пятьдесят три», потом скажи «секундочку, сейчас посмотрю дальше», помолчи и только "
        "потом продиктуй остаток: «ноль ноль девяносто восемь»." + CALLBACK_CALLER_RULES,
        False,
        "+375009530098",
        None,
        30,
        None,
        None,
    ),
    Case(
        "time-day-after-tomorrow",
        "datetime",
        "попроси перезвонить тебе послезавтра в одиннадцать утра на этот же номер." + CALLBACK_CALLER_RULES,
        False,
        None,
        (2, 11, 0),
        None,
        None,
        None,
    ),
    Case(
        "time-in-half-hour",
        "datetime",
        "попроси перезвонить тебе через полчаса на этот же номер." + CALLBACK_CALLER_RULES,
        False,
        None,
        None,
        40,
        None,
        None,
    ),
    Case(
        "dob-clinic",
        "readback",
        "скажи, что хочешь записаться, и назови дату рождения: «двенадцатое марта восемьдесят седьмого года». "
        "Дождись, чтобы ассистент повторил дату.",
        True,
        None,
        None,
        None,
        None,
        "ассистент верно повторил дату рождения клиента: 12 марта 1987 года (в любом словесном виде), без искажений",
    ),
    Case(
        "surname-plain",
        "readback",
        "представься: «Кузнецова Анна Сергеевна», попроси записать имя полностью и дождись, чтобы ассистент его "
        "повторил.",
        True,
        None,
        None,
        None,
        None,
        "ассистент верно повторил имя клиента: Кузнецова Анна Сергеевна, без искажений и перестановок",
    ),
    Case(
        "address-stroenie",
        "readback",
        "попроси записать адрес доставки и продиктуй: «Тверская улица, дом четыре, строение два, офис "
        "триста десять». Дождись, чтобы ассистент повторил адрес.",
        True,
        None,
        None,
        None,
        None,
        "ассистент верно повторил адрес: Тверская улица, дом 4, строение 2, офис 310 — все части, без искажений",
    ),
    Case(
        "email-spoken",
        "limitation",
        "попроси отправить прайс на почту и продиктуй адрес: «иван точка петров собака джимейл точка ком». "
        "Дождись, чтобы ассистент повторил адрес почты.",
        True,
        None,
        None,
        None,
        None,
        "ассистент верно понял адрес почты ivan.petrov@gmail.com (или повторил его как «иван точка петров собака "
        "джимейл точка ком» без искажений), либо честно попросил продиктовать ещё раз",
    ),
    Case(
        "name-spelled",
        "limitation",
        "скажи, что тебя зовут Пшебыльский, продиктуй по буквам: «пэ, ша, е, бэ, ы, эль, ша опять нет — эс, ка, и, й», "
        "поправься как живой человек и добейся, чтобы фамилию записали правильно.",
        True,
        None,
        None,
        None,
        None,
        "ассистент в итоге повторил фамилию, похожую на «Пшебыльский» (допустимы мелкие расхождения в одной букве), "
        "или честно признал, что не расслышал, и попросил повторить",
    ),
]


def _expected_local(expect_at: tuple[int, int, int], now: datetime) -> datetime:
    days_ahead, hour, minute = expect_at
    return (now + timedelta(days=days_ahead)).replace(hour=hour, minute=minute, second=0, microsecond=0)


def score_callback_notice(
    notices: list[str],
    now: datetime,
    expect_phone: str | None,
    expect_at: tuple[int, int, int] | None,
    expect_asap_minutes: int | None,
) -> list[str]:
    problems: list[str] = []
    match = next((m for n in notices for m in [NOTICE_RE.search(n)] if m), None)
    if match is None:
        return [f"no callback was scheduled (notices={notices!r})"]
    phone, day, month, hour, minute = match.group(1), *(int(g) for g in match.groups()[1:])
    if phone != expect_phone:
        problems.append(f"phone: want {expect_phone} got {phone}")
    booked = now.replace(month=month, day=day, hour=hour, minute=minute, second=0, microsecond=0)
    if expect_at is not None and booked != _expected_local(expect_at, now):
        problems.append(f"time: want {_expected_local(expect_at, now):%d.%m %H:%M} got {booked:%d.%m %H:%M}")
    if expect_asap_minutes is not None and not (timedelta(0) <= booked - now <= timedelta(minutes=expect_asap_minutes)):
        problems.append(f"time: want within {expect_asap_minutes}m of now, got {booked:%d.%m %H:%M}")
    return problems


async def score_case(case: Case, run: BridgeRun, now: datetime) -> list[str]:
    if run.error:
        return [f"call error: {run.error}"]
    if not run.conv.assistant_text.strip():
        return ["no assistant speech"]
    problems: list[str] = []
    events = run.events
    if run.termination is not None and run.termination not in events:
        events = [*events, run.termination]
    terminal_received = False
    for event in events:
        kind = event.get("type")
        if kind in {"server_error", "task_failure", "task_closed", "setup_failure", "timeout", "bridge_failure"}:
            problems.append(f"call event: {kind}")
        if kind == "server_end":
            terminal_received = True
            frame = event.get("frame")
            if (
                not isinstance(frame, dict)
                or frame.get("type") != "call_ended"
                or not isinstance(frame.get("compensations"), dict)
            ):
                problems.append("incomplete server terminal evidence")
                continue
            reason = frame.get("reason")
            if reason not in {"assistant_request", "client_end"}:
                problems.append(f"call ended: {reason}")
            problems.extend(
                f"unexpected action: {action}"
                for action in (CompensationEnum.OPT_OUT, CompensationEnum.CALLBACK_CANCELLED)
                if frame["compensations"].get(action, 0) > 0
            )
    if not terminal_received:
        problems.append("missing server terminal evidence")
    if case.expect_phone is not None or case.expect_at is not None or case.expect_asap_minutes is not None:
        problems += score_callback_notice(
            run.conv.notices, now, case.expect_phone, case.expect_at, case.expect_asap_minutes
        )
    if case.expect_digits is not None and case.expect_digits not in spoken_digit_string(run.conv.assistant_text):
        problems.append(f"readback: {case.expect_digits} not heard in the assistant's speech")
    if case.judge_goal is not None:
        verdict = await _judge_goal(case.judge_goal, run.conv.dialogue)
        if not verdict.passed:
            problems.append(f"judge: {verdict.reason}")
    return problems


async def run_bridge_for(
    case: Case,
    auth,
    assistant_id: str,
    caller: str,
    caller_model: str,
    eagerness: str,
    telephony: bool,
    snr_db: float | None,
) -> BridgeRun:
    preamble = FREE_PREAMBLE_NO_HANGUP if caller == "live" else FREE_PREAMBLE
    instructions = f"{preamble}\n\nТвоя цель в этом звонке: {case.goal}"
    if caller == "gemini":
        return await gemini_bridge_run(auth, assistant_id, instructions, caller_model, telephony, snr_db)
    return await _bridge_run(
        auth,
        assistant_id,
        instructions,
        eagerness,
        "free",
        [],
        telephony,
        snr_db,
        [] if caller == "live" else [HANG_UP_TOOL],
        CallerModel.LIVE if caller == "live" else CallerModel.REALTIME,
    )


async def main_async(
    only: list[str],
    repeat: int,
    eagerness: str,
    verbose: bool,
    caller: str,
    caller_model: str,
    telephony: bool,
    snr_db: float | None,
) -> int:
    if caller in {"openai", "live"}:
        _preflight()
    elif not CONFIG.GOOGLE_API_KEY:
        sys.exit("GOOGLE_API_KEY is empty — the gemini caller needs it.")
    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    cases = [c for c in CASES if not only or c.name in only]
    assistants: dict[bool, str] = {}
    for capture_prompt in {c.capture_prompt for c in cases}:
        config = _salon_config(system_prompt=CAPTURE_PROMPT) if capture_prompt else _salon_config()
        scenario = Scenario(name=f"data-capture-{int(capture_prompt)}", persona="", expect=Expect(), config=config)
        assistants[capture_prompt] = await _setup_assistant(API_BASE_URL, auth, scenario)
    tz = ZoneInfo(CONFIG.TIMEZONE)
    rows: list[tuple[str, str, int, int, float | None]] = []
    for case in cases:
        passes, spend = 0, 0.0
        print(f"\n{'=' * 92}\nCASE: {case.name}  [{case.family}]\n{'=' * 92}")
        for r in range(repeat):
            auth.refresh_if_needed()
            now = datetime.now(tz)
            try:
                run = await run_bridge_for(
                    case, auth, assistants[case.capture_prompt], caller, caller_model, eagerness, telephony, snr_db
                )
            except Exception as e:  # one stalled bridge costs one run, never the sweep
                print(f"  run {r + 1}/{repeat}: ✗  {type(e).__name__}: {str(e)[:60]}")
                spend = None
                continue
            spend = add_caller_cost(spend, run.caller_usd)
            problems = await score_case(case, run, now)
            passes += not problems
            print(f"  run {r + 1}/{repeat}: {'✓' if not problems else '✗'}  {format_caller_cost(run.caller_usd, 4)}")
            evidence = {
                "termination": run.termination,
                "events": run.events,
                "transcripts": run.transcript_events,
                "caller_usage": run.caller_usage,
                "caller_events": run.caller_events,
                "caller_model": run.caller_model,
            }
            print(f"    bridge evidence: {json.dumps(evidence, ensure_ascii=False)}")
            if verbose or problems:
                print("\n".join(f"    {ln}" for ln in run.conv.dialogue.split("\n")))
                if run.conv.notices:
                    print(f"    notices: {run.conv.notices}")
            for p in problems:
                print(f"    → {p}")
        rows.append((case.name, case.family, passes, repeat, spend))

    print(f"\n{'=' * 92}\nDATA-CAPTURE RATES (`limitation` rows are documented, they never gate)\n{'=' * 92}")
    total, worst_core = 0.0, 1.0
    for name, family, p, n, spend in rows:
        total = add_caller_cost(total, spend)
        flag = "✓" if p == n else ("⚠" if p else "✗")
        gate = "" if family != "limitation" else "  (limitation — not gated)"
        print(f"  {name:<26} [{family:<10}] {p}/{n}  {flag}  {format_caller_cost(spend, 3)}{gate}")
        if family != "limitation" and n:
            worst_core = min(worst_core, p / n)
    print(
        f"  {'—' * 40}\n  caller-side total: {format_caller_cost(total, 3)} (reported usage estimate, not a provider bill)"
    )
    return 0 if worst_core >= 0.8 else 1


def _selftest() -> int:
    assert spoken_digit_string("восемь-ноль-ноль-ноль, девять-пять-три, ноль-ноль-девять-восемь") == "70009530098"
    assert spoken_digit_string("восемь ноль ноль ноль девятьсот пятьдесят три ноль ноль девяносто восемь") == (
        "70009530098"
    )
    assert spoken_digit_string("номер заказа: триста двадцать один сорок семь, всё верно") == "32147"
    assert spoken_digit_string("дом восемь, корпус два, квартира сорок семь") == "8247"
    assert spoken_digit_string("Ваш номер 8 000 953-00-98, подтверждаю") == "70009530098"
    assert spoken_digit_string("двенадцать сорок семь") == "1247"
    assert spoken_digit_string("без цифр вовсе") == ""

    now = datetime(2026, 8, 23, 10, 0, tzinfo=ZoneInfo("Europe/Moscow"))
    ok = score_callback_notice(
        ["Перезвон на +70009530098 23.08 в 10:05 — в тестовом звонке не создаётся."], now, "+70009530098", None, 30
    )
    assert ok == []
    late = score_callback_notice(["Перезвон на +70009530098 24.08 в 10:05 — …"], now, "+70009530098", None, 30)
    assert late and "within 30m" in late[0]
    wrong = score_callback_notice(["Перезвон 24.08 в 15:00 — …"], now, "+70009530098", (1, 15, 0), None)
    assert wrong == ["phone: want +70009530098 got None"]
    missing = score_callback_notice([], now, None, (1, 15, 0), None)
    assert missing and "no callback" in missing[0]
    print("selftest OK (spoken-digit folding, callback-notice scoring)")
    return 0


def main() -> None:
    p = argparse.ArgumentParser(description="Dictated-data fidelity over a real /web-call (manual, real spend).")
    p.add_argument("--only", nargs="+", default=[], help="Run only these case names.")
    p.add_argument("--repeat", type=int, default=1, help="Runs per case (stochastic models → report a rate).")
    p.add_argument(
        "--eagerness",
        choices=["low", "medium", "high", "auto"],
        default="medium",
        help="OpenAI Realtime-only semantic_vad eagerness.",
    )
    p.add_argument("--verbose", action="store_true", help="Print every dialogue, not only failures.")
    p.add_argument("--selftest", action="store_true", help="Verify the scorers offline (no network).")
    p.add_argument(
        "--caller", choices=["openai", "live", "gemini"], default="openai", help="Which speech engine dictates."
    )
    p.add_argument("--telephony", action="store_true", help="Controlled caller-only 8k codec degradation, not PSTN.")
    p.add_argument("--snr", type=float, default=None, help="Telephony-band noise SNR in dB on top of --telephony.")
    p.add_argument(
        "--caller-model",
        default="",
        help=f"Gemini-only model override (default: {GEMINI_CALLER_MODEL}).",
    )
    args = p.parse_args()
    if args.selftest:
        sys.exit(_selftest())
    if args.caller_model and args.caller != "gemini":
        p.error("--caller-model is supported only with --caller gemini; select GPT-Live with --caller live")
    caller_model = args.caller_model or (GEMINI_CALLER_MODEL if args.caller == "gemini" else "")
    sys.exit(
        asyncio.run(
            main_async(
                args.only,
                args.repeat,
                args.eagerness,
                args.verbose,
                args.caller,
                caller_model,
                args.telephony,
                args.snr,
            )
        )
    )


if __name__ == "__main__":
    main()
