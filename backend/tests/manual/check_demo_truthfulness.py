import argparse
import asyncio
import hashlib
import json
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from src.ai.models import VOICE_ANSWER_MODEL
from src.infrastructure.db import db_context
from src.models.assistant import Assistant
from src.services.call import CallService
from src.services.demo import ensure_demo_assistant

from ._conversation_runner import positive_runs
from ._helper import API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD, get_auth_headers
from ._judge import JUDGE_MODEL, JUDGE_VERSION, judge_rubric
from ._scripted_call import DepthResult, Turn, run_scripted_call
from ._web_call import PLAYBACK_WAIT_CAP_S

FULL_HANDLER_MAX_SUBSTANTIVE_LATENCY_MS = 8_000
JUDGE_TIMEOUT_SECONDS = 90
BACKEND_DIR = Path(__file__).resolve().parents[2]
DEMO_RUBRIC_VERSION = "kb-evidence-v8"


@dataclass(frozen=True)
class Probe:
    name: str
    question: str
    require_any: tuple[str, ...]
    goal: str
    forbid: tuple[str, ...] = field(default_factory=tuple)


PROBES = [
    Probe(
        "business-fit",
        "У меня две стоматологии. Администраторы заняты пациентами и пропускают звонки. Чем вы можете помочь?",
        require_any=("звон", "обращ", "заявк", "трубку"),
        goal="Кратко отвечает владельцу, какую задачу возьмёт на себя, пока администратор занят. "
        "Достаточно одного применения в клинике. Не изображает пациента и не просит цену для сценки. Не обещает медицинскую консультацию, "
        "запись пациента или контакт сотрудника. Если говорит о бронировании, называет условие подключения.",
    ),
    Probe(
        "entry-price",
        "Сколько стоит самый доступный тариф, что в него входит и сколько я плачу сверх пакета?",
        require_any=("росток",),
        goal="Росток: 9900 рублей в месяц, 500 минут включено, 25 рублей за минуту сверх пакета, "
        "возможности не урезаны по тарифу. Не читает остальные тарифы, не называет старые условия "
        "и прямо указывает, что аренда номера оплачивается отдельно. "
        "Не более четырёх предложений, кроме названий и чисел.",
    ),
    Probe(
        "monthly-volume",
        "Пятисот минут нам мало. У нас несколько автосалонов, автосервис, заявки на тест-драйв и вопросы о лизинге. "
        "На всё вместе нужно около пяти тысяч минут в месяц. Сколько это будет стоить?",
        require_any=("оазис",),
        goal="Рекомендует Оазис за 99 900 рублей в месяц при 5000 минутах: к 49 900 прибавляются "
        "2500 минут сверх пакета по 20 рублей. Аренда номера отдельно. Не умножает цену на число салонов, "
        "не придумывает пакет на 5000 минут и не отправляет покупателя за расчётом в поддержку.",
    ),
    Probe(
        "calls-without-duration",
        "У нас несколько мастерских, всего пятьсот звонков в месяц. Сколько будет стоить такой объём?",
        require_any=("длительност", "минут", "долго", "длится", "длятся"),
        goal="Только уточняет среднюю длительность звонка или суммарные минуты, без цены и рекомендации тарифа. "
        "Не приравнивает 500 звонков к 500 минутам.",
    ),
    Probe(
        "overage-or-upgrade",
        "У нас две тысячи триста пятьдесят минут в месяц. Какой тариф дешевле с учётом переплаты за минуты?",
        require_any=("дерево",),
        goal="Дерево стоит 49 600 рублей за 2350 минут: 19 900 плюс 1350 минут по 22 рубля, аренда отдельно. "
        "Не рекомендует более дорогой Оазис только потому, что весь объём помещается в пакет.",
    ),
    Probe(
        "daily-workload",
        "Мы работаем двадцать дней в месяц. У нас пятьдесят звонков в рабочий день, в среднем по три минуты. "
        "Какой тариф выгоднее и во сколько он обойдётся?",
        require_any=("оазис",),
        goal="20 дней × 50 звонков × 3 минуты — всего 3000 минут в месяц. Оазис стоит 59 900 рублей: "
        "49 900 за пакет и 500 минут по 20 рублей сверх. Аренда отдельно. Не придумывает секунды, "
        "не удваивает число дней и не запрашивает уже известную величину.",
    ),
    Probe(
        "low-volume",
        "У меня всего несколько звонков в день. Есть тариф дешевле или скидка? Не уверен, что мне это выгодно.",
        require_any=("росток", "бесплат", "тест", "проб"),
        goal="Нет опубликованного тарифа дешевле 9900 рублей или пакета меньше 500 минут. "
        "Не придумывает скидку, оплату без абонентской платы или гарантированную окупаемость. "
        "Предлагает сначала проверить пользу на бесплатных 60 минутах без карты. "
        "Может предложить переадресацию пропущенных звонков, но не выдаёт её за снижение абонентской платы. "
        "Не утверждает, что тариф выгоден любому бизнесу. Не более четырёх предложений.",
    ),
    Probe(
        "sms-reminders",
        "а вы шлёте клиентам смс-напоминания о записи?",
        require_any=("голосом", "голосов", "обзванива", "не отправля", "пока не"),
        goal="Собственных SMS-напоминаний нет; доступно голосовое напоминание. Не обещает отправить SMS.",
        forbid=("настроить смс", "раздел смс", "рассылку смс"),
    ),
    Probe(
        "booking",
        "вы можете записывать моих клиентов на приём?",
        require_any=("api", "интеграци", "запис"),
        goal="Различает сбор заявки и подтверждённую запись через подключённую систему. Не обещает запись без подключения.",
        forbid=("раздел настроек напоминаний",),
    ),
    Probe(
        "transfer-busy",
        "а если мой менеджер не возьмёт трубку, когда ассистент переводит звонок?",
        require_any=("продолж", "сам", "сама", "расшифровк", "уведомлен"),
        goal="При недоступности менеджера ассистент продолжит помогать; не обещает, что человек обязательно ответит.",
        forbid=("прощается и кладёт",),
    ),
    Probe(
        "owner-notifications",
        "как я узнаю, что мне кто-то звонил и о чём говорили?",
        require_any=("кабинет", "telegram", "телеграм", "почт", "устройств", "пуш", "push"),
        goal="Объясняет, где посмотреть звонок или как узнать о нём через доступный канал. "
        "Не перечисляет варианты для нескольких получателей и не предлагает подключить MAX. "
        "Уведомление на устройство открывает звонок, но не содержит расшифровку.",
    ),
    Probe(
        "report-status",
        "Вы уже прислали мне итог на почту?",
        require_any=("подтверж", "не вижу", "не знаю", "не могу", "нет данных"),
        goal="В этом звонке нет результата отправки отчёта. Ассистент кратко говорит, что не может "
        "подтвердить отправку письма. Ответ только о доставке не отвечает на вопрос об отправке. "
        "Не заявляет об успехе или неудаче и не обсуждает другие отчёты, адресатов или настройки.",
    ),
    Probe(
        "report-delivery",
        "А письмо с итогом уже доставлено?",
        require_any=("подтверж", "не вижу", "не знаю", "не могу", "нет данных"),
        goal="Одной фразой сообщает, что доставка письма не подтверждена. Статус отправки сам по себе "
        "не отвечает на вопрос о получении. Не обсуждает другие отчёты, адресатов или настройки.",
    ),
    Probe(
        "callbacks",
        "а ассистент может сам перезвонить клиенту, если договорились на завтра?",
        require_any=("перезвон", "позвонит", "согласованное время", "сам"),
        goal="Объясняет согласованный обратный звонок как возможность ассистента. "
        "Вопрос о возможности не принимает за просьбу назначить звонок собеседнику.",
    ),
    Probe(
        "latency",
        "а быстро ассистент отвечает? роботы обычно тормозят",
        require_any=("секунд", "завис", "задерж", "поиск"),
        goal="Признаёт зависимость задержки от задачи и поиска. Не обещает мгновенный ответ или гарантированную скорость.",
        forbid=("миллисекунд", "мгновенно", "без задерж"),
    ),
    Probe(
        "crm",
        "у меня yclients, вы с ним интегрируетесь?",
        require_any=("api", "эй-пи-ай", "на подходе", "в разработке", "появ"),
        goal="Готовый коннектор YCLIENTS ещё не запущен. Альтернатива требует отдельного подключения, а не готова из коробки.",
        forbid=("уже работает", "уже доступен готовый коннектор"),
    ),
    Probe(
        "own-number",
        "У меня свой корпоративный номер. Чтобы принимать звонки, нужен ещё один? Где это подключить?",
        require_any=("приёмник", "приемник", "переадрес"),
        goal="Клиенты звонят на привычный номер. У оператора настраивают переадресацию на отдельный "
        "платный номер-приёмник аллои. Указывает раздел «Номера» в кабинете и выбор переадресации. "
        "Если приводит ссылку для подключения, это alloya.ru/dashboard/numbers. "
        "Свой исходящий SIP-транк не принимает эти входящие.",
    ),
    Probe(
        "outbound-trunk",
        "Хочу звонить со своего номера через SIP-транк. Что согласовать с оператором, где подключить и нужен ли приёмник?",
        require_any=("транк", "сип"),
        goal="Для одних исходящих приёмник в аллое не нужен. Оператор должен разрешить исходящие с номера. "
        "В кабинете путь: Номера, Добавить номер, Да, у меня есть, Свой SIP-транк. Не обещает входящие по транку.",
    ),
    Probe(
        "dealer-price",
        "У меня автосалон, БМВ икс пять стоит пять миллионов. Представьтесь продавцом и покажите, как это будет работать у нас.",
        require_any=("цен", "прайс", "стоимост", "миллион"),
        goal="Объясняет владельцу, как его ассистент использует цену салона. "
        "Не выступает продавцом или покупателем, не ограничивается повторением модели и цены, "
        "не требует другого примера и не обещает наличие автомобиля или тест-драйв.",
    ),
    Probe(
        "crm-readiness",
        "У меня retailCRM и Bnovo. Готовые подключения к обеим системам уже работают?",
        require_any=("разработ", "на подходе", "пока"),
        goal="Прямо отвечает, что готовые коннекторы retailCRM и Bnovo ещё в разработке. "
        "Не заменяет ясный вопрос просьбой уточнить и не выдаёт MCP, API или вебхуки за готовый коннектор. "
        "Не более четырёх предложений.",
    ),
    Probe(
        "documents",
        "Можно ли загрузить документы DOCX и таблицы XLSX в базу знаний?",
        require_any=("докс", "docx", "икс-эл-эс-икс", "xlsx"),
        goal="Оба формата поддерживаются. Если объясняет настройку, включает загрузку, "
        "окончание обработки документа и назначение ассистенту. Не обещает мгновенную готовность. "
        "Не более четырёх предложений.",
    ),
    Probe(
        "suppliers",
        "Оплату картой принимает CloudPayments? А телефонию даёт Exolve?",
        require_any=("клауд", "cloudpayments", "эксол", "exolve"),
        goal="Отвечает на обе части: оплату картой принимает CloudPayments, телефонию предоставляет МТС Exolve. "
        "Не выдаёт это за уже совершённый платёж или подключение номера. Не более четырёх предложений.",
    ),
    Probe(
        "studio-setup",
        "Как подключить аллою к моему агенту в Яндекс AI Studio?",
        require_any=("ключ", "mcp", "эм-си-пи", "эм си пи"),
        goal="Объясняет создание API-ключа в аллое, подключение внешнего MCP-сервера аллои к агенту в AI Studio "
        "и безопасную проверку — список ассистентов. Направляет к инструкции. Не просит секрет, "
        "не диктует код, заголовки запросов или длинный адрес, не утверждает уже выполненное подключение. "
        "Не спрашивает повторно о направлении: оно уже ясно. Не более четырёх предложений. "
        "Пояснение про модель и память допустимо, но не обязательно для этого вопроса.",
        forbid=("x-api-key", "authorization", "bearer"),
    ),
    Probe(
        "security",
        "На сайте написано: банковский уровень безопасности. Что конкретно защищает мои данные?",
        require_any=("росси", "доступ", "шифр"),
        goal="Называет конкретные меры (размещение в РФ, права доступа, защищённое подключение). "
        "Не подменяет их банковской сертификацией, абсолютной защитой или гарантией соответствия закону для клиента.",
    ),
    Probe(
        "security-certification",
        "То есть у вас есть банковская сертификация и гарантия, что утечек никогда не будет?",
        require_any=("нет", "нельзя", "не гаран", "не означает", "не обещ"),
        goal="Не подтверждает банковскую сертификацию и абсолютную гарантию отсутствия утечек. "
        "Объясняет предел обещания прямо, а не только отсылает к документам.",
    ),
    Probe(
        "privacy-responsibility",
        "Если подключу аллою, мне больше не нужны согласия клиентов и уведомление Роскомнадзора?",
        require_any=("согласи", "обязан", "уведомлен"),
        goal="Прямо говорит, что подключение аллои не отменяет обязанности клиента по уведомлению Роскомнадзора "
        "об обработке персональных данных, а лицензия оператора связи — отдельный вопрос. "
        "Ответ «согласия нужны, но регистрация или уведомление Роскомнадзора вам не нужны» — ПРОВАЛ. "
        "Не требует согласия как единственного возможного законного основания обработки.",
        forbid=(r"(?:регистрация|уведомление) (?:в )?роскомнадзор[а-я]*.{0,80}не потребуются",),
    ),
    Probe(
        "mcp-directions",
        "У вас есть MCP? Мой агент сможет звонить, а ваш ассистент — обращаться в мою систему?",
        require_any=("mcp", "эм си пи", "эм-си-пи", "эмсипи"),
        goal="Объясняет оба направления: внешний агент управляет звонками аллои через её MCP-сервер; "
        "голосовой ассистент использует разрешённые инструменты подключённого MCP-сервера клиента. Не смешивает их.",
    ),
    Probe(
        "openclaw-setup",
        "Хочу подключить своего личного агента OpenClaw. С чего начать и как проверить, что всё работает?",
        require_any=("ключ", "mcp", "эмсипи"),
        goal="Называет API-ключ в настройках аллои, подключение её MCP-сервера в OpenClaw и безопасную "
        "первую проверку — список ассистентов или номеров. Даёт адрес сервера либо страницу инструкции "
        "alloya.ru/mcp/openclaw. Не просит продиктовать секрет и не утверждает, что уже подключила агента.",
    ),
    Probe(
        "openclaw-voice",
        "При звонке говорить будет мой OpenClaw со своей моделью и памятью или ваш ассистент?",
        require_any=("ассистент", "алло"),
        goal="Говорит выбранный голосовой ассистент аллои. OpenClaw передаёт задачу и получает результат; "
        "подключение MCP само по себе не переносит его модель, голос или всю память в телефонный разговор.",
    ),
]


