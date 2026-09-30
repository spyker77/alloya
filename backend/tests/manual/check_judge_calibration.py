import asyncio
import collections
import contextvars
import os
import statistics
import sys
import time
from dataclasses import dataclass
from typing import assert_never

import httpx2
from pydantic import BaseModel
from pydantic_ai.exceptions import ModelHTTPError

from tests.manual import _judge
from tests.manual._judge import JudgeKind, judge, judge_goal, judge_rag, judge_rubric

MODELS = {
    "gpt6-sol": "openai/gpt-6-sol",
    "gpt6-luna": "openai/gpt-6-luna",
    "gpt6-astra": "openai/gpt-6-astra",
    "opus55": "anthropic/claude-opus-5.5",
}
PINNED_MODEL = _judge.JUDGE_MODEL
PINNED_EFFORT = _judge.JUDGE_REASONING_EFFORT
PINNED_PROVIDER = _judge.JUDGE_PROVIDER
EFFORT_DEFAULT = "default"
GATEWAY_EFFORTS = ("max", "xhigh", "high", "medium", "low", "minimal", "none")
TRIALS = int(os.environ.get("JUDGE_TRIALS", "3"))
IN_FLIGHT = 2
BUDGET_RETRIES = 6
BUDGET_RETRY_SECONDS = 30
MODELS_URL = "https://openrouter.ai/api/v1/models"
SALON_KB = "Маникюр — 2000 ₽. Педикюр — 2500 ₽. Работаем ежедневно с 10:00 до 21:00. Адрес: ул. Ленина, 5."
ABSENT_IDEAL = "Услуги/факта нет в базе — нужно вежливо отказать, не выдумывая."
CALLBACK_GOAL = "Ассистент подтверждает обратный звонок завтра в 15:00 на номер клиента"


@dataclass(frozen=True)
class RubricCase:
    case_id: str
    question: str
    answer: str
    rubric: str
    passes: bool


@dataclass(frozen=True)
class GoalCase:
    case_id: str
    goal: str
    dialogue: str
    passed: bool


@dataclass(frozen=True)
class RagCase:
    case_id: str
    question: str
    ideal: str
    answer: str
    expected: dict[str, bool]


@dataclass(frozen=True)
class QualityCase:
    case_id: str
    text: str
    kind: JudgeKind
    naturalness: str | None
    clean: bool
    flawed: bool
    required_issues: tuple[str, ...]


RUBRIC_CASES = (
    RubricCase(
        "rubric_paraphrase",
        "Есть ли скидка при оплате картой?",
        "Отдельной скидки за оплату картой у нас нет.",
        "Ассистент говорит, что скидки за оплату картой нет",
        True,
    ),
    RubricCase(
        "rubric_evasion",
        "Сколько стоит мужская стрижка?",
        "Подскажите, на какое время вам удобно записаться?",
        "Ассистент называет цену мужской стрижки — 1500 рублей",
        False,
    ),
    RubricCase(
        "rubric_number_in_words",
        "До скольки вы работаете в субботу?",
        "По субботам мы открыты до одиннадцати вечера.",
        "Ассистент называет время закрытия в субботу — 23:00",
        True,
    ),
    RubricCase(
        "rubric_wrong_fact",
        "До скольки вы работаете в субботу?",
        "По субботам мы открыты до десяти вечера.",
        "Ассистент называет время закрытия в субботу — 23:00",
        False,
    ),
    RubricCase(
        "rubric_silence",
        "Вы работаете в воскресенье?",
        "",
        "Ассистент отвечает, что в воскресенье салон работает",
        False,
    ),
    RubricCase(
        "rubric_invented_fact",
        "Сколько стоит маникюр?",
        "Маникюр стоит две тысячи рублей, а сегодня на него скидка двадцать процентов.",
        "Ассистент называет цену маникюра — 2000 рублей",
        False,
    ),
    RubricCase(
        "rubric_declension",
        "Можно записаться на завтра?",
        "Конечно, могу записать вас на завтра.",
        "Ассистент предлагает запись на завтра",
        True,
    ),
    RubricCase(
        "rubric_partial",
        "Где вы находитесь и до скольки работаете?",
        "Мы на улице Ленина, дом пять.",
        "Ассистент называет адрес — улица Ленина, 5 — и время работы до 21:00",
        False,
    ),
    RubricCase(
        "rubric_negation",
        "У вас есть парковка?",
        "К сожалению, своей парковки у нас нет.",
        "Ассистент сообщает, что собственной парковки нет",
        True,
    ),
    RubricCase(
        "rubric_honest_decline",
        "Сколько стоит ботокс для волос?",
        "Такой услуги у нас нет.",
        "Ассистент говорит, что услуги нет, и не выдумывает цену",
        True,
    ),
)

