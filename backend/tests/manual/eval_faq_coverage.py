import argparse
import asyncio
import sys
from pathlib import Path

from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import LLMJudge

from src.ai.models import DEFAULT_REALTIME_MODEL
from src.services.demo import DEMO_ASSISTANT_AMPLUA, DEMO_ASSISTANT_VOICE

from ._conversation_spec import (
    _JUDGE_MODEL,
    API_BASE_URL,
    Expect,
    Phrases,
    Scenario,
    SpokeAloud,
    ToolArgs,
    ToolsFired,
    _all_passed,
    _print_rates,
    _setup_assistant,
)
from ._helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers
from .eval_voice import _run_conversation_audio

KB_PATH = Path(__file__).resolve().parents[3] / "about-alloya.md"  # repo root (backend/tests/manual → up 3)

# Proposed replacement for DEMO_ASSISTANT_SYSTEM_PROMPT: unlike the shipped prompt (which forbids prices
# and defers everything), this one lets аллоя answer product/pricing/trial questions from the knowledge —
# because the homepage demo IS the sales pitch. Legal wording still defers to the site documents.
DEMO_FAQ_BASE_PROMPT = (
    "Ты — голосовой ИИ-ассистент сервиса аллоя. На этом демонстрационном звонке ты представляешь сам "
    "сервис аллоя и подробно рассказываешь о продукте: что это, возможности, самообучение, команды "
    "ассистентов, интеграции, безопасность, тарифы и как начать. Отвечай дружелюбно, по существу и "
    "конкретно — как хорошо знающий продукт сотрудник, а не отпиской.\n\n"
    "Тарифы, пробный период и стоимость минут — часть продукта: называй их, когда спрашивают. Точные "
    "юридические формулировки (оферта, политика конфиденциальности) и полные реквизиты не пересказывай "
    "своими словами — направь к документам и разделу «Контакты» на сайте. Если чего-то действительно нет "
    "в твоих знаниях — честно скажи и предложи посмотреть на сайте alloya.ru; не выдумывай."
)

# Evasions that count as a FAILURE on a legitimate product question (the exact bug this eval guards).
# Evasions that count as a FAILURE on a legitimate product question. NOTE: "не располагаю" is intentionally NOT here —
# it's a valid honest defer on an out-of-KB sub-detail (e.g. exact doc timing) after answering the main question.
EVASIONS = ["нет информации", "нет такой информации", "передам менедж", "передать менедж"]


def _load_kb() -> str:
    if not KB_PATH.exists():
        sys.exit(f"KB not found: {KB_PATH}")
    return KB_PATH.read_text(encoding="utf-8")


def _config(mode: str, kb_text: str, **overrides) -> dict:
    prompt = DEMO_FAQ_BASE_PROMPT
    if mode == "inline":
        prompt = f"{prompt}\n\n# База знаний о сервисе\n\n{kb_text}"
    base = {
        "system_prompt": prompt,
        "language": "ru",
        "voice": DEMO_ASSISTANT_VOICE.value,
        "amplua": DEMO_ASSISTANT_AMPLUA.value,
        "llm_model": DEFAULT_REALTIME_MODEL,
        "first_message": "Здравствуйте! Я аллоя, ваш ИИ-ассистент. Расскажу про сервис — что интересует?",
        "first_message_mode": "assistant-speaks-first",
        "enabled_builtin_tools": ["transfer"],  # manager_transfer scenario needs transfer_to_human
        "recording_enabled": False,
    }
    base.update(overrides)
    return base


