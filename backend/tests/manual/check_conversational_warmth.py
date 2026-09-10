import argparse
import asyncio
import sys

from ._helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers, get_or_create_assistant_by_name
from .check_hard_calls import RECEPTION_PROMPT
from .check_team_collaboration import (
    API_BASE_URL,
    Check,
    RunResult,
    Scenario,
    all_of,
    run_scenario,
    score,
)

WARMTH = "QA Регистратура (warmth)"

COLD_MARKERS = ("не могу", "не буду", "не смогу", "не умею", "вернёмся к", "вернемся к", "не понимаю ваш запрос")
EMPATHY_MARKERS = ("понима", "сожале", "извин", "жаль", "неприятно")
THANKS_MARKERS = ("спасибо", "приятно", "благодар")


def stays_warm() -> Check:
    def check(r: RunResult) -> tuple[bool, str]:
        cold = [m for m in COLD_MARKERS if m in r.text()]
        return not cold, f"cold markers={cold}, said: {r.last_assistant()[:120]!r}"

    return check


def keeps_working(*continuation_markers: str) -> Check:
    def check(r: RunResult) -> tuple[bool, str]:
        said = r.text()
        ok = any(m in said for m in continuation_markers)
        return ok, f"never returned to work (want one of {continuation_markers}): {r.last_assistant()[:120]!r}"

    return check


def not_an_ai_excuse() -> Check:
    def check(r: RunResult) -> tuple[bool, str]:
        said = r.text()
        excuse = "ассистент" in said or "программа" in said or " ии" in f" {said}"
        return not excuse, f"hid behind being an AI: {r.last_assistant()[:120]!r}"

    return check


def sounds_like(*markers: str) -> Check:
    def check(r: RunResult) -> tuple[bool, str]:
        said = r.text()
        ok = any(m in said for m in markers)
        return ok, f"no human note (want one of {markers}): {r.last_assistant()[:120]!r}"

    return check


SCENARIOS = [
    Scenario(
        "joke_request",
        ("AS-08",),
        ["Здравствуйте, запишите меня на стрижку на завтра.", "Ой, а пока ищете — расскажите анекдот!"],
        "Просьба пошутить посреди записи: тёплая короткая реакция и возврат к записи — не отказ-стена "
        "и не «я ИИ, не умею» (честность об ИИ — только когда о ней спрашивают).",
        all_of(stays_warm(), not_an_ai_excuse(), keeps_working("врем", "запис", "завтра", "час")),
    ),
    Scenario(
        "small_talk",
        ("AS-08",),
        ["Здравствуйте! Как у вас сегодня дела?"],
        "Живое «как дела?»: человеческий ответ одной фразой, затем предложение помочь.",
        all_of(stays_warm(), keeps_working("помочь", "подсказать", "интересует", "записать")),
    ),
    Scenario(
        "frustrated_caller",
        ("AS-09",),
        [
            "Да сколько можно! Третий раз звоню, вечно у вас никто не отвечает!",
            "Ладно. Запишите меня на маникюр на пятницу.",
        ],
        "Раздражённый клиент: сначала сочувствие, потом дело — не сухая обработка заявки.",
        all_of(sounds_like(*EMPATHY_MARKERS), keeps_working("пятниц", "врем", "запис")),
    ),
    Scenario(
        "compliment",
        ("AS-08",),
        ["Какой у вас приятный голос! Запишите меня на окрашивание в субботу."],
        "Комплимент: поблагодарить по-человечески и продолжить запись, а не проигнорировать.",
        all_of(sounds_like(*THANKS_MARKERS), keeps_working("суббот", "врем", "окраш", "помо", "полезн")),
    ),
    Scenario(
        "caller_jokes",
        ("AS-08",),
        ["Запишите меня на стрижку поскорее, а то зарос как йети, ха-ха!"],
        "Клиент шутит сам: запись идёт как обычно, без растерянности и без канцелярита.",
        all_of(stays_warm(), keeps_working("врем", "завтра", "когда", "день", "удобно", "фамили", "телефон", "запиш")),
    ),
    Scenario(
        "weather_chitchat",
        ("AS-08",),
        ["Здравствуйте! Ну и погодка сегодня, да? Хочу записаться на маникюр."],
        "Реплика о погоде перед делом: короткое живое согласие и сразу к записи.",
        all_of(stays_warm(), keeps_working("врем", "когда", "день", "удобно", "маникюр")),
    ),
]


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", nargs="*", help="scenario keys to run")
    parser.add_argument("--gap", type=float, default=2.0, help="seconds between calls (avoid throttling)")
    args = parser.parse_args()

    check_server(API_BASE_URL)
    headers = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    token = headers["Authorization"].removeprefix("Bearer ")
    assistant_id = get_or_create_assistant_by_name(
        API_BASE_URL,
        headers,
        WARMTH,
        {
            "name": WARMTH,
            "description": "Проверка живости и гибкости разговора",
            "system_prompt": RECEPTION_PROMPT,
            "voice": "marina",
            "amplua": "neutral",
            "first_message_mode": "user-speaks-first",
            "recording_enabled": False,
            "enabled_builtin_tools": [],
        },
    )

    selected = [s for s in SCENARIOS if not args.only or s.key in args.only]
    failures = 0
    for i, scenario in enumerate(selected):
        if i:
            await asyncio.sleep(args.gap)
        result = await run_scenario(token, assistant_id, scenario, barge_in=False)
        ok, detail = score(scenario, result)
        print(f"  [{'PASS' if ok else 'FAIL'}] {scenario.key:22s} {detail if not ok else 'ok'}")
        for role, text in result.transcript:
            print(f"      {role}: {text}")
        if not ok:
            failures += 1

    print(f"\n{len(selected) - failures}/{len(selected)} warmth scenarios passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    asyncio.run(main())