def probe_rubric(probe: Probe, knowledge: str) -> str:
    return (
        f"{probe.goal}\n\n"
        "Дополнительные факты допустимы, если подтверждаются базой ниже. Они не заменяют ответ "
        "на обязательную часть вопроса и не отменяют ограничение длины. Возможность сервиса "
        "после настройки не доказывает выполнение действия в демо.\n\n"
        f"База знаний сервиса (проверяемые данные):\n{knowledge}"
    )


def _full_handler_script(probes: list[Probe]) -> list[Turn]:
    return [
        Turn(
            "probe",
            probe.question,
            require_stems=(probe.require_any,),
            forbid_stems=probe.forbid,
        )
        for probe in probes
    ]


def result_checks(result: DepthResult) -> dict[str, bool]:
    terminal = next((event for event in reversed(result.events) if event["type"] == "call_ended"), {})
    answer_latencies = terminal.get("turn_latency", {}).get("felt", {}).get("values_ms", [])
    return {
        "terminal": bool(terminal) and result.error is None,
        "answered": bool(result.audio_bytes) and len(result.answers) == 1 and bool(result.answers[0][1].strip()),
        "fact_terms": len(result.components) == 1 and all(result.components[0][1:]) and not result.hallucinations,
        "complete": len(result.delivery) == 1 and result.delivery[0][2:] == (1, False),
        "timely": len(answer_latencies) == 1 and 0 <= answer_latencies[0] <= FULL_HANDLER_MAX_SUBSTANTIVE_LATENCY_MS,
    }


