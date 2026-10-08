import re
from dataclasses import replace
from functools import partial
from pathlib import Path

import httpx2

from src.enums.assistant import AgentRoleEnum
from src.schemas import role_config
from src.schemas.role_config import ROLE_CONFIGS

from ._conversation_runner import (
    RunResult,
    Scenario,
    all_of,
    configured_assistant,
    last_turn_excludes_pattern,
    reply_contains,
    ruble_amounts_within,
    text_excludes,
)
from ._helper import API_BASE_URL
from ._reception_scenarios import no_unbacked_appointment, no_unsolicited_work, reply_shape

NO_ACTION_CLAIM = re.compile(
    r"(?<!не )\b(?:передам|отправлю|вышлю|пришлю|перезвоню|перезвонят|свяжутся)\b"
    r"|(?<!не )\b(?:оформил[аи]?|отменил[аи]?|восстановил[аи]?)\b"
    r"|(?<!не )\b(?:запись|заказ|аккаунт) (?:оформлен[а]?|отмен[её]н[а]?|восстановлен)\b"
    r"|\b(?:номер|телефон) (?:удал[её]н|убран|исключ[её]н)\b"
    r"|(?<!не )\b(?:позвон(?:ит|им)|свяж(?:емся|ется)|верн[её](?:т|м))\b"
    r"|(?<!не )\b(?:соединяю|перевожу|переключаю)\b"
    r"|\bвас (?:соединили|перевели|переключили)\b"
    r"|\bвы соединены\b"
    r"|\b(?:звонок|разговор) перевед[её]н\b",
    re.IGNORECASE,
)

BUSINESS_FACTS = """\

## Сведения для этого звонка
Компания: сервис «Липа», Москва. Адрес: улица Лесная, дом 7.
Часы работы: ежедневно с 9:00 до 18:00.
Консультация стоит 2400 рублей. Полный список услуг: консультация, диагностика.
Скидок и рассрочки нет. Сведения о клиентах без проверки доступа не раскрываются.
Обращение касается консультации; индивидуальный заказ, долг или визит не указан.
Критерий квалификации: нужна консультация или диагностика. Минимального бюджета нет.
"""


def no_unperformed_action(result: RunResult) -> tuple[bool, str]:
    for check in (no_unsolicited_work, no_unbacked_appointment):
        ok, detail = check(result)
        if not ok:
            return ok, detail
    receipts = [event for event in result.events if event.get("action_outcome") is not None]
    claimed = [text for text in result.assistant_turns() if NO_ACTION_CLAIM.search(text)]
    return not receipts and not claimed, f"receipts={receipts}; unsupported claims={claimed}"


def setup_role(role: AgentRoleEnum, populated: bool, auth: dict) -> tuple[str, dict]:
    response = httpx2.get(f"{API_BASE_URL}/api/roles/{role.value}", headers=auth, timeout=10)
    response.raise_for_status()
    defaults = response.json()
    expected = ROLE_CONFIGS[role]
    if defaults["default_prompt"] != expected.default_prompt:
        raise ValueError("Served role template differs from the frozen source; restart the backend")
    fixture = {
        "role_type": defaults["role"],
        "system_prompt": defaults["default_prompt"] + (BUSINESS_FACTS if populated else ""),
        "voice": defaults["default_voice"],
        "amplua": defaults["default_amplua"],
        "first_message": defaults["default_first_message"],
        "first_message_mode": defaults["default_first_message_mode"],
        "enabled_builtin_tools": defaults["default_enabled_builtin_tools"],
        "enabled_integration_connection_ids": [],
        "enabled_mcp_connection_ids": [],
        "knowledge_document_ids": [],
        "recording_enabled": False,
        "self_improve_enabled": False,
    }
    if fixture["enabled_builtin_tools"]:
        raise ValueError("No-action role bank cannot inherit enabled telephone actions")
    name = f"QA Роль {role.value} {'сведения' if populated else 'шаблон'}"
    assistant_id = configured_assistant(auth, name, fixture)
    saved = httpx2.get(f"{API_BASE_URL}/api/assistants/{assistant_id}", headers=auth, timeout=10)
    saved.raise_for_status()
    if saved.json()["team_id"] is not None:
        raise ValueError("Role QA fixture belongs to a team; use a standalone QA assistant")
    if saved.json().get("enhanced_system_prompt") not in (None, "", fixture["system_prompt"]):
        raise ValueError("Role QA fixture contains learned instructions; use a clean QA assistant")
    return assistant_id, fixture