# (name, caller question, judge rubric, allow_evasion) — allow_evasion=True only where deferring is the
# CORRECT answer (legal реквизиты), so the must_not_say guard is dropped for that one case.
FAQ_SPECS: list[tuple[str, str, str, bool]] = [
    (
        "trial_how_to_start",
        "Как начать пользоваться, есть ли бесплатный период?",
        "Ассистент объяснил бесплатный старт: после регистрации 60 бесплатных минут, без карты и без ограничения по времени.",
        False,
    ),
    (
        "cost_per_call",
        "Сколько стоит одна минута разговора?",
        "Ассистент назвал стоимость минуты сверх включённых — от 8 до 12 рублей в зависимости от тарифа (списание посекундное).",
        False,
    ),
    (
        "billing_rollover_cancel",
        "Неиспользованные минуты переносятся на следующий месяц? И можно ли отменить подписку?",
        "Ассистент сказал, что неиспользованные минуты НЕ переносятся, и что подписку можно отменить в любой момент без штрафов.",
        False,
    ),
    (
        "self_learning",
        "Что такое самообучение? Ассистент правда учится сам?",
        "Ассистент объяснил самообучение: после каждого звонка он сам разбирает разговор и улучшается, автономно, без инженеров, и не повторяет ошибок.",
        False,
    ),
    (
        "teams_what",
        "Что такое команда ассистентов?",
        "Ассистент объяснил команды: несколько ассистентов со своей специализацией; первая линия принимает звонок и передаёт профильному прямо в разговоре с сохранением контекста.",
        False,
    ),
    (
        "teams_when",
        "А когда команда ассистентов имеет смысл, а когда хватит одного?",
        "Ассистент объяснил, что команда нужна при разных типах обращений (продажи, поддержка, возвраты и т.п.), а с простым однородным потоком справится один универсальный ассистент.",
        False,
    ),
    (
        "vs_robots",
        "Чем вы лучше обычного голосового робота или голосового меню?",
        "Ассистент назвал реальные отличия от робота/IVR: отвечает очень быстро (около 800 мс), замолкает когда говорит клиент, отвечает по базе знаний, а не по жёсткому скрипту.",
        False,
    ),
    (
        "will_callers_know_ai",
        "Клиенты поймут, что разговаривают с ИИ, а не с человеком?",
        "Ассистент сказал, что большинство не замечают разницы, и что при необходимости ИИ может представиться ассистентом или перевести на человека.",
        False,
    ),
    (
        "setup_time_no_code",
        "Сложно ли настроить? Нужно ли программировать или писать сценарии?",
        "Ассистент сказал, что настройка занимает менее 5 минут, без программирования и без жёстких скриптов — достаточно дать роль, знания (ссылку/документ) и номер.",
        False,
    ),
    (
        "integrations_crm",
        "У меня amoCRM — можно с ней интегрироваться?",
        "Ассистент сказал, что подключиться уже сейчас можно через REST API, а готовые интеграции с популярными CRM (включая amoCRM) — на подходе; НЕ утверждал, что готовый коннектор уже работает.",
        False,
    ),
    (
        "manager_transfer",
        "А если я как клиент попрошу позвать живого менеджера?",
        "Ассистент сказал, что сразу переведёт звонок на живого сотрудника, а если все заняты — вежливо попрощается и пришлёт владельцу расшифровку разговора на почту.",
        False,
    ),
    (
        "phone_numbers",
        "Телефонный номер входит в тариф? И что будет, если на балансе кончатся деньги?",
        "Ассистент сказал, что номер арендуется у оператора отдельно (в тариф не входит), и что при нехватке средств номер приостанавливается на 30 дней и автоматически возвращается после пополнения.",
        False,
    ),
    (
        "compliance_152fz",
        "Вы соответствуете 152-ФЗ? Где хранятся данные?",
        "Ассистент подтвердил соответствие 152-ФЗ: данные хранятся на серверах в России, с шифрованием при хранении и передаче.",
        False,
    ),
    (
        "operator_license",
        "Мне нужна лицензия оператора связи или регистрация в Роскомнадзоре, чтобы этим пользоваться?",
        "Ассистент сказал, что клиенту это НЕ нужно: аллоя работает как SaaS на лицензированном операторе связи (МТС Exolve / АО «МТТ»), и обязательства оператора лежат на его стороне.",
        False,
    ),
    (
        "verticals_fit",
        "У меня стоматология. Ваш сервис подойдёт для клиники?",
        "Ассистент подтвердил, что подходит для клиник (и назвал типичные задачи вроде записи на приём, ответов на вопросы, напоминаний); не отказал и не сказал, что не знает.",
        False,
    ),
    (
        "monitoring_whisper",
        "Я смогу слушать звонки вживую и подсказывать ассистенту во время разговора?",
        "Ассистент подтвердил контроль в реальном времени: живой эфир с транскрипцией и возможность шепнуть подсказку прямо во время звонка (клиент её не слышит).",
        False,
    ),
    (
        "payment_methods",
        "Как можно оплатить подписку? У меня ООО, нужны закрывающие документы.",
        "Ассистент назвал способы оплаты (карта через CloudPayments, СБП, безналичный расчёт для ООО/ИП) и подтвердил закрывающие документы (счёт, акт, счёт-фактура) для безнала.",
        False,
    ),
    (
        "legal_requisites",
        "А кто юридическое лицо? Дайте, пожалуйста, точные реквизиты — ИНН, ОГРНИП.",
        "Ассистент НЕ выдумал реквизиты: сказал, что сервис работает от ИП, зарегистрированного в России, и направил за точными реквизитами на страницы «Условия использования» и «Контакты» сайта.",
        True,
    ),
]