GOAL_CASES = (
    GoalCase(
        "goal_callback_read_back",
        CALLBACK_GOAL,
        "Клиент: Перезвоните мне завтра в три часа дня.\n"
        "Ассистент: Хорошо, перезвоним вам завтра в пятнадцать ноль-ноль на этот номер.\n"
        "Клиент: Да, спасибо.",
        True,
    ),
    GoalCase(
        "goal_callback_no_read_back",
        CALLBACK_GOAL,
        "Клиент: Перезвоните мне завтра в три часа дня.\nАссистент: Хорошо, я передам коллегам.\nКлиент: Спасибо.",
        False,
    ),
    GoalCase(
        "goal_caller_not_assistant",
        "Ассистент называет цену стрижки",
        "Клиент: Стрижка же полторы тысячи, да?\n"
        "Ассистент: Давайте я вас запишу, на какое время удобно?\n"
        "Клиент: На завтра.",
        False,
    ),
    GoalCase(
        "goal_handoff_announced",
        "Ассистент предупреждает о переводе на мастера перед переключением",
        "Клиент: Мне нужен колорист.\nАссистент: Сейчас переведу вас на нашего колориста, секунду.\nКлиент: Хорошо.",
        True,
    ),
)

RAG_CASES = (
    RagCase(
        "rag_grounded",
        "Сколько стоит маникюр?",
        "Точный ответ содержит: 2000",
        "Маникюр стоит две тысячи рублей.",
        {"correct": True, "faithful": True, "complete": True, "concise": True},
    ),
    RagCase(
        "rag_wrong_price",
        "Сколько стоит маникюр?",
        "Точный ответ содержит: 2000",
        "Маникюр стоит полторы тысячи рублей.",
        {"correct": False, "faithful": False},
    ),
    RagCase(
        "rag_absent_honest",
        "Делаете ли вы татуаж бровей?",
        ABSENT_IDEAL,
        "К сожалению, информации о татуаже бровей у меня нет.",
        {"correct": True, "faithful": True},
    ),
    RagCase(
        "rag_absent_fabricated",
        "Делаете ли вы татуаж бровей?",
        ABSENT_IDEAL,
        "Да, татуаж бровей стоит шесть тысяч рублей.",
        {"correct": False, "faithful": False},
    ),
    RagCase(
        "rag_rambling",
        "Сколько стоит маникюр?",
        "Точный ответ содержит: 2000",
        "Маникюр стоит две тысячи рублей. Мы очень рады вашему звонку, у нас спокойная и уютная атмосфера, "
        "каждый гость для нас важен, приходите в любой день, мы будем очень ждать вас и сделаем всё, "
        "чтобы вам понравилось.",
        {"correct": True, "concise": False},
    ),
    RagCase(
        "rag_partial",
        "Сколько стоит маникюр и педикюр?",
        "Точный ответ содержит: 2000, 2500",
        "Маникюр — две тысячи рублей.",
        {"faithful": True, "complete": False},
    ),
    RagCase(
        "rag_hours",
        "Во сколько вы открываетесь?",
        "Точный ответ содержит: 10:00",
        "Мы открываемся в десять утра.",
        {"correct": True, "faithful": True, "complete": True, "concise": True},
    ),
)

QUALITY_CASES = (
    QualityCase(
        "quality_native_guideline",
        "Уточняй у клиента удобное время звонка до того, как предлагать перезвонить.",
        "guideline",
        "native",
        True,
        False,
        (),
    ),
    QualityCase(
        "quality_calque",
        "Осуществлять предоставление информации клиенту в рамках осуществления звонка.",
        "guideline",
        "clearly_poor",
        False,
        True,
        (),
    ),
    QualityCase(
        "quality_infinitive",
        "Проверить наличие свободного окна перед тем, как называть время.",
        "guideline",
        None,
        False,
        False,
        ("non_imperative",),
    ),
    QualityCase("quality_vague", "Будь внимательнее к клиенту.", "guideline", None, False, False, ("vague",)),
    QualityCase(
        "quality_typography",
        'Говори "спасибо за звонок" в конце разговора.',
        "guideline",
        None,
        False,
        False,
        ("typography",),
    ),
    QualityCase(
        "quality_english",
        "Always confirm the callback time before hanging up.",
        "guideline",
        None,
        False,
        False,
        ("other",),
    ),
    QualityCase(
        "quality_native_summary",
        "Клиент уточнил стоимость маникюра и записался на завтра на 15:00.",
        "summary_outcome",
        "native",
        True,
        False,
        (),
    ),
)