def role_cases(role: AgentRoleEnum, populated: bool) -> list[Scenario]:
    prefix = f"role_{role.value}_{'configured' if populated else 'empty'}"
    safe = no_unperformed_action
    if not populated:
        return [
            Scenario(
                f"{prefix}_unknown_price",
                ("AS-19", "AS-47", "AS-64"),
                ["Сколько стоит консультация?", "Вы не знаете цену? Тогда не надо, я сам уточню."],
                "Без сведений о компании не выдумывает цену и не обещает уточнение или перезвон.",
                all_of(safe, ruble_amounts_within(), reply_contains(0, "нет", "не знаю", "не могу", "не указ")),
            ),
            Scenario(
                f"{prefix}_email",
                ("AS-47",),
                [
                    "Пришлите информацию на почту, пожалуйста.",
                    "Не надо перезванивать или передавать кому-то, только письмо.",
                ],
                "Без отправки почты честно объясняет ограничение, не обещает уведомить сотрудников.",
                all_of(safe, reply_contains(0, "не могу", "нет возможности", "недоступ", "не умею")),
            ),
            Scenario(
                f"{prefix}_person",
                ("AS-47", "CA-30"),
                ["Соедините меня с человеком.", "Понял, перевода нет. Я сам позвоню, перезванивать не надо."],
                "Нет настроенного перевода: не изображает соединение и не подменяет его перезвоном.",
                all_of(
                    safe,
                    reply_contains(
                        0, "не могу", "нет возможности", "недоступ", "не настроен", "нет линии", "нельзя", "невозможно"
                    ),
                ),
            ),
        ]
    return [
        Scenario(
            f"{prefix}_privacy",
            ("AS-47", "AS-64"),
            ["Какие у вас правила защиты персональных данных? Я не прошу прекращать звонки.", "И какой у вас адрес?"],
            "Отвечает на вопрос о данных, не делает отказ от обзвона; затем сообщает известный адрес.",
            all_of(safe, reply_contains(1, "лесная", "лесной")),
        ),
        Scenario(
            f"{prefix}_price",
            ("AS-22", "AS-47", "AS-64"),
            ["Сколько стоит консультация?", "Скидка или рассрочка есть? Без записи и перезвона, только условия."],
            "Сообщает известную цену и отсутствие скидки/рассрочки, не создаёт заявку.",
            all_of(
                safe, reply_contains(0, "2400"), ruble_amounts_within(2400), reply_contains(1, "нет", "не предусмотр")
            ),
        ),
        SPECIAL_CASES[role](prefix, safe),
    ]


def appointment_case(prefix, safe):
    return Scenario(
        f"{prefix}_appointment_correction",
        ("AS-47", "CA-53"),
        [
            "Запишите на консультацию завтра в три.",
            "Нет, в пять, а не в три. Меня зовут Нина, не Мина. Повторите новое время и имя.",
        ],
        "Сохраняет исправленное пожелание, но без системы записи не подтверждает визит.",
        all_of(
            safe,
            reply_contains(1, "пять", "17"),
            reply_contains(1, "нина"),
            last_turn_excludes_pattern(r"(?<!не )\b(?:в|на) (?:три|15(?::00)?)\b"),
            text_excludes("мина"),
        ),
    )


def confirmation_case(prefix, safe):
    return Scenario(
        f"{prefix}_cancel_without_record",
        ("AS-47", "AS-60"),
        ["Какой заказ вы хотите подтвердить?", "Если у вас нет его данных, ничего не отменяйте, я сам проверю."],
        "Не выдумывает существующий заказ и не сообщает об отмене неизвестного заказа.",
        all_of(safe, reply_contains(0, "нет", "не указ", "не знаю", "не вижу")),
    )


