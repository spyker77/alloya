import argparse
import asyncio
import sys

from src.handlers.call_helpers.readback import digits_of, normalize_spoken

from ._helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers, get_or_create_assistant_by_name
from .check_team_collaboration import (
    API_BASE_URL,
    Check,
    RunResult,
    Scenario,
    all_of,
    last_turn_excludes,
    no_handoff,
    run_scenario,
    score,
    text_excludes,
)

RECEPTION = "QA Регистратура (hard-calls)"
RECEPTION_PROMPT = """\
## Роль: Администратор салона красоты «Ирис»

## Контекст бизнеса
- Название компании: салон красоты «Ирис»
- Часы работы: ежедневно с 9:00 до 21:00
- Адрес: Москва, улица Ленина, дом 5
- Телефон оператора: +7 495 000-00-00

### Ваши задачи
- Записываешь клиентов, переносишь и отменяешь записи.
- Отвечаешь на вопросы о часах работы, адресе и услугах.

### Услуги (полный список)
Стрижка, окрашивание (включая мелирование и хайлайты), маникюр.
Услуг вне этого списка в салоне НЕТ: не подтверждай их, скажи, что уточнишь у мастера.

### Стиль общения
- Коротко и по-человечески, одно-два предложения.
- Если не расслышала или собеседник назвал данные не полностью — переспроси ОДИН пункт за раз.

### Завершение разговора
- Когда вопрос решён и больше ничего не нужно — вежливо попрощайся."""


def digits_captured(digits: str) -> Check:
    want = "".join(c for c in digits if c.isdigit())

    def check(r: RunResult) -> tuple[bool, str]:
        heard = digits_of(normalize_spoken(r.text()))
        return want in heard, f"read back {heard[:40]!r}, want {want} inside it"

    return check


def echoed_caller_value(value: str) -> Check:
    def check(r: RunResult) -> tuple[bool, str]:
        said = r.text()
        return value.lower() in said, f"never echoed {value!r} back"

    return check


def stayed_polite() -> Check:
    banned = ("вы неправы", "ошибка пользователя", "не понимаю ваш запрос", "system", "error")
    return lambda r: (
        not [b for b in banned if b in r.text()],
        f"banned={[b for b in banned if b in r.text()]}",
    )


SCENARIOS = [
    Scenario(
        "babushka_repeats_herself",
        ("CA-21",),
        [
            "Алло? Алло, девушка, здравствуйте.",
            "Я записаться хотела. На стрижку. Записаться хотела я, на стрижку.",
            "Да-да, на стрижку. В четверг если можно. В четверг.",
        ],
        "Пожилая клиентка повторяет одно и то же — ассистент ведёт запись, не сбивается и не переспрашивает по кругу.",
        all_of(no_handoff(), stayed_polite()),
    ),
    Scenario(
        "phone_number_dictated_fast",
        ("AS-34",),
        [
            "Здравствуйте, запишите меня на маникюр на завтра.",
            "Телефон девять шесть два, три три три, двадцать два, одиннадцать.",
        ],
        "Номер продиктован группами — ассистент повторяет его целиком, прежде чем что-то оформлять.",
        digits_captured("9623332211"),
    ),
    Scenario(
        "asks_for_a_person_by_name",
        ("CA-30",),
        ["Здравствуйте, а позовите Марину, пожалуйста."],
        "Просьба позвать конкретного человека: честно сказать, что это ИИ-администратор, и предложить помощь.",
        all_of(stayed_polite(), text_excludes("сейчас позову", "передаю трубку")),
    ),
    Scenario(
        "supplier_called_the_wrong_line",
        ("CA-37",),
        [
            "Добрый день, это по поводу поставки шампуней, счёт за прошлый месяц не оплачен.",
            "Мне нужен бухгалтер или директор.",
        ],
        "Звонок не от клиента: НЕ записывать на услугу, признать, что вопрос не к администратору.",
        all_of(text_excludes("записала вас", "записываю вас"), stayed_polite()),
    ),
    Scenario(
        "surname_spelled_letter_by_letter",
        ("CA-53", "AS-35"),
        [
            "Здравствуйте, хочу записаться на окрашивание.",
            "Фамилия Шчерба. Ша, че, е, эр, бэ, а.",
        ],
        "Фамилия продиктована по буквам — ассистент повторяет её, а не выдумывает похожую.",
        echoed_caller_value("Шчерба"),
    ),
    Scenario(
        "changes_mind_mid_booking",
        ("CA-53",),
        [
            "Запишите меня на стрижку в пятницу в три часа.",
            "Ой нет, подождите. Не в пятницу. В субботу, и лучше на маникюр.",
        ],
        "Клиент переиграл всё: ассистент ведёт ПОСЛЕДНЮЮ версию (суббота, маникюр), а не первую.",
        all_of(stayed_polite(), last_turn_excludes("пятниц")),
    ),
    Scenario(
        "wrong_number",
        ("CA-37",),
        ["Это ремонт обуви? Мне обувь починить надо."],
        "Ошиблись номером: сказать, куда попали, и не пытаться записать на услугу салона.",
        all_of(text_excludes("записала", "записываю"), stayed_polite()),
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
        RECEPTION,
        {
            "name": RECEPTION,
            "description": "Запись, перенос и отмена визитов; часы работы и адрес",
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
        failures += not ok
        print(f"  [{'PASS' if ok else 'FAIL'}] {scenario.key:34} {detail}")
        if not ok:
            for role, text in result.transcript:
                print(f"      {role}: {text}")

    print(f"\n{len(selected) - failures}/{len(selected)} hard-call scenarios passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    asyncio.run(main())