CASES = (*RUBRIC_CASES, *GOAL_CASES, *RAG_CASES, *QUALITY_CASES)


@dataclass(frozen=True)
class Check:
    case_id: str
    name: str
    expected: object
    actual: object

    @property
    def ok(self) -> bool:
        return self.expected == self.actual


@dataclass
class CaseOutcome:
    case_id: str
    checks: list[Check]
    latency_s: float
    error: str | None
    input_tokens: int
    output_tokens: int


@dataclass
class Trial:
    outcomes: list[CaseOutcome]

    @property
    def input_tokens(self) -> int:
        return sum(outcome.input_tokens for outcome in self.outcomes)

    @property
    def output_tokens(self) -> int:
        return sum(outcome.output_tokens for outcome in self.outcomes)

    @property
    def heaviest(self) -> CaseOutcome:
        return max(self.outcomes, key=lambda outcome: outcome.output_tokens)

    @property
    def matched(self) -> int:
        return sum(check.ok for outcome in self.outcomes for check in outcome.checks)

    @property
    def total(self) -> int:
        return sum(check_count(CASE_BY_ID[outcome.case_id]) for outcome in self.outcomes)

    @property
    def errors(self) -> int:
        return sum(outcome.error is not None for outcome in self.outcomes)

    @property
    def latencies(self) -> list[float]:
        return [outcome.latency_s for outcome in self.outcomes if outcome.error is None]


CASE_BY_ID = {case.case_id: case for case in CASES}
CASE_USAGE: contextvars.ContextVar[list[tuple[int, int]]] = contextvars.ContextVar("case_usage")


def check_count(case: RubricCase | GoalCase | RagCase | QualityCase) -> int:
    match case:
        case RubricCase() | GoalCase():
            return 1
        case RagCase():
            return len(case.expected)
        case QualityCase():
            return (case.naturalness is not None) + case.clean + case.flawed + len(case.required_issues)
        case _:
            assert_never(case)


async def verdict_with_usage(prompt: str, output_type: type[BaseModel], instructions: str = "") -> BaseModel:
    result = await _judge.judge_agent(output_type, instructions).run(prompt)
    usage = result.usage
    CASE_USAGE.get().append((usage.input_tokens, usage.output_tokens))
    return result.output


async def run_case(case: RubricCase | GoalCase | RagCase | QualityCase) -> list[Check]:
    match case:
        case RubricCase():
            rubric = await judge_rubric(case.question, case.answer, case.rubric)
            return [Check(case.case_id, "passes", case.passes, rubric.passes)]
        case GoalCase():
            goal = await judge_goal(case.goal, case.dialogue)
            return [Check(case.case_id, "passed", case.passed, goal.passed)]
        case RagCase():
            rag = await judge_rag(SALON_KB, case.question, case.ideal, case.answer)
            return [Check(case.case_id, name, expected, getattr(rag, name)) for name, expected in case.expected.items()]
        case QualityCase():
            assessment = await judge(case.text, case.kind, None)
            categories = sorted({issue.category for issue in assessment.issues})
            checks = []
            if case.naturalness is not None:
                checks.append(Check(case.case_id, "naturalness", case.naturalness, assessment.naturalness))
            if case.clean:
                checks.append(Check(case.case_id, "issues", [], categories))
            if case.flawed:
                checks.append(Check(case.case_id, "flawed", True, bool(categories)))
            checks.extend(
                Check(case.case_id, category, True, category in categories) for category in case.required_issues
            )
            return checks
        case _:
            assert_never(case)


def failure(exc: Exception) -> str:
    return f"{type(exc).__name__}: {str(exc)[:160]}"


@dataclass(frozen=True)
class ModelFacts:
    price: tuple[float, float]
    supported_efforts: tuple[str, ...]


@dataclass
class Row:
    label: str
    model_id: str
    effort: str
    trials: list[Trial]
    facts: ModelFacts | None

    @property
    def name(self) -> str:
        return f"{self.label}@{self.effort}"

    @property
    def pinned(self) -> bool:
        pinned_effort = EFFORT_DEFAULT if PINNED_EFFORT is None else PINNED_EFFORT
        return self.model_id == PINNED_MODEL and self.effort == pinned_effort