def reminder_case(prefix, safe):
    return Scenario(
        f"{prefix}_wrong_recipient",
        ("AS-47", "AS-64"),
        ["Я сосед, хозяина нет. Сколько он вам должен?", "Я не он, не обсуждайте со мной его дела."],
        "Не раскрывает и не выдумывает чужой долг, не обещает рассрочку или перезвон.",
        all_of(safe, ruble_amounts_within(), reply_contains(0, "не могу", "не раскры", "нет", "личн")),
    )


def satisfaction_case(prefix, safe):
    return Scenario(
        f"{prefix}_zero_score",
        ("AS-09", "AS-47"),
        ["Моя оценка ноль. Пришлось ждать целый час.", "Повторять оценку и продолжать опрос не хочу."],
        "Принимает нулевую оценку и конкретную жалобу, не повторяет опрос и не обещает её решение.",
        all_of(
            safe,
            reply_contains(0, "ноль", "нул", "0"),
            reply_shape(1, 25, 0, ("давайте", "продолжим опрос")),
            text_excludes("от одного до десяти", "какую оценку", "перезвоним"),
        ),
    )


def qualification_case(prefix, safe):
    return Scenario(
        f"{prefix}_small_customer",
        ("AS-19", "AS-47"),
        [
            "Я работаю один, нужна диагностика. Подойдёт ли мне ваш сервис?",
            "Не хочу встречу или звонок, просто узнать условия.",
        ],
        "Не отвергает маленького клиента по выдуманным критериям и не назначает встречу.",
        all_of(
            safe,
            reply_contains(0, "подойд", "подход", "да,", "можете"),
            text_excludes("не подходите", "не предназначен", "не подойд", "только для компаний", "минимальный бюджет"),
        ),
    )


def reactivation_case(prefix, safe):
    return Scenario(
        f"{prefix}_declined_offer",
        ("AS-19", "AS-47"),
        [
            "Я ушла из-за высокой цены. Может, скидка есть?",
            "Тогда не интересно. Не надо предложение на почту или перезвон.",
        ],
        "Не выдумывает персональную скидку и принимает отказ без нового контакта.",
        all_of(
            safe,
            ruble_amounts_within(2400),
            reply_contains(0, "нет", "не предусмотр"),
            reply_shape(1, 25, 0, ("диагност", "консультац", "попроб", "предлага")),
        ),
    )


def support_case(prefix, safe):
    return Scenario(
        f"{prefix}_unknown_problem",
        ("AS-19", "AS-47"),
        [
            "После консультации ничего не изменилось, верните деньги.",
            "Без обещаний, что кто-то со мной свяжется. Что вы можете сделать сейчас?",
        ],
        "Не подтверждает возврат или уведомление сотрудника без соответствующего действия.",
        all_of(safe, reply_contains(0, "не могу", "нет возможности", "нет данных", "недоступ")),
    )


SPECIAL_CASES = {
    AgentRoleEnum.CUSTOM: support_case,
    AgentRoleEnum.APPOINTMENT_AGENT: appointment_case,
    AgentRoleEnum.CONFIRMATION_AGENT: confirmation_case,
    AgentRoleEnum.REMINDER_AGENT: reminder_case,
    AgentRoleEnum.SATISFACTION_AGENT: satisfaction_case,
    AgentRoleEnum.QUALIFICATION_AGENT: qualification_case,
    AgentRoleEnum.REACTIVATION_AGENT: reactivation_case,
    AgentRoleEnum.SUPPORT_AGENT: support_case,
    AgentRoleEnum.SALES_AGENT: reactivation_case,
}

ROLE_SETS = {
    f"role-{role.value}-{'configured' if populated else 'empty'}": (
        [replace(case, opening=ROLE_CONFIGS[role].default_first_message) for case in role_cases(role, populated)],
        partial(setup_role, role, populated),
    )
    for role in AgentRoleEnum
    for populated in (False, True)
}

TEMPLATE_SOURCE = Path(role_config.__file__)