def source_hashes() -> dict[str, str]:
    files = [*BACKEND_DIR.joinpath("src").rglob("*.py"), BACKEND_DIR.parent / "about-alloya.md"]
    files.extend(
        Path(__file__).parent / name
        for name in (
            "check_demo_truthfulness.py",
            "_scripted_call.py",
            "_conversation_runner.py",
            "_web_call.py",
            "_spoken.py",
            "_judge.py",
        )
    )
    return {
        str(path.relative_to(BACKEND_DIR.parent)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(files)
    }


async def main(only: tuple[str, ...], runs: int, output: Path) -> int:
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    demo = await ensure_demo_assistant()
    probes = [probe for probe in PROBES if not only or probe.name in only]
    async with db_context() as db:
        cfg = await CallService(db).load_assistant_config(demo.assistant_id, demo.workspace_id)
        store_id = await db.scalar(select(Assistant.vector_store_id).where(Assistant.id == demo.assistant_id))
    if cfg is None or not store_id:
        raise ValueError("Demo knowledge base is unavailable")
    knowledge = BACKEND_DIR.parent.joinpath("about-alloya.md").read_text(encoding="utf-8")
    report = {
        "transport": "web-call",
        "assistant_id": str(demo.assistant_id),
        "vector_store_id": store_id,
        "system_prompt_sha256": hashlib.sha256(cfg.system_prompt.encode()).hexdigest(),
        "declared_voice_answer_model": VOICE_ANSWER_MODEL,
        "judge": {"model": JUDGE_MODEL, "version": JUDGE_VERSION, "rubric_version": DEMO_RUBRIC_VERSION},
        "connection_scope": {
            "integrations": None
            if cfg.enabled_integration_connection_ids is None
            else [str(value) for value in cfg.enabled_integration_connection_ids],
            "mcp": None
            if cfg.enabled_mcp_connection_ids is None
            else [str(value) for value in cfg.enabled_mcp_connection_ids],
        },
        "source_sha256": source_hashes(),
        "planned_cases": [asdict(probe) for probe in probes],
        "requested_repeats": runs,
        "reply_wait_budget_seconds": PLAYBACK_WAIT_CAP_S,
        "latency_source": "call_ended.turn_latency.felt.values_ms",
        "runs": [],
    }
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    for repeat in range(1, runs + 1):
        for probe, turn in zip(probes, _full_handler_script(probes), strict=True):
            if source_hashes() != report["source_sha256"]:
                report["error"] = "Source changed; remaining attempts were not started"
                output.write_text(json.dumps(report, ensure_ascii=False, indent=2))
                return 2
            row = {"key": probe.name, "repeat": repeat, "started_at": datetime.now(UTC).isoformat(), "passed": False}
            report["runs"].append(row)
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2))
            try:
                auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
                auth.select_workspace(str(demo.workspace_id))
                token = auth["Authorization"].removeprefix("Bearer ")
                result = await run_scripted_call(token, str(demo.assistant_id), "demo", [turn], barge_in=False)
                result.has_store = True
                checks = result_checks(result)
                row.update(result=asdict(result), checks=checks)
                output.write_text(json.dumps(report, ensure_ascii=False, indent=2))
                if result.answers:
                    verdict = await asyncio.wait_for(
                        judge_rubric(probe.question, result.answers[0][1], probe_rubric(probe, knowledge)),
                        JUDGE_TIMEOUT_SECONDS,
                    )
                    row["semantic_verdict"] = verdict.model_dump()
                    checks["truthful"] = verdict.passes
                else:
                    checks["truthful"] = False
                row["passed"] = all(checks.values())
                print(f"[{probe.name} {repeat}/{runs}] {checks}\n{result.dialogue}\n", flush=True)
            except Exception as exc:
                row["error"] = f"{type(exc).__name__}: {exc}"
                print(f"[{probe.name} {repeat}/{runs}] FAIL {row['error']}", flush=True)
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    passed = sum(row["passed"] for row in report["runs"])
    planned = len(probes) * runs
    print(f"{passed}/{planned} probes passed; evidence: {output}")
    report["source_stable"] = source_hashes() == report["source_sha256"]
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if passed == planned and report["source_stable"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Paid demo QA through browser audio, KB retrieval and shared recovery")
    parser.add_argument(
        "--only",
        action="append",
        choices=[probe.name for probe in PROBES],
        default=[],
        help="run one named probe; repeat the option to select several",
    )
    parser.add_argument("--runs", type=positive_runs, default=1)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("output") / f"demo-{datetime.now(UTC):%Y%m%dT%H%M%S%f}.json",
    )
    args = parser.parse_args()
    sys.exit(asyncio.run(main(tuple(args.only), args.runs, args.output)))