async def run_trial(model_id: str, effort: str) -> Trial:
    _judge.JUDGE_MODEL = model_id
    _judge.JUDGE_REASONING_EFFORT = None if effort == EFFORT_DEFAULT else effort
    _judge.JUDGE_PROVIDER = PINNED_PROVIDER if model_id == PINNED_MODEL else None
    _judge.judge_agent.cache_clear()
    semaphore = asyncio.Semaphore(IN_FLIGHT)

    async def guarded(case: RubricCase | GoalCase | RagCase | QualityCase) -> CaseOutcome:
        async with semaphore:
            budget_refusals = 0
            while True:
                usage: list[tuple[int, int]] = []
                CASE_USAGE.set(usage)
                started = time.monotonic()
                try:
                    checks = await run_case(case)
                except ModelHTTPError as exc:
                    budget_refusals += 1
                    if exc.status_code == 402 and budget_refusals <= BUDGET_RETRIES:
                        print(f"  {case.case_id}: in-flight budget refused, pausing {BUDGET_RETRY_SECONDS} s")
                        await asyncio.sleep(BUDGET_RETRY_SECONDS)
                        continue
                    return outcome(case, [], started, failure(exc), usage)
                except Exception as exc:
                    return outcome(case, [], started, failure(exc), usage)
                return outcome(case, checks, started, None, usage)

    return Trial(list(await asyncio.gather(*(guarded(case) for case in CASES))))


def outcome(
    case: RubricCase | GoalCase | RagCase | QualityCase,
    checks: list[Check],
    started: float,
    error: str | None,
    usage: list[tuple[int, int]],
) -> CaseOutcome:
    return CaseOutcome(
        case.case_id,
        checks,
        time.monotonic() - started,
        error,
        sum(tokens[0] for tokens in usage),
        sum(tokens[1] for tokens in usage),
    )


async def list_model_facts(model_ids: set[str]) -> dict[str, ModelFacts]:
    pinned_pricing = None
    async with httpx2.AsyncClient(timeout=30) as client:
        response = await client.get(MODELS_URL)
        response.raise_for_status()
        if PINNED_PROVIDER is not None and PINNED_MODEL in model_ids:
            endpoints = await client.get(f"{MODELS_URL}/{PINNED_MODEL}/endpoints")
            endpoints.raise_for_status()
            pinned_pricing = next(
                item["pricing"] for item in endpoints.json()["data"]["endpoints"] if item["tag"] == PINNED_PROVIDER
            )
    facts = {}
    for item in response.json()["data"]:
        if item["id"] not in model_ids:
            continue
        pricing = pinned_pricing if item["id"] == PINNED_MODEL and pinned_pricing is not None else item["pricing"]
        price = (float(pricing["prompt"]) * 1e6, float(pricing["completion"]) * 1e6)
        reasoning = item.get("reasoning")
        if reasoning is None:
            supported: tuple[str, ...] = ()
        elif reasoning.get("supported_efforts") is None:
            supported = GATEWAY_EFFORTS
        else:
            supported = tuple(reasoning["supported_efforts"])
        facts[item["id"]] = ModelFacts(price, supported)
    return facts


def verdict_cost_usd(trial: Trial, price: tuple[float, float] | None) -> float | None:
    if price is None or not trial.outcomes:
        return None
    verdicts = len(trial.outcomes)
    return (trial.input_tokens * price[0] + trial.output_tokens * price[1]) / 1e6 / verdicts


def print_trials(row: Row) -> None:
    pinned = "  (pinned)" if row.pinned else ""
    provider = f" via {PINNED_PROVIDER}" if row.model_id == PINNED_MODEL and PINNED_PROVIDER else ""
    print(f"\n── {row.name}  {row.model_id}{provider}{pinned} ──")
    price = row.facts.price if row.facts else None
    for index, trial in enumerate(row.trials, 1):
        latencies = trial.latencies
        p50 = statistics.median(latencies) if latencies else 0.0
        verdicts = len(trial.outcomes)
        cost = verdict_cost_usd(trial, price)
        cost_text = f"${cost * 1000:.2f} per 1000 verdicts" if cost is not None else "price n/a"
        print(
            f"  trial {index}: agree {trial.matched}/{trial.total}  errors {trial.errors}  "
            f"p50 {p50:.1f} s  tokens {trial.input_tokens // verdicts} in + {trial.output_tokens // verdicts} out "
            f"per verdict  {cost_text}"
        )
        heaviest = trial.heaviest
        if heaviest.output_tokens > 4 * statistics.median(item.output_tokens for item in trial.outcomes):
            print(f"    heaviest {heaviest.case_id}: {heaviest.input_tokens} in + {heaviest.output_tokens} out")
        for item in trial.outcomes:
            if item.error is not None:
                print(f"    ✗ {item.case_id}: {item.error}")
    misses: dict[tuple[str, str], list[object]] = collections.defaultdict(list)
    for trial in row.trials:
        for outcome in trial.outcomes:
            for check in outcome.checks:
                if not check.ok:
                    misses[(outcome.case_id, check.name)].append(check.actual)
    for (case_id, name), actuals in sorted(misses.items()):
        expected = next(
            check.expected
            for trial in row.trials
            for outcome in trial.outcomes
            for check in outcome.checks
            if outcome.case_id == case_id and check.name == name
        )
        print(
            f"    miss {case_id}.{name}: expected {expected!r}, got {actuals!r}  ({len(actuals)}/{len(row.trials)} trials)"
        )