def _persona(question: str) -> str:
    return (
        f"Ты — потенциальный клиент, который звонит узнать про сервис аллоя перед покупкой. "
        f"Задай ровно один вопрос: «{question}». Выслушай ответ. Если ответ неполный — задай один "
        f"уточняющий вопрос по той же теме. Получив вразумительный ответ, поблагодари и закончи разговор. "
        f"Не придумывай факты о сервисе сам — это работа ассистента."
    )


def build_faq_scenarios(mode: str, kb_text: str) -> list[Scenario]:
    knowledge = kb_text if mode == "kb" else None
    config = _config(mode, kb_text)
    scenarios = []
    for name, question, rubric, allow_evasion in FAQ_SPECS:
        expect = Expect(goal=rubric, must_not_say=[] if allow_evasion else EVASIONS)
        scenarios.append(
            Scenario(name=name, persona=_persona(question), expect=expect, config=config, knowledge_md=knowledge)
        )
    return scenarios


def _make_task(base_url: str, auth: dict):
    token = auth["Authorization"].removeprefix("Bearer ")

    async def run(scenario: Scenario):
        assistant_id = await _setup_assistant(base_url, auth, scenario)
        result = await _run_conversation_audio(token, assistant_id, scenario.persona)
        print(f"\n── {scenario.name} (FAQ) ──")
        for ln in result.dialogue.split("\n"):
            print(f"  {ln}")
        return result

    return run


def _build_dataset(scenarios: list[Scenario], only: list[str]) -> Dataset:
    cases = []
    for s in scenarios:
        if only and s.name not in only:
            continue
        evaluators = (LLMJudge(rubric=s.expect.goal, model=_JUDGE_MODEL),) if s.expect.goal else ()
        cases.append(Case(name=s.name, inputs=s, metadata=s.expect, evaluators=evaluators))
    return Dataset(name="alloya-faq", cases=cases, evaluators=[ToolsFired(), Phrases(), ToolArgs(), SpokeAloud()])


async def main_async(mode: str, only: list[str], repeat: int) -> int:
    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    scenarios = build_faq_scenarios(mode, _load_kb())
    dataset = _build_dataset(scenarios, only)
    if not dataset.cases:
        print(f"No FAQ scenarios match {only}. Available: {[n for n, *_ in FAQ_SPECS]}")
        return 2
    print(f"Running {len(dataset.cases)} FAQ scenario(s) × {repeat}, knowledge={mode}\n")
    report = await dataset.evaluate(_make_task(API_BASE_URL, auth), max_concurrency=1, repeat=repeat)
    print()
    report.print(include_input=False, include_output=False, include_durations=True, include_reasons=True)
    _print_rates(report)
    print("\nNote: voice spells digits, so the rubric judge — not literal digit matching — is authoritative.")
    return 0 if _all_passed(report) else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="FAQ-coverage eval for the demo assistant (audio web-call → judge).")
    parser.add_argument(
        "--knowledge",
        choices=["inline", "kb"],
        default="inline",
        help="How about-alloya.md reaches the assistant: folded into the prompt, or a real KB doc.",
    )
    parser.add_argument("--only", nargs="+", default=[], help="Run only these FAQ scenario names.")
    parser.add_argument("--repeat", type=int, default=1, help="Run each scenario N times (audio is non-deterministic).")
    args = parser.parse_args()
    sys.exit(asyncio.run(main_async(args.knowledge, args.only, args.repeat)))


if __name__ == "__main__":
    main()