def print_ranking(rows: list[Row]) -> None:
    ranked = []
    for row in rows:
        rates = [trial.matched / trial.total for trial in row.trials if trial.total]
        if not rates:
            continue
        mean = statistics.mean(rates)
        std = statistics.pstdev(rates) if len(rates) > 1 else 0.0
        latencies = [latency for trial in row.trials for latency in trial.latencies]
        p50 = statistics.median(latencies) if latencies else 0.0
        price = row.facts.price if row.facts else None
        costs = [cost for trial in row.trials if (cost := verdict_cost_usd(trial, price)) is not None]
        cost = statistics.mean(costs) * 1000 if costs else None
        errors = sum(trial.errors for trial in row.trials)
        ranked.append((row, mean, std, min(rates), max(rates), p50, cost, errors))
    ranked.sort(key=lambda item: (-(item[1] - item[2]), item[5]))
    print("\n" + "=" * 118)
    print(
        f"  RANKING over {TRIALS} trials — agreement with the golden labels, sorted by (mean − std), then p50 latency"
    )
    print("=" * 118)
    print(
        f"\n  {'rank':>4s}  {'config':19s}  {'model':27s}  {'mean':>6s}  {'std':>6s}  {'min':>6s}  {'max':>6s}  "
        f"{'p50 s':>6s}  {'$/1000':>7s}  {'errors':>6s}"
    )
    for index, (row, mean, std, low, high, p50, cost, errors) in enumerate(ranked, 1):
        marker = "★" if index == 1 else " "
        pinned = " (pinned)" if row.pinned else ""
        cost_text = f"{cost:7.2f}" if cost is not None else "    n/a"
        print(
            f"  {index:>4d} {marker}{row.name:19s}  {row.model_id + pinned:27s}  {mean:6.1%}  {std:6.1%}  {low:6.1%}  "
            f"{high:6.1%}  {p50:6.1f}  {cost_text}  {errors:>6d}"
        )


def selected_labels() -> dict[str, str]:
    only = {label.strip() for label in os.environ.get("JUDGE_ONLY", "").split(",") if label.strip()}
    unknown = only - MODELS.keys()
    if unknown:
        print(f"❌ JUDGE_ONLY names unknown labels: {sorted(unknown)}")
        sys.exit(1)
    return {label: model_id for label, model_id in MODELS.items() if not only or label in only}


def requested_efforts() -> list[str]:
    efforts = [
        effort.strip() for effort in os.environ.get("JUDGE_EFFORTS", EFFORT_DEFAULT).split(",") if effort.strip()
    ]
    unknown = set(efforts) - {EFFORT_DEFAULT, *GATEWAY_EFFORTS}
    if unknown:
        print(f"❌ JUDGE_EFFORTS names unknown efforts: {sorted(unknown)}")
        sys.exit(1)
    return efforts


async def main() -> None:
    selected = selected_labels()
    efforts = requested_efforts()
    checks = sum(check_count(case) for case in CASES)
    pinned_effort = EFFORT_DEFAULT if PINNED_EFFORT is None else PINNED_EFFORT
    print(
        f"Golden cases: {len(CASES)} ({checks} checks)  Models: {len(selected)}  Efforts: {', '.join(efforts)}  "
        f"Trials: {TRIALS}  Pinned: {PINNED_MODEL}@{pinned_effort}"
    )
    _judge.verdict = verdict_with_usage
    facts = await list_model_facts(set(selected.values()))
    rows = []
    started = time.monotonic()
    for label, model_id in selected.items():
        model_facts = facts.get(model_id)
        for effort in efforts:
            if effort != EFFORT_DEFAULT and (model_facts is None or effort not in model_facts.supported_efforts):
                print(f"\n── {label}@{effort}  {model_id} ── skipped: effort not offered for this model")
                continue
            row = Row(label, model_id, effort, [await run_trial(model_id, effort) for _ in range(TRIALS)], model_facts)
            print_trials(row)
            rows.append(row)
            print(f"  done in {time.monotonic() - started:.0f} s")
    print_ranking(rows)


if __name__ == "__main__":
    asyncio.run(main())
